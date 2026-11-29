"""Validate the S01-10 Terraform boundary with the pinned Terraform CLI."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import hcl2


ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "infrastructure/terraform/swift-contract"
TERRAFORM_VERSION = "1.17.1"
REQUIRED_VARIABLES = {
    "cloud_name", "photo_container_name", "reference_container_name",
    "default_retention_seconds",
}
VERSION_FILE = re.compile(
    r'\A[ \n]*terraform[ \n]*\{[ \n]*required_version[ \t]*=[ \t]*'
    r'"= 1\.17\.1"[ \n]*\}[ \n]*\Z'
)
ALLOWED_BLOCKS = {"terraform", "variable", "output"}
EXPECTED_OUTPUT = {
    "cloud_name": "contract-validation",
    "photo_container_name": "cirrus-photos",
    "reference_container_name": "cirrus-references",
    "default_retention_seconds": 86400,
    "public_read": False,
}
INVALID_INPUTS = (
    ("photo_container_name", ""),
    ("photo_container_name", "a/b"),
    ("photo_container_name", "x" * 129),
    ("reference_container_name", ""),
    ("reference_container_name", "a/b"),
    ("reference_container_name", "x" * 129),
    ("reference_container_name", "cirrus-photos"),
    ("default_retention_seconds", "0"),
    ("default_retention_seconds", "0.5"),
)
INTERFACE_ERROR = (
    "S01-10 is interface-only; modules/data/resources/providers belong to S02-02"
)


def _run(terraform, args, cwd, env):
    try:
        return subprocess.run(
            [terraform, *args], cwd=cwd, env=env, text=True,
            capture_output=True, check=False, timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _terraform_version(terraform):
    result = _run(terraform, ["version", "-json"], MODULE, os.environ.copy())
    if result is None or result.returncode:
        return None
    try:
        return json.loads(result.stdout).get("terraform_version")
    except (ValueError, AttributeError):
        return None


def _run_plan(terraform, work, env, variables=()):
    args = [
        "plan", "-input=false", "-lock=false", "-refresh=false", "-no-color",
        "-out=contract.tfplan", "-var=cloud_name=contract-validation",
    ]
    args.extend(f"-var={name}={value}" for name, value in variables)
    return _run(terraform, args, work, env)


def _has_forbidden_configuration(configuration):
    if configuration.get("provider_config"):
        return True
    root = configuration.get("root_module") or {}
    if root.get("resources") or root.get("ephemeral_resources") or root.get("module_calls"):
        return True
    return False


def _label(value):
    """Decode python-hcl2's quoted block-label keys without accepting expressions."""
    if value.startswith('"'):
        try:
            decoded = json.loads(value)
        except ValueError:
            return None
        return decoded if isinstance(decoded, str) else None
    return value


def _labeled_blocks(document, block_type):
    for block in document.get(block_type, []):
        if not isinstance(block, dict):
            continue
        for raw_label, body in block.items():
            if raw_label == "__is_block__":
                continue
            yield _label(raw_label), body


def _unlabeled_blocks(document, block_type):
    for block in document.get(block_type, []):
        if isinstance(block, dict):
            yield {key: value for key, value in block.items() if key != "__is_block__"}


def _preflight_hcl(files):
    """Parse and restrict HCL before Terraform can initialize or evaluate anything."""
    errors = []
    documents = []
    for path in files:
        try:
            with path.open(encoding="utf-8") as source:
                document = hcl2.load(source)
        except Exception as error:
            return [f"cannot safely parse Terraform HCL in {path.name}: {type(error).__name__}"]
        unknown = set(document) - ALLOWED_BLOCKS
        if unknown:
            errors.append(
                f"{INTERFACE_ERROR}; unsupported Terraform blocks in {path.name}: "
                + ", ".join(sorted(unknown))
            )
        documents.append(document)

    terraform_blocks = [block for doc in documents for block in _unlabeled_blocks(doc, "terraform")]
    if (len(terraform_blocks) != 1
            or set(terraform_blocks[0]) - {"required_version", "__is_block__"}
            or terraform_blocks[0].get("required_version") != '"= 1.17.1"'):
        errors.append(f"Terraform must be pinned exactly to {TERRAFORM_VERSION} in versions.tf")

    variables = [item for doc in documents for item in _labeled_blocks(doc, "variable")]
    variable_names = [name for name, _ in variables]
    if len(variable_names) != len(set(variable_names)) or set(variable_names) != REQUIRED_VARIABLES:
        errors.append("Swift Terraform module must declare exactly the four required variables")
    for name, body in variables:
        if name == "cloud_name" and "default" in body:
            errors.append("cloud_name must not have a default")

    outputs = [item for doc in documents for item in _labeled_blocks(doc, "output")]
    output_names = [name for name, _ in outputs]
    if (len(output_names) != len(set(output_names))
            or set(output_names) != {"object_storage_contract"}):
        errors.append("Swift Terraform module must expose only object_storage_contract")
    return errors


