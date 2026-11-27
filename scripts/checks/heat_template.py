"""Offline S02-03 Heat topology, fixture and lifecycle validation."""
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "infrastructure/heat/cirrus-cluster.yaml"
FIXTURE = ROOT / "tests/fixtures/heat/cirrus-cluster.json"
PARAMETERS = {"name_prefix", "image_id", "network_id", "ssh_security_group_id",
              "keypair_name", "control_flavor", "general_flavor", "recognition_flavor"}
SERVERS = {"control", "general_worker", "recognition_worker"}
OUTPUTS = {"network_id", "control_id", "general_worker_id", "recognition_worker_id",
           "control_address", "general_worker_address", "recognition_worker_address"}
IPV4 = re.compile(r"(?<![A-Za-z0-9])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def template_errors(template, fixture):
    errors = []
    if template.get("heat_template_version") != "2021-04-16":
        errors.append("unexpected Heat template version")
    if set(template.get("parameters", {})) != PARAMETERS:
        errors.append("template parameter set is incomplete or unexpected")
    if set(fixture.get("parameters", {})) != PARAMETERS:
        errors.append("fixture must supply every template parameter exactly once")
    resources = template.get("resources", {})
    if set(resources) != SERVERS or any(value.get("type") != "OS::Nova::Server" for value in resources.values()):
        errors.append("Heat must own exactly the three Nova servers")
    flavor_params = {"control": "control_flavor", "general_worker": "general_flavor",
                     "recognition_worker": "recognition_flavor"}
    for name, flavor in flavor_params.items():
        props = resources.get(name, {}).get("properties", {})
        expected = {"image": {"get_param": "image_id"}, "flavor": {"get_param": flavor},
                    "key_name": {"get_param": "keypair_name"},
                    "networks": [{"network": {"get_param": "network_id"}}],
                    "security_groups": [{"get_param": "ssh_security_group_id"}]}
        for field, value in expected.items():
            if props.get(field) != value:
                errors.append(f"{name}.{field} must be parameterized")
    if IPV4.search(json.dumps(template)):
        errors.append("template contains a hard-coded IPv4 address or range")
    if set(template.get("outputs", {})) != OUTPUTS:
        errors.append("template outputs are incomplete or unexpected")
    if set(fixture.get("expected_outputs", [])) != OUTPUTS:
        errors.append("fixture output contract is incomplete or unexpected")
    return errors


def desired_digest(template, parameters):
    value = json.dumps({"template": template, "parameters": parameters}, sort_keys=True,
                       separators=(",", ":"))
    return sha256(value.encode()).hexdigest()


def lifecycle_action(current_digest, desired, *, delete=False):
    if delete:
        return "DELETE" if current_digest is not None else "NOOP"
    if current_digest is None:
        return "CREATE"
    return "NOOP" if current_digest == desired else "UPDATE"


def validate(template_path=TEMPLATE, fixture_path=FIXTURE):
    template, fixture = load(template_path), load(fixture_path)
    errors = template_errors(template, fixture)
    if errors:
        raise ValueError("; ".join(errors))
    desired = desired_digest(template, fixture["parameters"])
    sequence = [lifecycle_action(None, desired), lifecycle_action(desired, desired),
                lifecycle_action("0" * 64, desired), lifecycle_action(desired, desired, delete=True),
                lifecycle_action(None, desired, delete=True)]
    if sequence != ["CREATE", "NOOP", "UPDATE", "DELETE", "NOOP"]:
        raise ValueError("lifecycle plan is not idempotent")
    return {"desired_digest": desired, "lifecycle": sequence,
            "outputs": sorted(OUTPUTS), "servers": sorted(SERVERS)}


if __name__ == "__main__":
    print(json.dumps(validate(), sort_keys=True))
    print("PASS: S02-03 parameterized Heat topology and idempotent lifecycle fixtures")
