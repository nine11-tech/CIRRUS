"""Synthetic response regressions, never live deployment evidence."""
import copy
from pathlib import Path
import unittest

from scripts.checks.swift_security_probe import ProbeError, validate


def valid_transcript():
    return {"schema_version": 1, "observed_at": 1800000000, "max_retention_seconds": 3600,
            "expected_containers": ["cirrus-photos", "cirrus-references"],
            "containers": [{"name": name,
                            "head_as_owner": True,
                            "head": {"status": 204, "headers": {"X-Container-Object-Count": "1", "X-Container-Bytes-Used": "42", "X-Storage-Policy": "Policy-0"}},
                            "anonymous_get": {"status": 403, "headers": {}},
                            "objects": [{"name": "synthetic-fixture", "head": {"status": 200, "headers": {"X-Delete-At": "1800000600"}},
                                         "anonymous_get": {"status": 401, "headers": {}},
                                         "encryption": {"source": "operator-backend-roundtrip", "plaintext_sha256": "a" * 64,
                                                        "backend_sha256": "b" * 64, "roundtrip_sha256": "a" * 64,
                                                        "missing_key_rejected": True}}]}
                           for name in ("cirrus-photos", "cirrus-references")]}


class SwiftSecurityProbeTests(unittest.TestCase):
    def setUp(self):
        self.record = valid_transcript()

    def test_private_encrypted_expiring_samples_pass(self):
        self.assertEqual(validate(self.record)["object_samples_checked"], 2)

    def test_public_acls_are_rejected_on_either_container(self):
        for index in (0, 1):
            for acl in (".r:*", ".rlistings", "*:*", ".r:example.invalid"):
                for field in ("X-Container-Read", "X-Container-Write"):
                    sample = copy.deepcopy(self.record)
                    sample["containers"][index]["head"]["headers"][field] = acl
                    with self.subTest(index=index, acl=acl, field=field), self.assertRaises(ProbeError):
                        validate(sample)

    def test_failures_and_missing_evidence_are_rejected(self):
        mutations = [
            lambda item: item["head"].update(status=500),
            lambda item: item.update(head_as_owner=False),
            lambda item: item.pop("head_as_owner"),
            lambda item: item.update(head_as_owner=1),
            lambda item: item["anonymous_get"].update(status=200),
            lambda item: item["anonymous_get"].update(status=404),
            lambda item: item.update(objects=[]),
            lambda item: item["objects"][0]["anonymous_get"].update(status=200),
            lambda item: item["objects"][0]["head"].update(status=503),
            lambda item: item["objects"][0]["head"].update(headers={}),
            lambda item: item["objects"][0].pop("encryption"),
            lambda item: item["objects"][0]["encryption"].update(backend_sha256="a" * 64),
            lambda item: item["objects"][0]["encryption"].update(roundtrip_sha256="c" * 64),
            lambda item: item["objects"][0]["encryption"].update(missing_key_rejected=1),
            lambda item: item["objects"][0]["encryption"].update(source="X-Object-Meta-Encrypted"),
        ]
        for mutation in mutations:
            sample = copy.deepcopy(self.record)
            mutation(sample["containers"][1])
            with self.subTest(mutation=mutation), self.assertRaises(ProbeError):
                validate(sample)

    def test_expiry_boundaries(self):
        for value in ("", "never", "1800000000", "1799999999", "1800003601", "1.8e9", "-1"):
            sample = copy.deepcopy(self.record)
            sample["containers"][0]["objects"][0]["head"]["headers"]["X-Delete-At"] = value
            with self.subTest(value=value), self.assertRaises(ProbeError):
                validate(sample)
        self.record["containers"][0]["objects"][0]["head"]["headers"]["X-Delete-At"] = "1800003600"
        validate(self.record)

    def test_extra_sensitive_fields_and_headers_are_refused(self):
        for mutation in (
            lambda doc: doc.update(auth_token="synthetic-only"),
            lambda doc: doc["containers"][0].update(secret="synthetic-only"),
            lambda doc: doc["containers"][0]["head"]["headers"].update({"X-Auth-Token": "synthetic-only"}),
            lambda doc: doc["containers"][0]["objects"][0]["encryption"].update(key_material="synthetic-only"),
        ):
            sample = copy.deepcopy(self.record)
            mutation(sample)
            with self.subTest(mutation=mutation), self.assertRaises(ProbeError):
                validate(sample)

    def test_incomplete_duplicate_and_malformed_inventory(self):
        for change in ({"containers": []}, {"expected_containers": []}, {"observed_at": True},
                       {"max_retention_seconds": 1.5}, {"schema_version": True}, {"schema_version": 2},
                       {"containers": [self.record["containers"][0]] * 2}):
            with self.subTest(change=change), self.assertRaises(ProbeError):
                validate({**self.record, **change})

    def test_required_stores_cannot_be_omitted_or_replaced(self):
        for names in (["x"], ["cirrus-photos"], ["cirrus-references"]):
            sample = copy.deepcopy(self.record)
            sample["expected_containers"] = names
            sample["containers"] = [copy.deepcopy(sample["containers"][0]) for _ in names]
            for item, name in zip(sample["containers"], names):
                item["name"] = name
            with self.subTest(names=names), self.assertRaisesRegex(ProbeError, "required photos"):
                validate(sample)
        sample = copy.deepcopy(self.record)
        extra = copy.deepcopy(sample["containers"][0])
        extra["name"] = "cirrus-extra"
        sample["expected_containers"].append(extra["name"])
        sample["containers"].append(extra)
        self.assertEqual(validate(sample)["containers_checked"], 3)
        extra["head"]["headers"]["X-Container-Read"] = ".r:*"
        with self.assertRaises(ProbeError):
            validate(sample)

    def test_default_inventory_matches_terraform(self):
        source = (Path(__file__).resolve().parents[1] / "infrastructure/terraform/swift-containers/variables.tf").read_text()
        for name in self.record["expected_containers"]:
            self.assertIn('name = "' + name + '"', source)

    def test_ambiguous_headers_duplicate_objects_and_bad_digests_fail(self):
        mutations = [
            lambda item: item["head"]["headers"].update({"x-storage-policy": "other"}),
            lambda item: item["head"]["headers"].update({"X-Test": "bad\rvalue"}),
            lambda item: item["head"]["headers"].update({"X-Test": "bad\nvalue"}),
            lambda item: item["objects"].append(copy.deepcopy(item["objects"][0])),
            lambda item: item["objects"][0]["encryption"].update(backend_sha256="g" * 64),
            lambda item: item["objects"][0]["encryption"].update(backend_sha256="A" * 64),
            lambda item: item["objects"][0]["encryption"].update(backend_sha256="b" * 63),
        ]
        for mutation in mutations:
            sample = copy.deepcopy(self.record)
            mutation(sample["containers"][0])
            with self.subTest(mutation=mutation), self.assertRaises(ProbeError):
                validate(sample)


if __name__ == "__main__":
    unittest.main()
