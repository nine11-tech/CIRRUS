"""Require every human reviewer ever requested on a PR to approve its current head."""

import json
import os
import re
import sys
import urllib.request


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


def api(url, token):
    request = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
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


def main():
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as source:
        event = json.load(source)
    pr = event["pull_request"]
    head = pr["head"]["sha"]
    number = pr["number"]
    repository = os.environ["GITHUB_REPOSITORY"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Invalid repository name")
    root = os.environ.get("GITHUB_API_URL", "https://api.github.com") + "/repos/" + repository
    token = os.environ["GH_TOKEN"]
    timeline = pages(f"{root}/issues/{number}/timeline?per_page=100", token)
    reviews = pages(f"{root}/pulls/{number}/reviews?per_page=100", token)
    passed, message = decision(head, pr["user"]["login"], timeline, reviews)
    print(message)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
