"""Offline fixture planner for the S02-16 Neutron and Glance contract."""
from ipaddress import IPv4Network
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/terraform"
MODULE = ROOT / "infrastructure/terraform/network-image"
SHA256 = re.compile(r"^[0-9a-f]{64}$")
RFC1918 = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)


def _ipv4_network(value, *, strict):
    """Parse only prefix-length CIDR notation; bare addresses are not CIDRs."""
    if not isinstance(value, str):
        raise ValueError("CIDR must be a string")
    parts = value.split("/")
    if len(parts) != 2 or not parts[1].isdigit():
        raise ValueError("CIDR must use address/prefix notation")
    return IPv4Network(value, strict=strict)


def mock_plan(values):
    errors = []
    try:
        subnet = _ipv4_network(values["subnet_cidr"], strict=True)
        if subnet.prefixlen != 24 or not any(subnet.subnet_of(net) for net in RFC1918):
            errors.append("subnet_cidr must be a private IPv4 /24 network boundary")
    except (ValueError, KeyError):
        errors.append("subnet_cidr must be a private IPv4 /24 network boundary")
    try:
        admin = _ipv4_network(values["admin_cidr"], strict=False)
        if admin.prefixlen < 24:
            errors.append("admin_cidr must be a valid IPv4 /24 or narrower network")
        if admin == IPv4Network("0.0.0.0/0"):
            errors.append("admin_cidr must not expose SSH to the whole internet")
    except (ValueError, KeyError):
        errors.append("admin_cidr must be a valid IPv4 /24 or narrower network")
    expected = values.get("image_sha256", "")
    if not SHA256.fullmatch(expected):
        errors.append("image_sha256 must be 64 lowercase hexadecimal characters")
    if values.get("calculated_image_sha256") != expected:
        errors.append("image checksum mismatch")
    if errors:
        raise ValueError("; ".join(errors))
    return {
        "network": {"name": values["network_name"], "shared": False, "external": False},
        "subnet": {"cidr": values["subnet_cidr"], "dhcp": True},
        "security_group": {
            "delete_default_rules": True,
            "rules": [{"direction": "ingress", "protocol": "tcp", "port": 22,
                       "remote_ip_prefix": values["admin_cidr"]}],
        },
        "image": {"name": values["image_name"], "visibility": "private",
                  "protected": True, "sha256": expected},
    }


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def module_errors(module=MODULE):
    files = sorted(module.glob("*.tf"))
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    normalized = re.sub(r"\s+", " ", text)
    errors = []
    required = (
        'required_version = "= 1.17.1"', 'version = "= 3.4.0"',
        'cloud = var.cloud_name', 'delete_default_rules = true',
        'direction = "ingress"', 'protocol = "tcp"',
        'port_range_min = 22', 'port_range_max = 22',
        'remote_ip_prefix = var.admin_cidr', 'local_file_path = var.image_path',
        'filesha256(var.image_path)', 'visibility = "private"',
        'protected = true',
    )
    for value in required:
        if value not in normalized:
            errors.append(f"missing Terraform safety contract: {value}")
    if "filebase64sha256" in text:
        errors.append("Terraform must compare lowercase hexadecimal filesha256 output, not filebase64sha256")
    if text.count('resource "openstack_networking_secgroup_rule_v2"') != 1:
        errors.append("Terraform must declare exactly one security-group rule")
    if re.search(r"https?://|\bauth_url\b|\bpassword\b|\btoken\b", text, re.IGNORECASE):
        errors.append("Terraform source contains a URL or credential field")
    lock = module / ".terraform.lock.hcl"
    if not lock.is_file() or 'version     = "3.4.0"' not in lock.read_text(encoding="utf-8"):
        errors.append("OpenStack provider 3.4.0 lock is missing")
    return errors


def validate():
    errors = module_errors()
    if errors:
        raise ValueError("; ".join(errors))
    plan = mock_plan(load("network-image-valid.json"))
    if plan["security_group"]["rules"] != [{
        "direction": "ingress", "protocol": "tcp", "port": 22,
        "remote_ip_prefix": "192.0.2.10/32",
    }]:
        raise ValueError("security group must contain restricted SSH ingress only")
    invalid = (
        ("network-image-invalid-range.json", "private IPv4 /24"),
        ("network-image-invalid-admin.json", "/24 or narrower"),
        ("network-image-base64-digest.json", "64 lowercase"),
    )
    for name, expected in invalid:
        try:
            mock_plan(load(name))
        except ValueError as exc:
            if expected not in str(exc):
                raise ValueError(f"{name} failed for an unexpected reason: {exc}") from exc
        else:
            raise ValueError(f"{name} unexpectedly passed")
    return plan


if __name__ == "__main__":
    print(json.dumps(validate(), sort_keys=True))
    print("PASS: S02-16 offline Neutron/Glance mock plan")
