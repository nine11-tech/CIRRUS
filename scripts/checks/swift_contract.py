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
FORBIDDEN_BLOCK = re.compile(r'(?m)^\s*(?:module|data|resource|provider)\b\s*(?:"|[A-Za-z_])')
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


def matching_brace(text, opening):
    """Return the closing brace for an HCL block, ignoring braces in strings."""
    depth = 0
    quoted = False
    escaped = False
    for index in range(opening, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def blocks(text, pattern):
    """Yield full bodies of line-start HCL block declarations matching pattern."""
    for match in re.finditer(pattern, text):
        opening = text.find("{", match.start(), match.end())
        closing = matching_brace(text, opening)
        if closing is not None:
            yield text[opening + 1:closing]


def normalize_expression(expression):
    return re.sub(r"\s+", " ", expression).strip().strip("() ")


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
    variable_blocks = {}
    for match in re.finditer(r'(?m)^\s*variable\s+"([^"]+)"\s*\{', text):
        opening = text.find("{", match.start(), match.end())
        closing = matching_brace(text, opening)
        if closing is not None:
            variable_blocks[match.group(1)] = text[opening + 1:closing]
    variables = set(variable_blocks)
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
    output_blocks = list(blocks(
        outputs_text, r'(?m)^\s*output\s+"object_storage_contract"\s*\{'
    ))
    public_values = []
    if len(output_blocks) == 1:
        public_values = re.findall(r"(?m)^\s*public_read\s*=\s*(.*?)\s*$", output_blocks[0])
    if public_values != ["false"]:
        errors.append("contract must explicitly remain private")
    required_rules = {
        "photo_container_name": [f'can(regex("{NAME_PATTERN}", var.photo_container_name))'],
        "reference_container_name": [
            f'can(regex("{NAME_PATTERN}", var.reference_container_name))',
            "var.reference_container_name != var.photo_container_name",
        ],
        "default_retention_seconds": [
            "var.default_retention_seconds > 0 && floor(var.default_retention_seconds) == var.default_retention_seconds",
        ],
    }
    for variable, expected_conditions in required_rules.items():
        body = variable_blocks.get(variable, "")
        validation_bodies = list(blocks(body, r"(?m)^\s*validation\s*\{"))
        actual_conditions = []
        for validation in validation_bodies:
            condition = re.search(r"(?ms)^\s*condition\s*=\s*(.*?)^\s*error_message\s*=", validation)
            if condition:
                actual_conditions.append(normalize_expression(condition.group(1)))
        for expected in expected_conditions:
            if normalize_expression(expected) not in actual_conditions:
                errors.append(f"missing validation for {variable}: {expected}")
    return errors


if __name__ == "__main__":
    failures = validate()
    if failures:
        raise SystemExit("FAIL: " + "; ".join(failures))
    print("PASS: S01-10 Swift Terraform interface is pinned, private and secret-free")
