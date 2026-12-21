"""Validate the S01-16 single-host architecture plan without cloud access."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "infrastructure/architecture/single-host-plan.json"
EXPECTED_COMPONENTS = {
    "Keystone": ("IaaS", "DevStack host"),
    "Nova": ("IaaS", "DevStack host"),
    "Neutron": ("IaaS", "DevStack host"),
    "Glance": ("IaaS", "DevStack host"),
    "Swift": ("IaaS", "DevStack host"),
    "Heat": ("IaaS", "DevStack host"),
    "Terraform": ("IaaS-tooling", "operator boundary"),
    "k3s": ("PaaS-like", "all three Nova guests"),
    "PostgreSQL": ("PaaS-like", "cirrus-general with persistent volume"),
    "Kafka": ("PaaS-like", "cirrus-general with persistent volume"),
    "observability": ("PaaS-like", "cirrus-general"),
    "auth": ("SaaS", "cirrus-general"),
    "students": ("SaaS", "cirrus-general"),
    "attendance": ("SaaS", "cirrus-general"),
    "notifications": ("SaaS", "cirrus-general"),
    "recognition": ("SaaS", "cirrus-recognition"),
    "teacher-web": ("SaaS", "cirrus-general"),
    "model-weights": ("IaaS-data", "private Swift origin; ephemeral cache on cirrus-recognition"),
}
EXPECTED_GUESTS = {
    "cirrus-control": "k3s-server",
    "cirrus-general": "stateful-and-api-worker",
    "cirrus-recognition": "recognition-worker",
}
MINIMUM_GUESTS = {
    "cirrus-control": (4, 2),
    "cirrus-general": (6, 2),
    "cirrus-recognition": (8, 4),
}


def positive_whole(value):
    """Return whether value is a positive integer, excluding booleans."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate(path=PLAN):
    data = json.loads(path.read_text(encoding="utf-8"))
    errors = []
    if data.get("status") != "planned_not_deployed":
        errors.append("plan must not claim deployment evidence")
    components = data.get("components", [])
    if not isinstance(components, list) or not all(isinstance(item, dict) for item in components):
        return ["components must be a list of objects"]
    names = [item.get("name") for item in components]
    if not all(isinstance(name, str) and name.strip() for name in names):
        return ["component names must be nonempty strings"]
    if len(names) != len(set(names)):
        errors.append("component names must be unique")
    missing = set(EXPECTED_COMPONENTS) - set(names)
    if missing:
        errors.append("missing components: " + ", ".join(sorted(missing)))
    extra = set(names) - set(EXPECTED_COMPONENTS)
    if extra:
        errors.append("unexpected components: " + ", ".join(sorted(extra)))
    for item in components:
        name = item.get("name")
        expected = EXPECTED_COMPONENTS.get(name)
        if not expected:
            continue
        reason = item.get("reason")
        if ((item.get("model"), item.get("placement")) != expected
                or not isinstance(reason, str) or not reason.strip()):
            errors.append(f"incomplete component classification: {item.get('name')}")
    host = data.get("host", {})
    guests = data.get("guests", [])
    if not isinstance(host, dict):
        return errors + ["host must be an object"]
    if not isinstance(guests, list) or not all(isinstance(item, dict) for item in guests):
        return errors + ["guests must be a list of objects"]
    if not all(isinstance(item.get("name"), str) and item["name"].strip() for item in guests):
        return errors + ["guest names must be nonempty strings"]

    numeric_host_fields = (
        "physical_ram_gib", "physical_cpu_threads", "openstack_vm_ram_gib",
        "minimum_visible_ram_mib", "openstack_vm_vcpus", "host_and_devstack_vcpus",
        "host_and_devstack_ram_gib", "reserved_headroom_ram_gib",
    )
    invalid_host = [field for field in numeric_host_fields if not positive_whole(host.get(field))]
    invalid_guests = [
        item.get("name", "<unnamed>") for item in guests
        if not positive_whole(item.get("ram_gib")) or not positive_whole(item.get("vcpus"))
    ]
    if invalid_host:
        errors.append("host capacity fields must be positive whole numbers: " + ", ".join(invalid_host))
    if invalid_guests:
        errors.append("guest RAM and vCPU values must be positive whole numbers: " + ", ".join(invalid_guests))

    for field, minimum, label in (
        ("physical_ram_gib", 64, "physical host RAM (GiB)"),
        ("physical_cpu_threads", 16, "physical host CPU threads"),
        ("openstack_vm_ram_gib", 34, "DevStack VM RAM (GiB)"),
    ):
        if positive_whole(host.get(field)) and host[field] < minimum:
            errors.append(f"{label} must be at least {minimum}")

    guest_map = {item.get("name"): item.get("role") for item in guests}
    if len(guest_map) != len(guests) or guest_map != EXPECTED_GUESTS:
        errors.append("k3s plan must contain exactly the named control, general and recognition guests")

    if positive_whole(host.get("host_and_devstack_vcpus")) and host["host_and_devstack_vcpus"] < 4:
        errors.append("Ubuntu and DevStack require at least 4 reserved vCPUs")
    if positive_whole(host.get("host_and_devstack_ram_gib")) and host["host_and_devstack_ram_gib"] < 9:
        errors.append("Ubuntu and DevStack require at least 9 GiB RAM")
    if positive_whole(host.get("reserved_headroom_ram_gib")) and host["reserved_headroom_ram_gib"] < 5:
        errors.append("protected RAM reserve must be at least 5 GiB")
    for item in guests:
        minimum = MINIMUM_GUESTS.get(item["name"])
        if minimum and positive_whole(item.get("ram_gib")) and positive_whole(item.get("vcpus")):
            if item["ram_gib"] < minimum[0] or item["vcpus"] < minimum[1]:
                errors.append(f"{item['name']} requires at least {minimum[0]} GiB RAM and {minimum[1]} vCPUs")

    if not invalid_host and not invalid_guests:
        guest_ram = sum(item["ram_gib"] for item in guests)
        allocated_ram = guest_ram + host["host_and_devstack_ram_gib"]
        protected_ram = allocated_ram + host["reserved_headroom_ram_gib"]
        available_ram = host["openstack_vm_ram_gib"]
        if protected_ram > available_ram:
            errors.append(f"RAM budget exceeds {available_ram} GiB, requires {protected_ram} GiB")
        visible_ram = host["minimum_visible_ram_mib"]
        allocated_mib = allocated_ram * 1024
        if visible_ram < protected_ram * 1024:
            errors.append("minimum visible RAM must cover planned allocation and protected reserve")
        if allocated_mib > visible_ram * 0.85:
            errors.append("minimum visible RAM must retain at least 15% after planned allocation")
        if visible_ram > available_ram * 1024:
            errors.append("minimum visible RAM exceeds the configured OpenStack VM RAM")
        if available_ram > host["physical_ram_gib"]:
            errors.append("OpenStack VM RAM exceeds physical host RAM")
        if host["physical_ram_gib"] - available_ram < 30:
            errors.append("physical host must retain at least 30 GiB nominal RAM outside the VM")

        guest_vcpus = sum(item["vcpus"] for item in guests)
        required_vcpus = guest_vcpus + host["host_and_devstack_vcpus"]
        if required_vcpus > host["openstack_vm_vcpus"]:
            errors.append("guest and DevStack vCPU budget exceeds the OpenStack VM allocation")
        if host["openstack_vm_vcpus"] > host["physical_cpu_threads"]:
            errors.append("OpenStack VM vCPUs exceed physical CPU threads")
        if host["physical_cpu_threads"] - host["openstack_vm_vcpus"] < 4:
            errors.append("physical host must retain at least 4 CPU threads outside the VM")
    return errors


if __name__ == "__main__":
    failures = validate()
    if failures:
        raise SystemExit("FAIL: " + "; ".join(failures))
    print("PASS: S01-16 component mapping, placement and single-host budget")
