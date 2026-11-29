import importlib.util
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


swift = load("local_swift", ROOT / "infrastructure/swift/local_adapter.py")
contract = load("swift_contract", ROOT / "scripts/checks/swift_contract.py")


def copy_contract_module(destination):
    for source_file in contract.MODULE.glob("*.tf"):
        shutil.copy2(source_file, destination / source_file.name)


def replace_in_contract(module, original, replacement):
    for path in sorted(module.glob("*.tf")):
        source = path.read_text()
        if original in source:
            path.write_text(source.replace(original, replacement, 1))
            return True
    return False


class SwiftAdapterTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.adapter = swift.LocalSwiftAdapter(clock=lambda: self.now)
        self.ref = self.adapter.upload(
            container="cirrus-photos", object_id="synthetic-photo",
            content=b"synthetic-image", actor="attendance-service",
            readers=("recognition-service",), retention_seconds=60,
        )

    def test_upload_returns_existing_contract_shape_and_authorized_fetches(self):
        self.assertEqual(self.ref.container, "cirrus-photos")
        self.assertEqual(self.ref.object_id, "synthetic-photo")
        self.assertRegex(self.ref.etag, r"^[0-9a-f]{32}$")
        self.assertEqual(self.ref.delete_at, 1060)
        self.assertEqual(
            self.adapter.fetch(self.ref, actor="recognition-service"),
            b"synthetic-image",
        )

    def test_private_read_and_delete_are_denied(self):
        with self.assertRaises(swift.AccessDenied):
            self.adapter.fetch(self.ref, actor="anonymous")
        with self.assertRaises(swift.AccessDenied):
            self.adapter.delete(self.ref, actor="anonymous")
        with self.assertRaises(swift.AccessDenied):
            self.adapter.delete(self.ref, actor="recognition-service")
        self.assertEqual(self.adapter.fetch(self.ref, actor="attendance-service"), b"synthetic-image")

    def test_retention_expires_at_exact_boundary(self):
        self.now = self.ref.delete_at
        with self.assertRaises(swift.RetentionExpired):
            self.adapter.fetch(self.ref, actor="attendance-service")
        with self.assertRaises(swift.ObjectNotFound):
            self.adapter.fetch(self.ref, actor="attendance-service")

    def test_authorized_delete_removes_object(self):
        self.adapter.delete(self.ref, actor="attendance-service")
        with self.assertRaises(swift.ObjectNotFound):
            self.adapter.fetch(self.ref, actor="attendance-service")

    def test_conflicts_and_tampered_references_fail_closed(self):
        with self.assertRaises(swift.ObjectConflict):
            self.adapter.upload(container="cirrus-photos", object_id="synthetic-photo",
                                content=b"other", actor="attendance-service",
                                retention_seconds=60)
        with self.assertRaises(swift.ObjectNotFound):
            self.adapter.fetch(replace(self.ref, etag="0" * 32), actor="attendance-service")

    def test_expired_name_can_be_reused_only_after_the_retention_boundary(self):
        self.now = self.ref.delete_at - 1
        with self.assertRaises(swift.ObjectConflict):
            self.adapter.upload(container=self.ref.container, object_id=self.ref.object_id,
                                content=b"replacement", actor="attendance-service",
                                retention_seconds=60)
        self.now = self.ref.delete_at
        replacement = self.adapter.upload(
            container=self.ref.container, object_id=self.ref.object_id,
            content=b"replacement", actor="attendance-service", retention_seconds=60,
        )
        self.assertNotEqual(replacement.etag, self.ref.etag)
        self.assertEqual(self.adapter.fetch(replacement, actor="attendance-service"), b"replacement")

    def test_invalid_inputs_have_stable_failure_modes(self):
        cases = [
            dict(container="bad/name", object_id="object", content=b"x", actor="service", retention_seconds=1),
            dict(container="valid", object_id="object", content=b"", actor="service", retention_seconds=1),
            dict(container="valid", object_id="object", content=b"x", actor="service", retention_seconds=0),
            dict(container="valid", object_id="object", content=b"x", actor="service", retention_seconds=True),
            dict(container="valid", object_id="object", content=b"x", actor="service", retention_seconds=1,
                 readers="recognition-service"),
            dict(container="valid", object_id="object", content=b"x", actor="service", retention_seconds=1,
                 readers=("",)),
            dict(container="valid", object_id="object", content=b"x", actor="service", retention_seconds=1,
                 readers=(" recognition-service",)),
        ]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(swift.InvalidObject):
                self.adapter.upload(**values)

    def test_blank_or_untrimmed_actors_are_denied(self):
        for actor in ("", " ", " service", "service "):
            with self.subTest(actor=actor), self.assertRaises(swift.AccessDenied):
                self.adapter.upload(container="valid", object_id="object", content=b"x",
                                    actor=actor, retention_seconds=1)


