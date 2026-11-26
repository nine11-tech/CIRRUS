"""Validate the S01-16 single-host architecture plan without cloud access."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "infrastructure/architecture/single-host-plan.json"
REQUIRED = {
    "Keystone", "Nova", "Neutron", "Glance", "Swift", "Heat", "Terraform",
    "k3s", "PostgreSQL", "Kafka", "observability", "auth", "students",
    "attendance", "notifications", "recognition", "teacher-web", "model-weights",
}
MODELS = {"IaaS", "IaaS-tooling", "IaaS-data", "PaaS-like", "SaaS"}


def validate(path=PLAN):
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = []
    if data.get("status") != "planned_not_deployed":
        errors.append("plan must not claim deployment evidence")
    components = data.get("components", [])
    names = [item.get("name") for item in components]
    if len(names) != len(set(names)):
        errors.append("component names must be unique")
    missing = REQUIRED - set(names)
    if missing:
        errors.append("missing components: " + ", ".join(sorted(missing)))
    for item in components:
        if item.get("model") not in MODELS or not item.get("placement") or not item.get("reason"):
            errors.append(f"incomplete component classification: {item.get('name')}")
    host = data.get("host", {})
    guests = data.get("guests", [])
    guest_ram = sum(item.get("ram_gib", 0) for item in guests)
    total = guest_ram + host.get("host_and_devstack_ram_gib", 0) + host.get("reserved_headroom_ram_gib", 0)
    available = host.get("openstack_vm_ram_gib", 0)
    if total != available:
        errors.append(f"RAM budget must equal {available} GiB, got {total} GiB")
    if available <= 0 or host.get("reserved_headroom_ram_gib", 0) / available < 0.15:
        errors.append("reserved RAM headroom must be at least 15%")
    roles = {item.get("role") for item in guests}
    if roles != {"k3s-server", "stateful-and-api-worker", "recognition-worker"}:
        errors.append("k3s plan must have one control, general and recognition guest")
    if sum(item.get("vcpus", 0) for item in guests) > host.get("openstack_vm_vcpus", 0):
        errors.append("guest vCPU budget exceeds the OpenStack VM allocation")
    return errors


if __name__ == "__main__":
    failures = validate()
    if failures:
        raise SystemExit("FAIL: " + "; ".join(failures))
    print("PASS: S01-16 component mapping, placement and single-host budget")
