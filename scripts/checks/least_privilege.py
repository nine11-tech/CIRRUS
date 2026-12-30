"""Validate redacted Keystone/Swift traces in fixture or captured-record mode."""
import argparse
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/security"
PROFILE_FIELDS = {
    "auth_type", "application_credential_id", "credential_ref", "role_names"
}
TRACE_FIELDS = {
    "case", "operation", "method", "status", "auth_type", "credential_authenticated",
    "scope_project_id", "target_project_id",
}
REQUIRED_CASES = {"scoped_read", "write_denied", "cross_project_denied", "anonymous_denied"}
AUTH_TYPE = "v3applicationcredential"
READER_ROLE = "cirrus-swift-reader"


def reader_access_rules(project_id):
    """Photo-container read capability; creation requires an owner's session."""
    if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", project_id):
        raise PolicyError("project identifier must be a single account identifier")
    return [
        {"service": "object-store", "method": method,
         "path": f"/v1/AUTH_{project_id}/{container}/**"}
        for container in ("cirrus-photos",)
        for method in ("GET", "HEAD")
    ]


def validate_access_rules(rules, project_id):
    expected = reader_access_rules(project_id)
    if (not isinstance(rules, list) or len(rules) != len(expected)
            or any(not isinstance(rule, dict) or set(rule) != {"service", "method", "path"}
                   for rule in rules)
            or any(rule not in expected for rule in rules)
            or any(rules.count(rule) != 1 for rule in expected)):
        raise PolicyError("reader access rules must allow only GET/HEAD on the project photo container")
    return True


class PolicyError(ValueError):
    """A safe-to-display policy fixture error."""




def validate_trace(document, *, live=False):
    """Fail closed unless a redacted trace proves allowed and denied cases."""
    if not isinstance(document, dict) or set(document) != {"expected_project_id", "profile", "requests"}:
        raise PolicyError("trace must contain only expected_project_id, profile and requests")
    project_id = document["expected_project_id"]
    if live and (not isinstance(project_id, str) or not re.fullmatch(r"[0-9a-f]{32}", project_id)):
        raise PolicyError("live project identifier must be 32 lowercase hexadecimal characters")
    if not live and (not isinstance(project_id, str) or not project_id.startswith("synthetic-project-")):
        raise PolicyError("expected_project_id must be a synthetic project identifier")

    profile = document["profile"]
    if not isinstance(profile, dict) or set(profile) != PROFILE_FIELDS:
        raise PolicyError("service profile contains missing or unsupported fields; raw credentials are forbidden")
    if profile["auth_type"] != AUTH_TYPE:
        raise PolicyError("Swift service must authenticate with a Keystone application credential")
    if live and (not isinstance(profile["application_credential_id"], str)
                 or not re.fullmatch(r"[0-9a-f]{32}", profile["application_credential_id"])):
        raise PolicyError("live application credential identifier must be 32 lowercase hexadecimal characters")
    if not live and (not isinstance(profile["application_credential_id"], str)
            or not profile["application_credential_id"].startswith("synthetic-appcred-")):
        raise PolicyError("application credential ID must be synthetic in offline evidence")
    if profile["credential_ref"] != "runtime-secret-store:cirrus-swift-reader":
        raise PolicyError("credential secret must be referenced from the runtime secret store")
    if profile["role_names"] != [READER_ROLE]:
        raise PolicyError("service credential must use only the dedicated Swift reader role")

    requests = document["requests"]
    if not isinstance(requests, list) or len(requests) != len(REQUIRED_CASES):
        raise PolicyError("trace must contain exactly four required request cases")
    by_case = {}
    for item in requests:
        expected_fields = TRACE_FIELDS
        if (live and isinstance(item, dict) and isinstance(item.get("case"), str)
                and item["case"] in {"write_denied", "cross_project_denied"}):
            expected_fields = TRACE_FIELDS | {"same_token_control_status"}
        if not isinstance(item, dict) or set(item) != expected_fields:
            raise PolicyError("request trace contains missing or unsupported fields; tokens and headers are forbidden")
        case = item["case"]
        if not isinstance(case, str) or isinstance(item["status"], bool) or not isinstance(item["status"], int):
            raise PolicyError("request trace case and status types are invalid")
        if not isinstance(item["credential_authenticated"], bool):
            raise PolicyError("credential_authenticated must be a boolean")
        if case in by_case:
            raise PolicyError("request trace cases must be unique")
        by_case[case] = item
    if set(by_case) != REQUIRED_CASES:
        raise PolicyError("trace must include scoped_read, write_denied, cross_project_denied and anonymous_denied")

    read = by_case["scoped_read"]
    if not _request(read, "GET", "object.read", authenticated=True, status={200},
                    scope_project=project_id, target_project=project_id, auth_type=AUTH_TYPE):
        raise PolicyError("scoped reader must GET an object in its project successfully")

    write = by_case["write_denied"]
    if live and (type(write["same_token_control_status"]) is not int or write["same_token_control_status"] != 200):
        raise PolicyError("write denial requires a same-token successful read control")
    if not _request(write, "PUT", "object.write", authenticated=True, status={401, 403} if live else {403},
                    scope_project=project_id, target_project=project_id, auth_type=AUTH_TYPE):
        raise PolicyError("reader credential must be denied object writes")

    cross_project = by_case["cross_project_denied"]
    if live and (type(cross_project["same_token_control_status"]) is not int
                 or cross_project["same_token_control_status"] != 200):
        raise PolicyError("cross-project denial requires a same-token successful read control")
    target = cross_project["target_project_id"]
    valid_target = (isinstance(target, str) and target != project_id
                    and (bool(re.fullmatch(r"[0-9a-f]{32}", target)) if live
                         else target.startswith("synthetic-project-")))
    if not valid_target or not _request(cross_project, "GET", "object.read", authenticated=True, status={401, 403} if live else {403},
                    scope_project=project_id, target_project=target, auth_type=AUTH_TYPE):
        raise PolicyError("reader credential must be denied outside its project")

    anonymous = by_case["anonymous_denied"]
    if not _request(anonymous, "GET", "object.read", authenticated=False, status={401, 403},
                    scope_project=None, target_project=project_id, auth_type="none"):
        raise PolicyError("anonymous Swift object GET must be denied")

    return {
        "auth_type": AUTH_TYPE,
        "role_names": [READER_ROLE],
        "requests": {case: by_case[case]["status"] for case in sorted(REQUIRED_CASES)},
        "synthetic_only": not live,
    }


def _request(item, method, operation, *, authenticated, status, scope_project, target_project, auth_type):
    return (
        item["method"] == method
        and item["operation"] == operation
        and item["status"] in status
        and item["credential_authenticated"] is authenticated
        and item["scope_project_id"] == scope_project
        and item["target_project_id"] == target_project
        and item["auth_type"] == auth_type
    )


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", type=Path, metavar="FILE", help="validate a sanitized captured response trace")
    args = parser.parse_args(argv)
    try:
        document = json.loads(args.live.read_text(encoding="utf-8")) if args.live else load("swift-least-privilege-valid.json")
        plan = validate_trace(document, live=args.live is not None)
    except (OSError, ValueError, UnicodeError, TypeError, RecursionError):
        parser.exit(1, "FAIL: invalid or unreadable response trace; no trace values displayed\n")
    print(json.dumps(plan, sort_keys=True))
    print("PASS: S03-06 " + ("captured-record schema (provenance not verified)" if args.live else "synthetic least-privilege response contract"))


if __name__ == "__main__":
    main()
