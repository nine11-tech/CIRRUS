"""Validate redacted, synthetic Keystone/Swift least-privilege response traces."""
import json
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


class PolicyError(ValueError):
    """A safe-to-display policy fixture error."""


def validate_trace(document):
    """Fail closed unless a redacted trace proves allowed and denied cases."""
    if not isinstance(document, dict) or set(document) != {"expected_project_id", "profile", "requests"}:
        raise PolicyError("trace must contain only expected_project_id, profile and requests")
    project_id = document["expected_project_id"]
    if not isinstance(project_id, str) or not project_id.startswith("synthetic-project-"):
        raise PolicyError("expected_project_id must be a synthetic project identifier")

    profile = document["profile"]
    if not isinstance(profile, dict) or set(profile) != PROFILE_FIELDS:
        raise PolicyError("service profile contains missing or unsupported fields; raw credentials are forbidden")
    if profile["auth_type"] != AUTH_TYPE:
        raise PolicyError("Swift service must authenticate with a Keystone application credential")
    if (not isinstance(profile["application_credential_id"], str)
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
        if not isinstance(item, dict) or set(item) != TRACE_FIELDS:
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
    if not _request(write, "PUT", "object.write", authenticated=True, status={403},
                    scope_project=project_id, target_project=project_id, auth_type=AUTH_TYPE):
        raise PolicyError("reader credential must be denied object writes")

    cross_project = by_case["cross_project_denied"]
    if not _request(cross_project, "GET", "object.read", authenticated=True, status={403, 404},
                    scope_project=project_id, target_project="synthetic-project-other", auth_type=AUTH_TYPE):
        raise PolicyError("reader credential must be denied outside its project")

    anonymous = by_case["anonymous_denied"]
    if not _request(anonymous, "GET", "object.read", authenticated=False, status={401, 403},
                    scope_project=None, target_project=project_id, auth_type="none"):
        raise PolicyError("anonymous Swift object GET must be denied")

    return {
        "auth_type": AUTH_TYPE,
        "role_names": [READER_ROLE],
        "requests": {case: by_case[case]["status"] for case in sorted(REQUIRED_CASES)},
        "synthetic_only": True,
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


def main():
    plan = validate_trace(load("swift-least-privilege-valid.json"))
    print(json.dumps(plan, sort_keys=True))
    print("PASS: S03-06 synthetic least-privilege response contract")


if __name__ == "__main__":
    main()
