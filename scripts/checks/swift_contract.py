"""Fail-closed static checks for the S01-10 Terraform boundary."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "infrastructure/terraform/swift-contract"
REQUIRED_VARIABLES = {
    "cloud_name", "photo_container_name", "reference_container_name",
    "default_retention_seconds",
}
FORBIDDEN = re.compile(
    r"https?://|auth_url|application_credential|\bpassword\b|\btoken\b",
    re.IGNORECASE,
)


def validate(module=MODULE):
    errors = []
    files = sorted(module.glob("*.tf"))
    if not files:
        return ["Swift Terraform contract has no .tf files"]
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    variables = set(re.findall(r'variable\s+"([^"]+)"', text))
    missing = REQUIRED_VARIABLES - variables
    if missing:
        errors.append("missing variables: " + ", ".join(sorted(missing)))
    if 'required_version = "= 1.17.1"' not in text:
        errors.append("Terraform must be pinned exactly to 1.17.1")
    if FORBIDDEN.search(text):
        errors.append("hard-coded endpoint or credential field found")
    if re.search(r'\b(resource|provider)\s+"', text):
        errors.append("S01-10 is interface-only; resources/providers belong to S02-02")
    if not re.search(r"\bpublic_read\s*=\s*false\b", text):
        errors.append("contract must explicitly remain private")
    return errors


if __name__ == "__main__":
    failures = validate()
    if failures:
        raise SystemExit("FAIL: " + "; ".join(failures))
    print("PASS: S01-10 Swift Terraform interface is pinned, private and secret-free")
