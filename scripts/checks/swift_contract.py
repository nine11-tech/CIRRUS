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
FORBIDDEN_BLOCK = re.compile(r'\b(?:module|data|resource|provider)\s+"')
NAME_PATTERN = "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"


def strip_hcl_comments(text):
    """Remove HCL comments while preserving comment markers inside strings."""
    output = []
    index = 0
    quoted = False
    escaped = False
    while index < len(text):
        char = text[index]
        next_char = text[index + 1] if index + 1 < len(text) else ""
        if quoted:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            index += 1
            continue
        if char == '"':
            quoted = True
            output.append(char)
            index += 1
        elif char == "#" or (char == "/" and next_char == "/"):
            while index < len(text) and text[index] != "\n":
                index += 1
        elif char == "/" and next_char == "*":
            end = text.find("*/", index + 2)
            index = len(text) if end == -1 else end + 2
        else:
            output.append(char)
            index += 1
    return "".join(output)


def validate(module=MODULE):
    errors = []
    files = sorted(module.glob("*.tf"))
    if not files:
        return ["Swift Terraform contract has no .tf files"]
    if list(module.glob("*.tf.json")):
        errors.append("Terraform JSON configuration is unsupported in the interface contract")
    override_files = [path.name for path in files if path.name == "override.tf" or path.name.endswith("_override.tf")]
    if override_files:
        errors.append("Terraform override files are forbidden: " + ", ".join(override_files))
    text = strip_hcl_comments("\n".join(path.read_text(encoding="utf-8") for path in files))
    variables = set(re.findall(r'variable\s+"([^"]+)"', text))
    missing = REQUIRED_VARIABLES - variables
    if missing:
        errors.append("missing variables: " + ", ".join(sorted(missing)))
    version_pins = re.findall(r'\brequired_version\s*=\s*"([^"]+)"', text)
    if version_pins != ["= 1.17.1"]:
        errors.append("Terraform must be pinned exactly to 1.17.1")
    if FORBIDDEN.search(text):
        errors.append("hard-coded endpoint or credential field found")
    if FORBIDDEN_BLOCK.search(text):
        errors.append("S01-10 is interface-only; modules/data/resources/providers belong to S02-02")
    outputs_path = module / "outputs.tf"
    outputs_text = strip_hcl_comments(outputs_path.read_text(encoding="utf-8")) \
        if outputs_path.is_file() else ""
    public_values = re.findall(r"(?m)^\s*public_read\s*=\s*([^\s,}]+)", outputs_text)
    if public_values != ["false"]:
        errors.append("contract must explicitly remain private")
    required_rules = {
        "photo container name validation": f'regex("{NAME_PATTERN}", var.photo_container_name)',
        "reference container name validation": f'regex("{NAME_PATTERN}", var.reference_container_name)',
        "whole-second retention validation": "floor(var.default_retention_seconds) == var.default_retention_seconds",
        "distinct container validation": "var.reference_container_name != var.photo_container_name",
    }
    for label, expression in required_rules.items():
        if expression not in text:
            errors.append(f"missing {label}")
    return errors


if __name__ == "__main__":
    failures = validate()
    if failures:
        raise SystemExit("FAIL: " + "; ".join(failures))
    print("PASS: S01-10 Swift Terraform interface is pinned, private and secret-free")