def validate(module=MODULE, terraform=None):
    errors = []
    files = sorted(module.glob("*.tf"))
    if not files:
        return ["Swift Terraform contract has no .tf files"]
    if list(module.glob("*.tf.json")):
        errors.append("Terraform JSON configuration is unsupported in the interface contract")
    override_files = [
        path.name for path in files
        if path.name == "override.tf" or path.name.endswith("_override.tf")
    ]
    if override_files:
        errors.append("Terraform override files are forbidden: " + ", ".join(override_files))
    var_files = sorted({
        path.name for pattern in ("*.tfvars", "*.tfvars.json", "*.auto.tfvars", "*.auto.tfvars.json")
        for path in module.glob(pattern)
    })
    if var_files:
        errors.append("Implicit Terraform variable files are forbidden: " + ", ".join(var_files))

    versions_file = module / "versions.tf"
    try:
        exact_version_pin = versions_file.is_file() and VERSION_FILE.fullmatch(
            versions_file.read_text(encoding="ascii")
        )
    except (OSError, UnicodeError):
        exact_version_pin = False
    if not exact_version_pin:
        errors.append(f"Terraform must be pinned exactly to {TERRAFORM_VERSION} in versions.tf")
    errors.extend(_preflight_hcl(files))
    if errors:
        return errors

    terraform = terraform or os.environ.get("TERRAFORM_BIN", "terraform")
    if _terraform_version(terraform) != TERRAFORM_VERSION:
        return [f"Terraform CLI {TERRAFORM_VERSION} is required for the Swift contract check"]

    with tempfile.TemporaryDirectory(prefix="cirrus-swift-contract-") as temp:
        temp_root = Path(temp)
        work = temp_root / "module"
        work.mkdir()
        plugin_dir = temp_root / "plugins"
        plugin_dir.mkdir()
        data_dir = temp_root / "terraform-data"
        cli_config = temp_root / "terraform.rc"
        cli_config.write_text("", encoding="utf-8")
        for path in files:
            shutil.copy2(path, work / path.name)

        env = os.environ.copy()
        for key in tuple(env):
            if key.startswith("TF_"):
                env.pop(key)
        env.update({
            "TF_IN_AUTOMATION": "1",
            "TF_INPUT": "0",
            "TF_CLI_CONFIG_FILE": str(cli_config),
            "TF_DATA_DIR": str(data_dir),
            "CHECKPOINT_DISABLE": "1",
        })
        init = _run(terraform, [
            "init", "-backend=false", "-get=false", "-input=false", "-no-color",
            f"-plugin-dir={plugin_dir}",
        ], work, env)
        if init is None or init.returncode:
            return [INTERFACE_ERROR + "; offline Terraform initialization failed: " + (init.stderr if init else "no process")]

        checked = _run(terraform, ["validate", "-no-color"], work, env)
        if checked is None or checked.returncode:
            return [INTERFACE_ERROR + "; Terraform validation failed"]

        plan = _run_plan(terraform, work, env)
        if plan is None or plan.returncode:
            if plan is not None and "cloud_name" in plan.stderr and "undeclared" in plan.stderr.lower():
                return ["missing variables: cloud_name", INTERFACE_ERROR]
            return [INTERFACE_ERROR + "; offline Terraform planning failed"]
        shown = _run(terraform, ["show", "-json", "contract.tfplan"], work, env)
        if shown is None or shown.returncode:
            return ["Terraform could not inspect the offline Swift contract plan"]
        try:
            plan_data = json.loads(shown.stdout)
        except ValueError:
            return ["Terraform returned invalid JSON for the Swift contract plan"]

        configuration = plan_data.get("configuration") or {}
        if _has_forbidden_configuration(configuration):
            errors.append(INTERFACE_ERROR)
        root_module = configuration.get("root_module") or {}
        variable_names = set((root_module.get("variables") or {}).keys())
        if variable_names != REQUIRED_VARIABLES:
            missing = sorted(REQUIRED_VARIABLES - variable_names)
            errors.append("missing variables: " + ", ".join(missing or sorted(REQUIRED_VARIABLES)))
        output_names = set((root_module.get("outputs") or {}).keys())
        if output_names != {"object_storage_contract"}:
            errors.append("Swift Terraform module must expose only object_storage_contract")
        output = (
            (plan_data.get("planned_values") or {}).get("outputs") or {}
        ).get("object_storage_contract") or {}
        if output.get("value") != EXPECTED_OUTPUT:
            errors.append("planned object_storage_contract must match the private S01-10 interface")
        non_default_variables = (
            ("photo_container_name", "p1"),
            ("reference_container_name", "r1"),
            ("default_retention_seconds", "1"),
        )
        non_default_plan = _run_plan(terraform, work, env, non_default_variables)
        if non_default_plan is None or non_default_plan.returncode:
            errors.append("Terraform must accept valid non-default Swift contract inputs")
        else:
            non_default_shown = _run(terraform, [
                "show", "-json", "contract.tfplan",
            ], work, env)
            try:
                non_default_data = (
                    json.loads(non_default_shown.stdout)
                    if non_default_shown and non_default_shown.returncode == 0 else {}
                )
            except ValueError:
                non_default_data = {}
            non_default_output = (
                (non_default_data.get("planned_values") or {}).get("outputs") or {}
            ).get("object_storage_contract") or {}
            expected_non_default = {
                **EXPECTED_OUTPUT,
                "photo_container_name": "p1",
                "reference_container_name": "r1",
                "default_retention_seconds": 1,
            }
            if non_default_output.get("value") != expected_non_default:
                errors.append(
                    "planned object_storage_contract must preserve valid non-default inputs "
                    "and keep public_read false"
                )
        if errors:
            return errors

        for name, value in INVALID_INPUTS:
            invalid_plan = _run_plan(terraform, work, env, ((name, value),))
            if invalid_plan is None or invalid_plan.returncode == 0:
                errors.append(f"Terraform must reject invalid {name} value")
    return errors


if __name__ == "__main__":
    failures = validate()
    if failures:
        raise SystemExit("FAIL: " + "; ".join(failures))
    print("PASS: S01-10 Terraform interface validates offline, stays private and rejects invalid inputs")
