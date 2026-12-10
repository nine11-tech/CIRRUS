"""Fast, offline checks for the S03-19 rehearsal boundaries and values."""

import json
from pathlib import Path
import unittest

import jsonschema


ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "infrastructure/kubernetes/ha-data"


class HAConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.values = json.loads((CHART / "values.yaml").read_text())
        cls.schema = json.loads((CHART / "values.schema.json").read_text())

    def test_values_and_rejection(self):
        jsonschema.validate(self.values, self.schema)
        bad = dict(self.values)
        bad["kafka"] = {**self.values["kafka"], "replicationFactor": 1}
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, self.schema)
        bad["kafka"] = self.values["kafka"]
        bad["postgresql"] = {**self.values["postgresql"], "standbyReplicas": 0}
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, self.schema)

    def test_replication_and_resources(self):
        pg, kafka = self.values["postgresql"], self.values["kafka"]
        self.assertEqual(pg["primaryReplicas"], 1)
        self.assertGreaterEqual(pg["standbyReplicas"], 1)
        self.assertEqual(pg["walLevel"], "replica")
        self.assertGreaterEqual(kafka["replicationFactor"], 2)
        self.assertLessEqual(kafka["minInsyncReplicas"], kafka["replicationFactor"])
        self.assertLessEqual(kafka["replicationFactor"], kafka["replicas"])
        for component in (pg, kafka):
            self.assertIn("requests", component["resources"])
            self.assertIn("limits", component["resources"])
            self.assertTrue(component["storage"])
            self.assertIn("@sha256:", component["image"])

    def test_pdb_selectors_and_secret_reference(self):
        template = (CHART / "templates/pdb.yaml").read_text()
        self.assertIn("app.kubernetes.io/component: postgresql", template)
        self.assertIn("app.kubernetes.io/component: kafka", template)
        self.assertEqual(self.values["pdb"]["kafkaMinAvailable"], 2)
        self.assertEqual(self.values["pdb"]["postgresqlMinAvailable"], 1)
        self.assertEqual(self.values["postgresql"]["authRef"], "cirrus-postgres-ha")
        self.assertNotIn("password:", (CHART / "values.yaml").read_text().lower())

    def test_isolated_compose(self):
        compose = (ROOT / "infrastructure/compose/ha-kafka.yaml").read_text()
        for node in (1, 2, 3):
            self.assertIn(f"  kafka{node}:\n", compose)
            self.assertIn(f"KAFKA_NODE_ID: {node}", compose)
            self.assertIn(f"  kafka{node}-data:\n", compose)
        self.assertNotIn("    ports:", compose)
        self.assertIn("@sha256:", compose)


if __name__ == "__main__":
    unittest.main()
