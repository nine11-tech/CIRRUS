"""Offline S02-03 Heat topology, fixture and lifecycle classification validation."""
from hashlib import sha256
import json
import ipaddress
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "infrastructure/heat/cirrus-cluster.yaml"
FIXTURE = ROOT / "tests/fixtures/heat/cirrus-cluster.json"
SCHEMA_FIXTURE = ROOT / "tests/fixtures/heat/nova-server-property-schema.json"
HEAT_SCHEMA_REVISION = "93d92b631af81b93b539af8c3366769f77f3c7ab"
PARAMETERS = {"name_prefix", "image_id", "network_id", "ssh_security_group_id",
              "keypair_name", "control_flavor", "general_flavor", "recognition_flavor"}
SERVERS = {"control", "general_worker", "recognition_worker"}
OUTPUTS = {"network_id", "control_id", "general_worker_id", "recognition_worker_id",
           "control_address", "general_worker_address", "recognition_worker_address"}
FLAVOR_PARAMS = {"control": "control_flavor", "general_worker": "general_flavor",
                 "recognition_worker": "recognition_flavor"}
CONSTRAINTS = {
    "image_id": "glance.image",
    "network_id": "neutron.network",
    "keypair_name": "nova.keypair",
    "control_flavor": "nova.flavor",
    "general_flavor": "nova.flavor",
    "recognition_flavor": "nova.flavor",
}
SAFE_IMAGE_UPDATE_POLICY = "REBUILD"
SAFE_FLAVOR_UPDATE_POLICY = "RESIZE"
IMAGE_UPDATE_POLICIES = {
    "REBUILD": "rebuild",
    "REPLACE": "replace",
}
FLAVOR_UPDATE_POLICIES = {"RESIZE": "resize", "REPLACE": "replace"}
STATIC_PROPERTY_LIFECYCLE = {
    "image_update_policy": "in_place",
    "flavor_update_policy": "in_place",
    "key_name": "replace",
    "networks": "in_place",
    "security_groups": "replace",
    "name": "in_place",
}
LIFECYCLE_PROPERTIES = {"image", "flavor"} | set(STATIC_PROPERTY_LIFECYCLE)
IPV4 = re.compile(r"(?<![A-Za-z0-9])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?")
IPV6 = re.compile(r"(?<![\w:])(?:[0-9a-fA-F]*:){2,}[0-9a-fA-F:.]*(?:/\d+)?(?![\w:])")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def address_output(resource):
    return {"get_attr": [resource, "networks", {"get_param": "network_id"}, 0]}


def property_lifecycle(name, image_update_policy=SAFE_IMAGE_UPDATE_POLICY,
                       flavor_update_policy=SAFE_FLAVOR_UPDATE_POLICY):
    """Return the static lifecycle class for one server property.

    The image class is derived from the explicit image_update_policy; the other
    classes are documented assumptions to be exercised on the real stack in S03-20.
    """
    if name == "image":
        try:
            return IMAGE_UPDATE_POLICIES[image_update_policy]
        except KeyError as exc:
            raise ValueError(f"unsupported image_update_policy: {image_update_policy!r}") from exc
    if name == "flavor":
        try:
            return FLAVOR_UPDATE_POLICIES[flavor_update_policy]
        except KeyError as exc:
            raise ValueError(f"unsupported flavor_update_policy: {flavor_update_policy!r}") from exc
    try:
        return STATIC_PROPERTY_LIFECYCLE[name]
    except KeyError as exc:
        raise ValueError(f"unknown lifecycle property: {name!r}") from exc


def lifecycle_classification(image_update_policy=SAFE_IMAGE_UPDATE_POLICY,
                             flavor_update_policy=SAFE_FLAVOR_UPDATE_POLICY):
    return {name: property_lifecycle(name, image_update_policy, flavor_update_policy)
            for name in LIFECYCLE_PROPERTIES}