class SwiftTerraformContractTests(unittest.TestCase):
    def test_repository_contract_is_valid(self):
        self.assertEqual(contract.validate(), [])

    def test_hard_coded_endpoint_or_credentials_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            copy_contract_module(module)
            (module / "extra.tf").write_text(
                'provider "openstack" { auth_url = "https://cloud.invalid" }\n'
            )
            self.assertTrue(contract.validate(module))

    def test_comments_cannot_satisfy_private_or_version_checks(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            copy_contract_module(module)
            replace_in_contract(module, 'required_version = "= 1.17.1"',
                                '# required_version = "= 1.17.1"')
            replace_in_contract(module, "public_read               = false",
                                "public_read = true # public_read = false")
            errors = contract.validate(module)
            self.assertIn("Terraform must be pinned exactly to 1.17.1 in versions.tf", errors)
            self.assertTrue(errors)

    def test_private_flag_must_be_in_outputs_file(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            for source_file in contract.MODULE.glob("*.tf"):
                payload = source_file.read_text()
                if source_file.name == "outputs.tf":
                    payload = payload.replace("public_read               = false", "public_read = true")
                (module / source_file.name).write_text(payload)
            self.assertTrue(any("object_storage_contract" in error
                                for error in contract.validate(module)))

    def test_private_flag_rejects_expressions_that_evaluate_to_true(self):
        expressions = ("false || true", "false ? false : true",
                       'var.default_retention_seconds != 86400')
        for expression in expressions:
            with self.subTest(expression=expression), tempfile.TemporaryDirectory() as temp:
                module = Path(temp)
                for source_file in contract.MODULE.glob("*.tf"):
                    payload = source_file.read_text()
                    if source_file.name == "outputs.tf":
                        payload = payload.replace("public_read               = false",
                                                  f"public_read = {expression}")
                    (module / source_file.name).write_text(payload)
                errors = contract.validate(module)
                self.assertIn(
                    "planned object_storage_contract must preserve valid non-default inputs "
                    "and keep public_read false",
                    errors,
                )

    def test_valid_non_default_inputs_must_flow_to_exact_private_output(self):
        for original, replacement in (
            ("photo_container_name      = var.photo_container_name",
             'photo_container_name      = "cirrus-photos"'),
            ("reference_container_name  = var.reference_container_name",
             'reference_container_name  = "cirrus-references"'),
        ):
            with self.subTest(original=original), tempfile.TemporaryDirectory() as temp:
                module = Path(temp)
                copy_contract_module(module)
                self.assertTrue(replace_in_contract(module, original, replacement))
                self.assertIn(
                    "planned object_storage_contract must preserve valid non-default inputs "
                    "and keep public_read false",
                    contract.validate(module),
                )

    def test_network_capable_configuration_is_rejected_before_terraform_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            copy_contract_module(module)
            (module / "remote.tf").write_text(
                'data "terraform_remote_state" "external" {\n'
                '  backend = "http"\n'
                '  config = { address = "http://127.0.0.1:9/state" }\n'
                '}\n'
            )
            with patch.object(contract, "_terraform_version") as version:
                errors = contract.validate(module)
            self.assertTrue(any("unsupported Terraform blocks" in error for error in errors), errors)
            version.assert_not_called()

    def test_locals_and_cloud_name_defaults_are_rejected(self):
        cases = (
            ("local.tf", 'locals { password = "synthetic" }\n', "unsupported Terraform blocks"),
            ("variables.tf", 'variable "cloud_name" {\n  type = string\n  default = "synthetic"\n}\n',
             "cloud_name must not have a default"),
        )
        for filename, payload, expected in cases:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as temp:
                module = Path(temp)
                copy_contract_module(module)
                if filename == "variables.tf":
                    (module / filename).write_text(payload)
                else:
                    (module / filename).write_text(payload)
                self.assertTrue(any(expected in error for error in contract.validate(module)))

    def test_extra_variable_output_and_tfvars_are_rejected_explicitly(self):
        cases = (
            ("extra.tf", 'variable "extra" {\n  type = string\n  default = "x"\n}\n',
             "exactly the four required variables"),
            ("extra.tf", 'output "extra" {\n  value = "x"\n}\n',
             "expose only object_storage_contract"),
            ("terraform.tfvars", 'cloud_name = "other"\n',
             "Implicit Terraform variable files are forbidden"),
        )
        for filename, payload, expected in cases:
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as temp:
                module = Path(temp)
                copy_contract_module(module)
                (module / filename).write_text(payload)
                self.assertTrue(any(expected in error for error in contract.validate(module)))

    def test_cli_version_is_checked_and_tf_environment_is_cleared(self):
        with patch.object(contract, "_terraform_version", return_value="1.15.5"):
            errors = contract.validate()
        self.assertEqual(errors, ["Terraform CLI 1.17.1 is required for the Swift contract check"])

        with patch.dict("os.environ", {"TF_WORKSPACE": "unexpected", "TF_VAR_cloud_name": "leak"}):
            self.assertEqual(contract.validate(), [])

    def test_resource_implementation_is_deferred(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            copy_contract_module(module)
            (module / "extra.tf").write_text(
                'resource "openstack_objectstorage_container_v1" "photos" {}\n'
            )
            self.assertTrue(any(error.startswith(
                "S01-10 is interface-only; modules/data/resources/providers belong to S02-02"
            ) for error in contract.validate(module)))

    def test_modules_data_json_and_override_files_are_rejected(self):
        cases = {
            "module": ('extra.tf', 'module "x" { source = "./x" }\n'),
            "module_no_space": ('extra.tf', 'module"x" { source = "./x" }\n'),
            "data": ('extra.tf', 'data "openstack_identity_auth_scope_v3" "x" {}\n'),
            "data_unquoted_labels": ('extra.tf', 'data terraform_remote_state s {}\n'),
            "resource_unquoted_labels": ('extra.tf', 'resource terraform_data x {}\n'),
            "provider": ('extra.tf', 'provider "openstack" {}\n'),
            "provider_unquoted_label": ('extra.tf', 'provider openstack {}\n'),
            "json": ('extra.tf.json', '{}\n'),
            "override": ('versions_override.tf', 'terraform { required_version = ">= 1.0" }\n'),
        }
        for name, (filename, payload) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                module = Path(temp)
                for source_file in contract.MODULE.glob("*.tf"):
                    (module / source_file.name).write_text(source_file.read_text())
                (module / filename).write_text(payload)
                self.assertTrue(contract.validate(module))

    def test_required_variables_and_validation_rules_are_enforced(self):
        mutations = (
            ('variable "cloud_name"', 'variable "missing_cloud_name"'),
            ('required_version = "= 1.17.1"', 'required_version = ">= 1.0"'),
            ('public_read               = false', 'public_read               = true'),
            ('regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", var.photo_container_name)', 'true'),
            ('floor(var.default_retention_seconds) == var.default_retention_seconds', 'true'),
            ('var.reference_container_name != var.photo_container_name', 'true'),
        )
        for original, replacement in mutations:
            with self.subTest(original=original), tempfile.TemporaryDirectory() as temp:
                module = Path(temp)
                copy_contract_module(module)
                self.assertTrue(replace_in_contract(module, original, replacement), original)
                self.assertTrue(contract.validate(module))

    def test_required_validation_text_elsewhere_cannot_replace_variable_guard(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            copy_contract_module(module)
            self.assertTrue(replace_in_contract(
                module,
                'condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", var.photo_container_name))',
                "condition = true",
            ))
            errors = contract.validate(module)
            self.assertTrue(any("photo_container_name" in error for error in errors), errors)

    def test_missing_variable_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            for source_file in contract.MODULE.glob("*.tf"):
                payload = source_file.read_text()
                if source_file.name == "variables.tf":
                    payload = payload.replace('variable "cloud_name"', 'variable "other_name"', 1)
                (module / source_file.name).write_text(payload)
            self.assertTrue(contract.validate(module))


if __name__ == "__main__":
    unittest.main()
