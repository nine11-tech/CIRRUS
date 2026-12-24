"""Require every human reviewer ever requested on a PR to approve its current head.

By default the verdict is published as one commit status (context
``requested-reviewer-approvals``) on the PR head: a newer status for the same
context replaces the older one, and the job exits 0 once it has published.
This needs a trusted run with statuses: write (see CONTRIBUTING.md).
``--check-only`` publishes nothing and reports through the exit code, for the
read-only advisory job.
"""

import json
import os
import re
import sys
import urllib.request

CONTEXT = "requested-reviewer-approvals"
MAX_ROUNDS = 5


def decision(head, author, timeline, reviews):
    requested = set()
    unsupported_teams = set()
    for event in timeline:
        if event.get("event") != "review_requested":
            continue
        reviewer = event.get("requested_reviewer")
        team = event.get("requested_team")
        if team:
            unsupported_teams.add(team.get("slug", "unknown"))
        if reviewer and reviewer.get("type") != "Bot":
            requested.add(reviewer["login"])
    if unsupported_teams:
        return False, "Team review requests need named individual reviewers"
    if not requested:
        return False, "Request at least one human reviewer"
    if author in requested:
        return False, "PR author cannot be a required reviewer"

    states = {}
    for review in reviews:
        user = review.get("user") or {}
        login = user.get("login")
        state = review.get("state")
        if login not in requested or state not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            continue
        states[login] = (state, review.get("commit_id"))
    missing = sorted(login for login in requested if states.get(login) != ("APPROVED", head))
    if missing:
        return False, "Awaiting current-head approval: " + ", ".join(missing)
    return True, "All requested human reviewers approved the current head"


def api(url, token, payload=None):
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response), response.headers.get("Link", "")


def pages(url, token):
    result = []
    while url:
        rows, links = api(url, token)
        if not isinstance(rows, list):
            raise ValueError("GitHub API did not return a list")
        result.extend(rows)
        next_link = re.search(r'<([^>]+)>; rel="next"', links)
        url = next_link.group(1) if next_link else None
    return result


def post_status(root, head, token, state, description, target_url):
    payload = {"state": state, "context": CONTEXT, "description": description[:140]}
    if target_url:
        payload["target_url"] = target_url
    api(f"{root}/statuses/{head}", token, payload)


def evaluate(root, number, head, author, token):
    timeline = pages(f"{root}/issues/{number}/timeline?per_page=100", token)
    reviews = pages(f"{root}/pulls/{number}/reviews?per_page=100", token)
    return decision(head, author, timeline, reviews)


def load_pull_request():
    """Return the PR object: from the event, or from a file the review publisher fetched."""
    pull_path = os.environ.get("REVIEWER_GATE_PULL_PATH")
    if pull_path:
        with open(pull_path, encoding="utf-8") as source:
            return json.load(source)
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as source:
        return json.load(source)["pull_request"]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    check_only = "--check-only" in argv
    pr = load_pull_request()
    head = pr["head"]["sha"]
    number = pr["number"]
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("Invalid head SHA")
    repository = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository name")
    root = os.environ.get("GITHUB_API_URL", "https://api.github.com") + "/repos/" + repository
    token = os.environ["GH_TOKEN"]
    author = pr["user"]["login"]

    if check_only:
        # Legacy advisory job: read-only token, result is the exit code.
        passed, message = evaluate(root, number, head, author, token)
        print(message)
        return 0 if passed else 1

    target_url = None
    if os.environ.get("GITHUB_RUN_ID"):
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        target_url = f"{server}/{repository}/actions/runs/{os.environ['GITHUB_RUN_ID']}"

    if pr.get("draft"):
        message = "Draft PR: mark it ready for review to evaluate approvals"
        post_status(root, head, token, "pending", message, target_url)
        print(message)
        return 0

    # Replace any earlier verdict before evaluating, so a crash below (for
    # example after a dismissed review) cannot leave an old success in place.
    post_status(root, head, token, "pending", "Evaluating requested reviewer approvals", target_url)
    try:
        # Runs for one PR can overlap. Re-read after each post and re-post until
        # the published verdict matches what GitHub reports afterwards, so a run
        # that read the reviews before a newer approval cannot leave its stale
        # verdict last.
        posted = None
        for _ in range(MAX_ROUNDS):
            verdict = evaluate(root, number, head, author, token)
            if verdict == posted:
                break
            post_status(root, head, token, "success" if verdict[0] else "failure", verdict[1], target_url)
            posted = verdict
        else:
            print(f"::warning::Reviews kept changing for {MAX_ROUNDS} rounds; a later run will publish the final verdict")
    except Exception:
        try:
            post_status(root, head, token, "error", "Gate run failed; see the run log", target_url)
        except Exception as error:  # keep the original failure visible
            print(f"::warning::Could not publish the error status: {error}")
        raise
    print(posted[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
