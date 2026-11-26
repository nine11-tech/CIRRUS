import importlib.util
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


swift = load("local_swift", ROOT / "infrastructure/swift/local_adapter.py")
contract = load("swift_contract", ROOT / "scripts/checks/swift_contract.py")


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

    def test_invalid_inputs_have_stable_failure_modes(self):
        cases = [
            dict(container="bad/name", object_id="object", content=b"x", actor="service", retention_seconds=1),
            dict(container="valid", object_id="object", content=b"", actor="service", retention_seconds=1),
            dict(container="valid", object_id="object", content=b"x", actor="service", retention_seconds=0),
            dict(container="valid", object_id="object", content=b"x", actor="service", retention_seconds=1,
                 readers="recognition-service"),
        ]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(swift.InvalidObject):
                self.adapter.upload(**values)


class SwiftTerraformContractTests(unittest.TestCase):
    def test_repository_contract_is_valid(self):
        self.assertEqual(contract.validate(), [])

    def test_hard_coded_endpoint_or_credentials_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            source = "\n".join(path.read_text() for path in contract.MODULE.glob("*.tf"))
            (module / "main.tf").write_text(source + '\n# auth_url = "https://cloud.invalid"\n')
            self.assertIn("hard-coded endpoint or credential field found", contract.validate(module))

    def test_resource_implementation_is_deferred(self):
        with tempfile.TemporaryDirectory() as temp:
            module = Path(temp)
            source = "\n".join(path.read_text() for path in contract.MODULE.glob("*.tf"))
            (module / "main.tf").write_text(source + '\nresource "openstack_objectstorage_container_v1" "photos" {}\n')
            self.assertIn(
                "S01-10 is interface-only; resources/providers belong to S02-02",
                contract.validate(module),
            )


if __name__ == "__main__":
    unittest.main()
