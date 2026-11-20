"""CIRRUS S01-05 host-readiness probe.

The probe is read-only. It can inspect the current Linux host or evaluate a JSON
profile, which keeps capable and undersized failure cases deterministic in CI.
"""

import argparse
import json
import os
import platform
import shutil
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve()
DEFAULT_BUDGET = SCRIPT.parents[2] / "config/host-readiness-budget.json" if len(
    SCRIPT.parents) > 2 else Path("config/host-readiness-budget.json")


def _meminfo():
    values = {}
    path = Path("/proc/meminfo")
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, raw = line.split(":", 1)
            values[key] = int(raw.strip().split()[0]) * 1024
    return values


def _virtualization_flags():
    path = Path("/proc/cpuinfo")
    if not path.exists():
        return []
    flags = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(("flags", "Features")) and ":" in line:
            flags.update(line.split(":", 1)[1].split())
    return sorted(flags.intersection({"svm", "vmx"}))


def collect(physical_backing_free_gib=None):
    """Collect non-secret capacity facts from the current machine."""
    release = Path("/proc/sys/kernel/osrelease")
    kernel = release.read_text().lower() if release.exists() else platform.release().lower()
    memory = _meminfo()
    disk = shutil.disk_usage("/")
    guest_free_gib = disk.free / (1024 ** 3)
    return {
        "source": "live",
        "os": platform.system(),
        "architecture": platform.machine(),
        "kernel": platform.release(),
        "wsl": "microsoft" in kernel,
        "systemd_runtime": Path("/run/systemd/system").is_dir(),
        "vcpu_count": os.cpu_count() or 0,
        "memory_total_mib": round(memory.get("MemTotal", 0) / (1024 ** 2), 2),
        "memory_available_mib": round(memory.get("MemAvailable", 0) / (1024 ** 2), 2),
        "guest_disk_free_gib": round(guest_free_gib, 2),
        "physical_backing_free_gib": physical_backing_free_gib,
        "virtualization_flags": _virtualization_flags(),
        "kvm_present": Path("/dev/kvm").exists(),
        "kvm_accessible_to_probe_user": os.access("/dev/kvm", os.R_OK | os.W_OK),
        "tools": {
            tool: bool(shutil.which(tool))
            for tool in ("git", "bash", "make", "docker", "terraform", "kubectl", "openstack")
        },
    }


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def evaluate(profile, budget):
    """Return a machine-readable readiness report without changing the host."""
    physical_free = profile.get("physical_backing_free_gib")
    if physical_free is None:
        effective_free = profile.get("guest_disk_free_gib", 0)
        storage_basis = "guest-visible disk; physical backing capacity not supplied"
    else:
        effective_free = min(physical_free, profile.get("guest_disk_free_gib", physical_free))
        storage_basis = "minimum of guest-visible and physical-backing free space"

    total_memory = profile.get("memory_total_mib", 0)
    available_memory = profile.get("memory_available_mib", 0)
    headroom_percent = (available_memory / total_memory * 100) if total_memory else 0
    checks = [
        ("linux", profile.get("os") == "Linux", "DevStack requires the selected Linux baseline"),
        ("systemd", bool(profile.get("systemd_runtime")), "systemd runtime is required"),
        ("vcpu_budget", profile.get("vcpu_count", 0) >= budget["minimum_vcpus"],
         f"requires at least {budget['minimum_vcpus']} vCPUs"),
        ("ram_budget", total_memory >= budget["minimum_memory_mib"],
         f"requires at least {budget['minimum_memory_mib']} MiB RAM"),
        ("ram_headroom", headroom_percent >= budget["minimum_available_memory_percent"],
         f"requires at least {budget['minimum_available_memory_percent']}% currently available RAM"),
        ("disk_budget", effective_free >= budget["minimum_effective_free_disk_gib"],
         f"requires at least {budget['minimum_effective_free_disk_gib']} GiB effective free storage"),
        ("nested_virtualization", bool(profile.get("virtualization_flags")) and bool(profile.get("kvm_present")),
         "requires exposed vmx/svm flags and /dev/kvm"),
    ]
    results = [
        {"name": name, "status": "PASS" if passed else "BLOCK", "requirement": requirement}
        for name, passed, requirement in checks
    ]
    warnings = []
    if physical_free is None:
        warnings.append("Physical backing free space was not supplied; thin-provisioned storage may be overstated")
    elif effective_free < budget["minimum_effective_free_disk_gib"] * 1.25:
        warnings.append("Effective storage has less than 25% margin above the provisional minimum")
    if profile.get("kvm_present") and not profile.get("kvm_accessible_to_probe_user", False):
        warnings.append("/dev/kvm exists but is not directly accessible to the probe user; verify libvirt/Nova access")
    missing_tools = [name for name, present in profile.get("tools", {}).items() if not present]
    if missing_tools:
        warnings.append("Non-blocking tools not found: " + ", ".join(sorted(missing_tools)))
    return {
        "schema_version": 1,
        "issue": "S01-05",
        "status": "READY" if all(item[1] for item in checks) else "BLOCKED",
        "budget": budget,
        "storage": {
            "guest_disk_free_gib": profile.get("guest_disk_free_gib"),
            "physical_backing_free_gib": physical_free,
            "effective_free_gib": round(effective_free, 2),
            "basis": storage_basis,
        },
        "observed": profile,
        "checks": results,
        "warnings": warnings,
        "devstack_compatibility": "HOST READY ONLY; DEVSTACK INSTALLATION NOT VERIFIED",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, help="Evaluate a saved/simulated JSON host profile")
    parser.add_argument("--budget", type=Path, default=DEFAULT_BUDGET)
    parser.add_argument("--physical-free-gib", type=float,
                        help="Free space on the physical disk backing a thin-provisioned VM")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--enforce", action="store_true",
                        help="Return exit code 2 when the selected host profile is blocked")
    args = parser.parse_args(argv)
    if args.physical_free_gib is not None and args.physical_free_gib < 0:
        parser.error("--physical-free-gib must be nonnegative")
    profile = load_json(args.profile) if args.profile else collect(args.physical_free_gib)
    budget = load_json(args.budget)
    result = evaluate(profile, budget)
    payload = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 2 if args.enforce and result["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    sys.exit(main())
