"""Offline validator for the CIRRUS S01-13 DevStack bootstrap specification."""

import re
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
ASSIGNMENT = re.compile(r"([A-Z_][A-Z0-9_]*)=([A-Za-z0-9_./:@$-]+)\Z")
SERVICE_COMMAND = re.compile(
    r"(enable_service|disable_service)((?: [a-z0-9][a-z0-9-]*)+)\Z"
)
PLUGIN_COMMAND = re.compile(r"enable_plugin heat (\S+) ([0-9a-f]{40})\Z")
PLAIN_REFERENCE = re.compile(r"\$[A-Z_][A-Z0-9_]*")


def supported_ascii_text(content, label):
    """Decode only printable ASCII plus LF, matching DevStack's record split."""
    if isinstance(content, bytes):
        try:
            content = content.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{label} must contain only printable ASCII and LF line breaks") from exc
    elif not isinstance(content, str):
        raise ValueError(f"{label} must be text or bytes")
    try:
        content.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{label} must contain only printable ASCII and LF line breaks") from exc
    if any(char != "\n" and not " " <= char <= "~" for char in content):
        raise ValueError(f"{label} must contain only printable ASCII and LF line breaks")
    return content


def assignment_value_is_safe(value):
    """Accept literal values and plain $NAME references, never shell programs."""
    if any(token in value for token in (";", "&", "|", "`", "$(", "${")):
        return False
    return "$" not in re.sub(PLAIN_REFERENCE, "", value)


def supported_line(line):
    """Return whether a local.conf line belongs to the modeled safe subset."""
    if line == "[[local|localrc]]":
        return True
    match = ASSIGNMENT.fullmatch(line)
    if match:
        name, value = match.groups()
        return (
            name not in {"ENABLED_SERVICES", "DISABLED_SERVICES"}
            and bool(value)
            and assignment_value_is_safe(value)
        )
    return bool(
        SERVICE_COMMAND.fullmatch(line)
        or line == "disable_all_services"
        or PLUGIN_COMMAND.fullmatch(line)
    )


def assignments(text):
    text = supported_ascii_text(text, "revisions.env")
    values = {}
    for line in text.split("\n"):
        if not line or line.lstrip(" ").startswith("#"):
            continue
        match = ASSIGNMENT.fullmatch(line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def check_text(config, revisions):
    try:
        config = supported_ascii_text(config, "local.conf.example")
        revisions = supported_ascii_text(revisions, "revisions.env")
    except ValueError as exc:
        return [str(exc)]

    errors = []
    values = {}
    pins = assignments(revisions)
    section_seen = False
    first_meaningful = True
    config_lines = []
    for raw in config.split("\n"):
        if not raw or raw.lstrip(" ").startswith("#"):
            continue
        if first_meaningful:
            first_meaningful = False
            if raw != "[[local|localrc]]":
                errors.append("first meaningful line must be [[local|localrc]] at column 0")
        if raw.startswith("[["):
            if raw != "[[local|localrc]]" or section_seen:
                errors.append(f"unsupported local.conf section: {raw}")
                section_seen = False
                continue
            section_seen = True
            continue
        if not section_seen:
            errors.append(f"local.conf content outside [[local|localrc]]: {raw}")
            continue
        config_lines.append(raw)
        if raw.endswith("\\"):
            errors.append("local.conf line continuation is not supported")
        match = ASSIGNMENT.fullmatch(raw)
        if match:
            values[match.group(1)] = match.group(2)
    if not section_seen:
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
    for line in config_lines:
        if not supported_line(line):
            errors.append(f"unsupported local.conf syntax: {line}")
            continue
        service_match = SERVICE_COMMAND.fullmatch(line)
        plugin_match = PLUGIN_COMMAND.fullmatch(line)
        if line == "disable_all_services":
            enabled.clear()
        elif service_match and service_match.group(1) == "enable_service":
            services = service_match.group(2).split()
            # Pinned DevStack refuses to re-enable a service recorded in
            # DISABLED_SERVICES; preserve that behavior.
            enabled.update(service for service in services if service not in disabled)
        elif service_match:
            services = service_match.group(2).split()
            enabled.difference_update(services)
            disabled.update(services)
        elif plugin_match:
            heat_plugin = ["enable_plugin", "heat", *plugin_match.groups()]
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
    return check_text(template.read_bytes(), revisions.read_bytes())


if __name__ == "__main__":
    failures = check()
    print("\n".join(failures) if failures else "PASS: secret-free six-service DevStack specification and immutable pins")
    raise SystemExit(bool(failures))
