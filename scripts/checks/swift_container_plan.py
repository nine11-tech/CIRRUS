"""Offline fixture planner for the S02-02 private Swift container contract."""
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/terraform"
MODULE = ROOT / "infrastructure/terraform/swift-containers"
NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ACL_ENTRY = re.compile(rf"^(?:{UUID}:(?:{UUID}|\*)|\*:{UUID}|[A-Za-z][A-Za-z0-9_-]{{0,63}})$")
DEFAULT_CONTAINERS = {
    "student_photos": {"name": "cirrus-student-photos", "read_acl": "", "write_acl": ""},
    "attendance_photos": {"name": "cirrus-attendance-photos", "read_acl": "", "write_acl": ""},
}


def mock_plan(values):
    """Validate fixture inputs and return the safe, non-cloud plan contract."""
    containers = values.get("containers", DEFAULT_CONTAINERS)
    if not isinstance(containers, dict) or not containers:
        raise ValueError("at least one named Swift container is required")
    plan = {}
    for key, raw in containers.items():
        if not isinstance(key, str) or not isinstance(raw, dict):
            raise ValueError("each container must have a logical name and object configuration")
        name = raw.get("name", "")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError(f"{key}: invalid lowercase Swift container name")
        acls = {}
        for permission in ("read_acl", "write_acl"):
            acl = raw.get(permission, "")
            if not isinstance(acl, str) or len(acl) > 512:
                raise ValueError(f"{key}: {permission} must be a short string")
            entries = [entry.strip() for entry in acl.split(",")] if acl else []
            if any(not ACL_ENTRY.fullmatch(entry) for entry in entries):
                raise ValueError(
                    f"{key}: {permission} allows only scoped Keystone UUID or role ACLs; public ACLs are forbidden"
                )
            acls[permission] = acl
        plan[key] = {"name": name, "read_acl": acls["read_acl"],
                     "write_acl": acls["write_acl"],
                     "private_by_default": not any(acls.values()), "no_public_access": True,
                     "force_destroy": False}
    return {"provider": "terraform-provider-openstack/openstack@3.4.0", "containers": plan}


def module_errors(module=MODULE):
    files = sorted(module.glob("*.tf"))
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    normalized = re.sub(r"\s+", " ", text)
    errors = []
    for required in (
        'required_version = "= 1.17.1"', 'version = "= 3.4.0"',
        'cloud = var.cloud_name', 'for_each = var.containers',
        'container_read = each.value.read_acl', 'container_write = each.value.write_acl',
        'force_destroy = false', 'read_acl = optional(string, "")',
        'write_acl = optional(string, "")',
    ):
        if required not in normalized:
            errors.append(f"missing Terraform Swift safety contract: {required}")
    if re.search(r"https?://|\bauth_url\b|\bpassword\b|\btoken\b", text, re.IGNORECASE):
        errors.append("Terraform source contains a URL or credential field")
    if "trimspace(entry)" not in normalized or "[A-Za-z][A-Za-z0-9_-]{0,63}" not in normalized:
        errors.append("Terraform must validate each ACL as a scoped UUID or role, rejecting public ACLs")
    lock = module / ".terraform.lock.hcl"
    if (not lock.is_file() or 'version     = "3.4.0"' not in lock.read_text(encoding="utf-8")
            or "zh:" not in lock.read_text(encoding="utf-8")):
        errors.append("OpenStack provider 3.4.0 checksummed lock is missing")
    return errors


def validate():
    errors = module_errors()
    if errors:
        raise ValueError("; ".join(errors))
    plan = mock_plan({})
    if not all(item["private_by_default"] and not item["read_acl"] and not item["write_acl"]
               and not item["force_destroy"] for item in plan["containers"].values()):
        raise ValueError("default Swift containers must be private and non-destructive")
    scoped = mock_plan(load("swift-private-scoped-acl.json"))["containers"]["restricted"]
    if scoped["read_acl"] != "12345678-1234-1234-1234-123456789abc:*" or scoped["write_acl"] != "member":
        raise ValueError("scoped Keystone ACL fixture did not survive the mock plan")
    invalid = (
        ("swift-public-acl.json", "public ACLs are forbidden"),
        ("swift-wildcard-acl.json", "public ACLs are forbidden"),
        ("swift-invalid-name.json", "invalid lowercase Swift container name"),
    )
    for filename, message in invalid:
        try:
            mock_plan(load(filename))
        except ValueError as error:
            if message not in str(error):
                raise ValueError(f"{filename} failed for an unexpected reason: {error}") from error
        else:
            raise ValueError(f"{filename} unexpectedly passed")
    return plan


def load(filename):
    return json.loads((FIXTURES / filename).read_text(encoding="utf-8"))


if __name__ == "__main__":
    print(json.dumps(validate(), sort_keys=True))
    print("PASS: S02-02 offline private Swift mock plan")
