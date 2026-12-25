import importlib.util
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("heat_template", ROOT / "scripts/checks/heat_template.py")
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


class HeatTemplateTests(unittest.TestCase):
    def setUp(self):
        self.template = checks.load(checks.TEMPLATE)
        self.fixture = checks.load(checks.FIXTURE)
        self.schema_fixture = checks.load(checks.SCHEMA_FIXTURE)

    def test_repository_template_and_fixture_pass(self):
        result = checks.validate()
        self.assertEqual(result["servers"], ["control", "general_worker", "recognition_worker"])
        self.assertEqual(result["revision_actions"], ["CREATE", "NOOP", "UPDATE", "DELETE", "NOOP"])
        self.assertEqual(result["property_lifecycle"], checks.lifecycle_classification())

    def test_every_host_value_must_be_parameterized(self):
        changed = deepcopy(self.template)
        changed["resources"]["control"]["properties"]["image"] = "fixture-image-id"
        self.assertIn("control.image must be parameterized", checks.template_errors(changed, self.fixture))

    def test_hard_coded_ip_is_rejected(self):
        changed = deepcopy(self.template)
        changed["resources"]["control"]["properties"]["networks"] = [{"fixed_ip": "10.20.0.10"}]
        self.assertIn("template contains a hard-coded IPv4 address or range",
                      checks.template_errors(changed, self.fixture))

    def test_id_outputs_must_reference_the_corresponding_resources(self):
        for resource in checks.SERVERS:
            with self.subTest(resource=resource):
                changed = deepcopy(self.template)
                output = "control_id" if resource == "control" else resource + "_id"
                other = next(name for name in checks.SERVERS if name != resource)
                changed["outputs"][output] = {"value": {"get_resource": other}}
                self.assertIn(f"{output} must reference get_resource {resource}",
                              checks.template_errors(changed, self.fixture))

    def test_network_output_must_reference_the_parameter(self):
        for value in ("fixed-network", {"get_param": "image_id"}):
            with self.subTest(value=value):
                changed = deepcopy(self.template)
                changed["outputs"]["network_id"] = {"value": value}
                self.assertIn("network_id output must reference get_param network_id",
                              checks.template_errors(changed, self.fixture))

    def test_each_server_name_must_derive_from_name_prefix(self):
        for resource in checks.SERVERS:
            changed = deepcopy(self.template)
            changed["resources"][resource]["properties"]["name"] = "fixed-name"
            self.assertIn(f"{resource}.name must be parameterized",
                          checks.template_errors(changed, self.fixture))

    def test_hard_coded_ipv6_addresses_and_ranges_are_rejected(self):
        for address in ("2001:db8::1", "::1", "::", "2001:db8::/64",
                        "::ffff:192.0.2.1", "2001:0db8:0000:0000:0000:0000:0000:0001"):
            with self.subTest(address=address):
                changed = deepcopy(self.template)
                changed["description"] = "guest address " + address
                self.assertIn("template contains a hard-coded IPv6 address or range",
                              checks.template_errors(changed, self.fixture))

    def test_missing_parameter_and_output_are_rejected(self):
        fixture = deepcopy(self.fixture)
        del fixture["parameters"]["network_id"]
        fixture["expected_outputs"].remove("network_id")
        errors = checks.template_errors(self.template, fixture)
        self.assertIn("fixture must supply every template parameter exactly once", errors)
        self.assertIn("fixture output contract is incomplete or unexpected", errors)

    def test_revision_actions_are_idempotent(self):
        desired = "1" * 64
        self.assertEqual(checks.revision_action(None, desired), "CREATE")
        self.assertEqual(checks.revision_action(desired, desired), "NOOP")
        self.assertEqual(checks.revision_action("2" * 64, desired), "UPDATE")
        self.assertEqual(checks.revision_action(desired, desired, delete=True), "DELETE")
        self.assertEqual(checks.revision_action(None, desired, delete=True), "NOOP")

    def test_every_server_explicitly_sets_the_safe_image_update_policy(self):
        for name in checks.SERVERS:
            self.assertEqual(self.template["resources"][name]["properties"]["image_update_policy"],
                             checks.SAFE_IMAGE_UPDATE_POLICY)

    def test_missing_image_update_policy_is_rejected(self):
        changed = deepcopy(self.template)
        del changed["resources"]["control"]["properties"]["image_update_policy"]
        self.assertIn("control.image_update_policy must be set explicitly to 'REBUILD'",
                      checks.template_errors(changed, self.fixture))

    def test_unsafe_image_update_policy_is_rejected(self):
        changed = deepcopy(self.template)
        changed["resources"]["general_worker"]["properties"]["image_update_policy"] = "REPLACE"
        self.assertIn("general_worker.image_update_policy must be 'REBUILD', not 'REPLACE'",
                      checks.template_errors(changed, self.fixture))

    def test_invalid_and_wrong_case_image_update_policy_is_rejected(self):
        for policy in ("sometimes", "rebuild", "REBUILD_PRESERVE_EPHEMERAL", ""):
            with self.subTest(policy=policy):
                changed = deepcopy(self.template)
                changed["resources"]["recognition_worker"]["properties"]["image_update_policy"] = policy
                self.assertIn(
                    "recognition_worker.image_update_policy must be "
                    f"'REBUILD', not '{policy}'",
                              checks.template_errors(changed, self.fixture))

    def test_every_server_explicitly_sets_resize_flavor_policy(self):
        for name in checks.SERVERS:
            self.assertEqual(self.template["resources"][name]["properties"]["flavor_update_policy"],
                             checks.SAFE_FLAVOR_UPDATE_POLICY)

    def test_missing_or_replacement_flavor_policy_is_rejected(self):
        missing = deepcopy(self.template)
        del missing["resources"]["control"]["properties"]["flavor_update_policy"]
        self.assertIn("control.flavor_update_policy must be set explicitly to 'RESIZE'",
                      checks.template_errors(missing, self.fixture))
        replacement = deepcopy(self.template)
        replacement["resources"]["general_worker"]["properties"]["flavor_update_policy"] = "REPLACE"
        self.assertIn("general_worker.flavor_update_policy must be 'RESIZE', not 'REPLACE'",
                      checks.template_errors(replacement, self.fixture))

    def test_image_updates_use_supported_rebuild_policy(self):
        for name in checks.SERVERS:
            self.assertEqual(self.template["resources"][name]["properties"]["image_update_policy"],
                             "REBUILD")

    def test_security_group_lifecycle_matches_pinned_heat_schema(self):
        self.assertFalse(self.schema_fixture["properties"]["security_groups"])
        self.assertEqual(checks.lifecycle_classification()["security_groups"], "replace")
        changed = deepcopy(self.schema_fixture)
        changed["properties"]["security_groups"] = True
        errors = checks.template_errors(self.template, self.fixture, changed)
        self.assertIn("security_groups lifecycle classification disagrees with the pinned Heat schema", errors)

    def test_schema_fixture_must_match_pinned_heat_revision(self):
        changed = deepcopy(self.schema_fixture)
        changed["source"]["revision"] = "0" * 40
        self.assertIn("Nova server property schema fixture must use the pinned Heat source",
                      checks.template_errors(self.template, self.fixture, changed))

    def test_schema_fixture_requires_exactly_the_expected_boolean_properties(self):
        missing = deepcopy(self.schema_fixture)
        del missing["properties"]["name"]
        self.assertIn("Nova server property schema fixture is incomplete or invalid",
                      checks.template_errors(self.template, self.fixture, missing))
        malformed = deepcopy(self.schema_fixture)
        malformed["properties"]["name"] = "true"
        self.assertIn("Nova server property schema fixture is incomplete or invalid",
                      checks.template_errors(self.template, self.fixture, malformed))

    def test_heat_schema_must_allow_image_and_flavor_updates(self):
        for field in ("image", "flavor"):
            with self.subTest(field=field):
                changed = deepcopy(self.schema_fixture)
                changed["properties"][field] = False
                errors = checks.template_errors(self.template, self.fixture, changed)
                self.assertIn(f"Heat schema no longer allows updating {field}; review its policy classification",
                              errors)

    def test_required_custom_constraints_are_declared(self):
        for name, constraint in checks.CONSTRAINTS.items():
            self.assertIn({"custom_constraint": constraint}, self.template["parameters"][name]["constraints"])

    def test_missing_custom_constraint_is_rejected(self):
        changed = deepcopy(self.template)
        changed["parameters"]["image_id"]["constraints"] = []
        self.assertIn("image_id must declare the glance.image constraint",
                      checks.template_errors(changed, self.fixture))

    def test_legacy_invalid_constraint_syntax_is_rejected(self):
        changed = deepcopy(self.template)
        changed["parameters"]["image_id"]["constraints"] = [{"glance.image": {}}]
        self.assertIn("image_id must declare the glance.image constraint",
                      checks.template_errors(changed, self.fixture))

    def test_address_outputs_use_network_index(self):
        for resource, output in (("control", "control_address"),
                                 ("general_worker", "general_worker_address"),
                                 ("recognition_worker", "recognition_worker_address")):
            self.assertEqual(self.template["outputs"][output],
                             {"value": {"get_attr": [resource, "networks",
                                                     {"get_param": "network_id"}, 0]}})

    def test_first_address_output_is_rejected(self):
        changed = deepcopy(self.template)
        changed["outputs"]["control_address"] = {"value": {"get_attr": ["control", "first_address"]}}
        errors = checks.template_errors(changed, self.fixture)
        self.assertIn("control_address must use get_attr networks/<network>/0", errors)
        self.assertIn("template must not use the ambiguous first_address attribute", errors)

    def test_lifecycle_classification_is_static_and_policy_derived(self):
        classification = checks.lifecycle_classification()
        self.assertEqual(set(classification), checks.LIFECYCLE_PROPERTIES)
        self.assertEqual(classification["image"], "rebuild")
        self.assertEqual(checks.property_lifecycle("image", "REBUILD"), "rebuild")
        self.assertEqual(checks.property_lifecycle("image", "REPLACE"), "replace")
        self.assertEqual(checks.property_lifecycle("flavor", flavor_update_policy="RESIZE"), "resize")
        self.assertEqual(checks.property_lifecycle("flavor", flavor_update_policy="REPLACE"), "replace")
        self.assertEqual(classification["key_name"], "replace")
        self.assertEqual(classification["networks"], "in_place")

    def test_unsupported_or_unknown_lifecycle_inputs_are_rejected(self):
        for policy in ("sometimes", "rebuild", ""):
            with self.subTest(policy=policy):
                with self.assertRaises(ValueError):
                    checks.property_lifecycle("image", policy)
        with self.assertRaises(ValueError):
            checks.property_lifecycle("unknown")
        with self.assertRaises(ValueError):
            checks.property_lifecycle("flavor", flavor_update_policy="resize")

    def test_fixture_misleading_lifecycle_claim_is_rejected(self):
        fixture = deepcopy(self.fixture)
        fixture["expected_lifecycle"]["image"] = "replace"
        self.assertIn("fixture lifecycle classification is incomplete or misleading",
                      checks.template_errors(self.template, fixture))

    def test_fixture_lifecycle_boundary_requires_every_property(self):
        fixture = deepcopy(self.fixture)
        del fixture["expected_lifecycle"]["key_name"]
        self.assertIn("fixture lifecycle classification is incomplete or misleading",
                      checks.template_errors(self.template, fixture))


if __name__ == "__main__":
    unittest.main()
