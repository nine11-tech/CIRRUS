"""Offline validator for the CIRRUS S01-13 DevStack bootstrap specification."""

import re
import shlex
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SHA = re.compile(r"[0-9a-f]{40}\Z")
PLACEHOLDERS = {
    "HOST_IP": "REPLACE_WITH_LOCAL_LINUX_GUEST_IP",
    "ADMIN_PASSWORD": "REPLACE_WITH_GENERATED_LOCAL_SECRET",
}
SERVICE_GROUPS = {
    "Keystone": {"key"},
    "Nova": {"n-api", "n-cpu", "n-cond", "n-sch", "n-api-meta"},
    "Neutron": {"q-svc", "q-ovn-agent"},
    "Glance": {"g-api"},
    "Swift": {"s-proxy", "s-object", "s-container", "s-account"},
    "Heat": {"h-eng", "h-api", "h-api-cfn"},
}
HEAT_SERVICES = SERVICE_GROUPS["Heat"]
SERVICE_LIST_ASSIGNMENT = re.compile(
    r"^(?:export\s+)?(?:ENABLED_SERVICES|DISABLED_SERVICES)\s*\+?="
)


def assignments(text):
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("[[") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def check_text(config, revisions):
    errors = []
    values = assignments(config)
    pins = assignments(revisions)
    if "[[local|localrc]]" not in config:
        errors.append("missing [[local|localrc]] section")
    for key, placeholder in PLACEHOLDERS.items():
        if values.get(key) != placeholder:
            errors.append(f"{key} must remain the secret-free placeholder {placeholder}")
    for key in ("DATABASE_PASSWORD", "RABBIT_PASSWORD", "SERVICE_PASSWORD"):
        if values.get(key) != "$ADMIN_PASSWORD":
            errors.append(f"{key} must reference $ADMIN_PASSWORD, not contain a secret")

    enabled = set()
    disabled = set()
    heat_plugin = None
    for raw in config.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            words = shlex.split(line)
        except ValueError as error:
            errors.append(f"invalid shell syntax: {error}")
            continue
        if SERVICE_LIST_ASSIGNMENT.match(line):
            errors.append("direct ENABLED_SERVICES/DISABLED_SERVICES assignments are unsupported")
            continue
        if words and words[0] in {"enable_service", "disable_service"}:
            negated = [service for service in words[1:] if service.startswith("-")]
            if negated:
                errors.append("negated service tokens are unsupported: " + ", ".join(negated))
                continue
        if words and words[0] == "disable_all_services":
            enabled.clear()
        elif words and words[0] == "enable_service":
            # Pinned DevStack refuses to re-enable a service recorded in
            # DISABLED_SERVICES; preserve that behavior.
            enabled.update(service for service in words[1:] if service not in disabled)
        elif words and words[0] == "disable_service":
            enabled.difference_update(words[1:])
            disabled.update(words[1:])
        elif words[:2] == ["enable_plugin", "heat"]:
            heat_plugin = words
    # DevStack loads plugin settings after localrc. Heat's settings then calls
    # enable_service, which still honors every explicit localrc disable.
    if heat_plugin:
        enabled.update(service for service in HEAT_SERVICES if service not in disabled)
    for service, required in SERVICE_GROUPS.items():
        missing = sorted(required - enabled)
        if missing:
            errors.append(f"{service} missing required services: {', '.join(missing)}")

    required_pins = ("DEVSTACK_REPOSITORY", "DEVSTACK_BRANCH", "DEVSTACK_REVISION",
                     "HEAT_REPOSITORY", "HEAT_BRANCH", "HEAT_REVISION")
    for key in required_pins:
        if not pins.get(key):
            errors.append(f"missing revision setting {key}")
    for key in ("DEVSTACK_REVISION", "HEAT_REVISION"):
        if pins.get(key) and not SHA.fullmatch(pins[key]):
            errors.append(f"{key} must be a full 40-character commit SHA")
    if not heat_plugin or len(heat_plugin) != 4:
        errors.append("Heat must use enable_plugin heat <repository> <full commit SHA>")
    elif heat_plugin[2:] != [pins.get("HEAT_REPOSITORY"), pins.get("HEAT_REVISION")]:
        errors.append("Heat plugin repository/revision must match revisions.env")
    if values.get("SWIFT_REPLICAS") != "1":
        errors.append("single-host Swift must set SWIFT_REPLICAS=1")
    if values.get("DATA_DIR") != "/opt/stack/data":
        errors.append("DATA_DIR must use the readiness-gated /opt/stack/data path")
    return errors


def check(root=ROOT):
    template = root / "infrastructure/devstack/local.conf.example"
    revisions = root / "infrastructure/devstack/revisions.env"
    missing = [str(path.relative_to(root)) for path in (template, revisions) if not path.is_file()]
    if missing:
        return ["missing " + path for path in missing]
    return check_text(template.read_text(encoding="utf-8"), revisions.read_text(encoding="utf-8"))


if __name__ == "__main__":
    failures = check()
    print("\n".join(failures) if failures else "PASS: secret-free six-service DevStack specification and immutable pins")
    raise SystemExit(bool(failures))