def template_errors(template, fixture, schema_fixture=None):
    errors = []
    if schema_fixture is None:
        schema_fixture = load(SCHEMA_FIXTURE)
    if template.get("heat_template_version") != "2021-04-16":
        errors.append("unexpected Heat template version")
    parameters = template.get("parameters", {})
    if set(parameters) != PARAMETERS:
        errors.append("template parameter set is incomplete or unexpected")
    if set(fixture.get("parameters", {})) != PARAMETERS:
        errors.append("fixture must supply every template parameter exactly once")
    for name, constraint in CONSTRAINTS.items():
        if {"custom_constraint": constraint} not in parameters.get(name, {}).get("constraints", []):
            errors.append(f"{name} must declare the {constraint} constraint")
    resources = template.get("resources", {})
    if set(resources) != SERVERS or any(value.get("type") != "OS::Nova::Server" for value in resources.values()):
        errors.append("Heat must own exactly the three Nova servers")
    for name, flavor in FLAVOR_PARAMS.items():
        props = resources.get(name, {}).get("properties", {})
        expected = {"image": {"get_param": "image_id"}, "flavor": {"get_param": flavor},
                    "key_name": {"get_param": "keypair_name"},
                    "networks": [{"network": {"get_param": "network_id"}}],
                    "security_groups": [{"get_param": "ssh_security_group_id"}]}
        suffix = {"control": "control", "general_worker": "general",
                  "recognition_worker": "recognition"}[name]
        expected["name"] = {"str_replace": {"template": "$prefix-" + suffix,
                             "params": {"$prefix": {"get_param": "name_prefix"}}}}
        for field, value in expected.items():
            if props.get(field) != value:
                errors.append(f"{name}.{field} must be parameterized")
        policy = props.get("image_update_policy")
        if policy is None:
            errors.append(f"{name}.image_update_policy must be set explicitly to {SAFE_IMAGE_UPDATE_POLICY!r}")
        elif policy != SAFE_IMAGE_UPDATE_POLICY:
            errors.append(f"{name}.image_update_policy must be {SAFE_IMAGE_UPDATE_POLICY!r}, not {policy!r}")
        flavor_policy = props.get("flavor_update_policy")
        if flavor_policy is None:
            errors.append(
                f"{name}.flavor_update_policy must be set explicitly to {SAFE_FLAVOR_UPDATE_POLICY!r}")
        elif flavor_policy != SAFE_FLAVOR_UPDATE_POLICY:
            errors.append(
                f"{name}.flavor_update_policy must be {SAFE_FLAVOR_UPDATE_POLICY!r}, "
                f"not {flavor_policy!r}")
    if IPV4.search(json.dumps(template)):
        errors.append("template contains a hard-coded IPv4 address or range")
    for candidate in IPV6.findall(json.dumps(template)):
        try:
            address = ipaddress.ip_interface(candidate)
        except ValueError:
            continue
        if address.version == 6:
            errors.append("template contains a hard-coded IPv6 address or range")
            break
    outputs = template.get("outputs", {})
    if set(outputs) != OUTPUTS:
        errors.append("template outputs are incomplete or unexpected")
    if outputs.get("network_id") != {"value": {"get_param": "network_id"}}:
        errors.append("network_id output must reference get_param network_id")
    for resource in SERVERS:
        output = "control_id" if resource == "control" else resource + "_id"
        if outputs.get(output) != {"value": {"get_resource": resource}}:
            errors.append(f"{output} must reference get_resource {resource}")
    for resource, output in (("control", "control_address"),
                             ("general_worker", "general_worker_address"),
                             ("recognition_worker", "recognition_worker_address")):
        if outputs.get(output) != {"value": address_output(resource)}:
            errors.append(f"{output} must use get_attr networks/<network>/0")
    if "first_address" in json.dumps(template):
        errors.append("template must not use the ambiguous first_address attribute")
    if set(fixture.get("expected_outputs", [])) != OUTPUTS:
        errors.append("fixture output contract is incomplete or unexpected")
    if fixture.get("expected_lifecycle") != lifecycle_classification():
        errors.append("fixture lifecycle classification is incomplete or misleading")
    source = schema_fixture.get("source", {})
    schema_properties = schema_fixture.get("properties", {})
    schema_driven = {"name", "image_update_policy", "flavor_update_policy", "key_name",
                     "networks", "security_groups"}
    expected_source = {
        "repository": "openstack/heat",
        "path": "heat/engine/resources/openstack/nova/server.py",
        "revision": HEAT_SCHEMA_REVISION,
    }
    if source != expected_source:
        errors.append("Nova server property schema fixture must use the pinned Heat source")
    if set(schema_properties) != schema_driven | {"image", "flavor"} or any(
            not isinstance(value, bool) for value in schema_properties.values()):
        errors.append("Nova server property schema fixture is incomplete or invalid")
    else:
        schema_lifecycle = {name: "in_place" if schema_properties[name] else "replace"
                            for name in schema_driven}
        for name, expected in schema_lifecycle.items():
            if STATIC_PROPERTY_LIFECYCLE.get(name) != expected:
                errors.append(f"{name} lifecycle classification disagrees with the pinned Heat schema")
        for name in ("image", "flavor"):
            if not schema_properties[name]:
                errors.append(f"Heat schema no longer allows updating {name}; review its policy classification")
    return errors


def desired_digest(template, parameters):
    value = json.dumps({"template": template, "parameters": parameters}, sort_keys=True,
                       separators=(",", ":"))
    return sha256(value.encode()).hexdigest()


def revision_action(current_digest, desired_digest_value, *, delete=False):
    """Compare desired and current revision digests; this is not a Heat plan."""
    if delete:
        return "DELETE" if current_digest is not None else "NOOP"
    if current_digest is None:
        return "CREATE"
    return "NOOP" if current_digest == desired_digest_value else "UPDATE"


def validate(template_path=TEMPLATE, fixture_path=FIXTURE):
    template, fixture = load(template_path), load(fixture_path)
    errors = template_errors(template, fixture, load(SCHEMA_FIXTURE))
    if errors:
        raise ValueError("; ".join(errors))
    desired = desired_digest(template, fixture["parameters"])
    sequence = [revision_action(None, desired), revision_action(desired, desired),
                revision_action("0" * 64, desired), revision_action(desired, desired, delete=True),
                revision_action(None, desired, delete=True)]
    if sequence != ["CREATE", "NOOP", "UPDATE", "DELETE", "NOOP"]:
        raise ValueError("revision comparison sequence is not idempotent")
    return {"desired_digest": desired, "revision_actions": sequence,
            "property_lifecycle": lifecycle_classification(),
            "outputs": sorted(OUTPUTS), "servers": sorted(SERVERS)}


if __name__ == "__main__":
    print(json.dumps(validate(), sort_keys=True))
    print("PASS: S02-03 parameterized Heat topology, constraints and revision fixtures")
