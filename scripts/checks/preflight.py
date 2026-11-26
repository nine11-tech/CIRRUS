"""CIRRUS S01-05 read-only target-host readiness probe."""

import argparse
import json
import math
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve()
DEFAULT_BUDGET = SCRIPT.parents[2] / "config/host-readiness-budget.json" if len(
    SCRIPT.parents) > 2 else Path("config/host-readiness-budget.json")
TOOL_NAMES = ("git", "bash", "make", "docker", "terraform", "kubectl", "openstack", "kvm-ok")
MAX_INPUT_NUMBER = 1_000_000_000_000
KVM_API_VERSION = 12
KVM_PROBE_SCRIPT = r"""
import fcntl
import os
import sys

kvm_fd = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC)
try:
    if fcntl.ioctl(kvm_fd, 0xAE00, 0) != 12:  # KVM_GET_API_VERSION
        raise RuntimeError("unsupported KVM API version")
    vm_fd = fcntl.ioctl(kvm_fd, 0xAE01, 0)  # KVM_CREATE_VM
    os.close(vm_fd)
finally:
    os.close(kvm_fd)
"""
SAFE_BUDGET_FIELDS = (
    "budget_status", "minimum_vcpus", "minimum_memory_mib",
    "minimum_available_memory_percent", "minimum_effective_free_disk_gib",
    "control_plane_reserved_memory_mib", "nova_guest_reserved_memory_mib",
    "devstack_data_path",
)
SAFE_PROFILE_FIELDS = (
    "source", "os", "architecture", "kernel", "wsl", "systemd_runtime", "vcpu_count",
    "memory_total_mib", "memory_available_mib", "guest_root_free_gib", "data_path",
    "data_path_exists", "data_path_free_gib", "storage_backing_type",
    "physical_backing_free_gib", "virtualization_flags", "kvm_present",
    "kvm_accessible_to_probe_user", "kvm_usable", "kvm_probe",
)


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


def _kvm_probe(flags):
    present = Path("/dev/kvm").exists()
    accessible = os.access("/dev/kvm", os.R_OK | os.W_OK)
    if not present or not flags:
        return present, accessible, False, "missing device or virtualization flag"
    try:
        result = subprocess.run(
            [sys.executable, "-c", KVM_PROBE_SCRIPT], check=False,
            capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return present, False, False, "KVM API probe failed or timed out"
    usable = result.returncode == 0
    detail = ("KVM_GET_API_VERSION + KVM_CREATE_VM" if usable
              else "KVM API open/version/create operation failed")
    return present, usable, usable, detail


def collect(data_path, physical_backing_free_gib=None, storage_backing_type="thin-provisioned"):
    """Collect non-secret capacity facts from the current Linux machine."""
    release = Path("/proc/sys/kernel/osrelease")
    kernel = release.read_text().lower() if release.exists() else platform.release().lower()
    memory = _meminfo()
    root_disk = shutil.disk_usage("/")
    selected_path = Path(data_path)
    data_path_exists = selected_path.is_dir()
    data_free = shutil.disk_usage(selected_path).free / (1024 ** 3) if data_path_exists else None
    flags = _virtualization_flags()
    kvm_present, kvm_accessible, kvm_usable, kvm_probe = _kvm_probe(flags)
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
        "guest_root_free_gib": round(root_disk.free / (1024 ** 3), 2),
        "data_path": str(selected_path),
        "data_path_exists": data_path_exists,
        # Preserve full precision for policy comparisons; reports round for display.
        "data_path_free_gib": data_free,
        "storage_backing_type": storage_backing_type,
        "physical_backing_free_gib": physical_backing_free_gib,
        "virtualization_flags": flags,
        "kvm_present": kvm_present,
        "kvm_accessible_to_probe_user": kvm_accessible,
        "kvm_usable": kvm_usable,
        "kvm_probe": kvm_probe,
        "tools": {tool: bool(shutil.which(tool)) for tool in TOOL_NAMES},
    }


def load_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read valid JSON from {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def _number(mapping, key, *, allow_none=False):
    value = mapping.get(key)
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a finite nonnegative number")
    if ((isinstance(value, float) and not math.isfinite(value))
            or value < 0 or value > MAX_INPUT_NUMBER):
        raise ValueError(
            f"{key} must be a finite nonnegative number no greater than {MAX_INPUT_NUMBER}")
    return value


def validate_budget(budget):
    for key in ("minimum_vcpus", "minimum_memory_mib", "minimum_available_memory_percent",
                "minimum_effective_free_disk_gib", "control_plane_reserved_memory_mib",
                "nova_guest_reserved_memory_mib"):
        _number(budget, key)
    if budget["minimum_vcpus"] < 1:
        raise ValueError("minimum_vcpus must be at least 1")
    if not 0 <= budget["minimum_available_memory_percent"] <= 100:
        raise ValueError("minimum_available_memory_percent must be between 0 and 100")
    if not isinstance(budget.get("devstack_data_path"), str) or not budget["devstack_data_path"].startswith("/"):
        raise ValueError("devstack_data_path must be an absolute path")
    if "budget_status" in budget and not isinstance(budget["budget_status"], str):
        raise ValueError("budget_status must be a string")


def validate_profile(profile):
    for key in ("os", "architecture", "data_path", "storage_backing_type"):
        if not isinstance(profile.get(key), str) or not profile[key]:
            raise ValueError(f"{key} must be a nonempty string")
    if not profile["data_path"].startswith("/"):
        raise ValueError("data_path must be an absolute path")
    for key in ("source", "kernel", "kvm_probe"):
        if key in profile and not isinstance(profile[key], str):
            raise ValueError(f"{key} must be a string")
    for key in ("wsl", "kvm_accessible_to_probe_user"):
        if key in profile and not isinstance(profile[key], bool):
            raise ValueError(f"{key} must be a boolean")
    for key in ("systemd_runtime", "data_path_exists", "kvm_present", "kvm_usable"):
        if not isinstance(profile.get(key), bool):
            raise ValueError(f"{key} must be a boolean")
    for key in ("vcpu_count", "memory_total_mib", "memory_available_mib", "guest_root_free_gib"):
        _number(profile, key)
    if profile["memory_available_mib"] > profile["memory_total_mib"]:
        raise ValueError("memory_available_mib cannot exceed memory_total_mib")
    _number(profile, "data_path_free_gib", allow_none=not profile["data_path_exists"])
    if profile["data_path_exists"] and profile.get("data_path_free_gib") is None:
        raise ValueError("data_path_free_gib is required when data_path_exists is true")
    if profile["storage_backing_type"] not in {"physical", "thin-provisioned"}:
        raise ValueError("storage_backing_type must be physical or thin-provisioned")
    _number(profile, "physical_backing_free_gib", allow_none=True)
    flags = profile.get("virtualization_flags")
    if (not isinstance(flags, list)
            or any(not isinstance(flag, str) or flag not in {"svm", "vmx"} for flag in flags)):
        raise ValueError("virtualization_flags must be a list containing only svm or vmx")
    tools = profile.get("tools", {})
    if not isinstance(tools, dict) or any(name not in TOOL_NAMES or not isinstance(value, bool)
                                         for name, value in tools.items()):
        raise ValueError("tools must contain only known tool names with boolean values")


def _safe_profile(profile):
    safe = {key: profile.get(key) for key in SAFE_PROFILE_FIELDS}
    for key in ("guest_root_free_gib", "data_path_free_gib", "physical_backing_free_gib"):
        if isinstance(safe.get(key), (int, float)) and not isinstance(safe[key], bool):
            safe[key] = round(safe[key], 2)
    safe["tools"] = {name: profile.get("tools", {}).get(name, False) for name in TOOL_NAMES}
    return safe


def _safe_budget(budget):
    return {key: budget[key] for key in SAFE_BUDGET_FIELDS if key in budget}


def evaluate(profile, budget):
    """Validate inputs and return a sanitized machine-readable readiness report."""
    validate_budget(budget)
    validate_profile(profile)
    path_matches = Path(profile["data_path"]) == Path(budget["devstack_data_path"])
    thin = profile["storage_backing_type"] == "thin-provisioned"
    physical_known = not thin or profile.get("physical_backing_free_gib") is not None
    data_known = (path_matches and profile["data_path_exists"]
                  and profile.get("data_path_free_gib") is not None)
    storage_values = [profile["data_path_free_gib"]] if data_known else []
    if thin and physical_known:
        storage_values.append(profile["physical_backing_free_gib"])
    effective_free = min(storage_values) if data_known and physical_known else None

    total_memory = profile["memory_total_mib"]
    available_percent = profile["memory_available_mib"] / total_memory * 100 if total_memory else 0
    planned_remaining = total_memory - budget["control_plane_reserved_memory_mib"] - budget[
        "nova_guest_reserved_memory_mib"]
    planned_percent = planned_remaining / total_memory * 100 if total_memory else 0
    minimum_percent = budget["minimum_available_memory_percent"]
    checks = [
        ("linux", profile["os"] == "Linux", "DevStack requires the selected Linux baseline"),
        ("wsl", not profile.get("wsl", False),
         "the designated DevStack host must be a Linux VM or bare-metal host, not WSL"),
        ("systemd", profile["systemd_runtime"], "systemd runtime is required"),
        ("vcpu_budget", profile["vcpu_count"] >= budget["minimum_vcpus"],
         f"requires at least {budget['minimum_vcpus']} vCPUs"),
        ("ram_budget", total_memory >= budget["minimum_memory_mib"],
         f"requires at least {budget['minimum_memory_mib']} MiB RAM"),
        ("current_ram_headroom", available_percent >= minimum_percent,
         f"requires at least {minimum_percent}% currently available RAM"),
        ("planned_ram_headroom", planned_remaining >= 0 and planned_percent >= minimum_percent,
         "control-plane and Nova guest reservations must leave the required RAM headroom"),
        ("devstack_data_path_binding", path_matches,
         "capacity evidence must match the effective configured DevStack data path"),
        ("devstack_data_path", data_known, "configured DevStack data path must exist with measurable capacity"),
        ("physical_storage_known", physical_known,
         "thin-provisioned hosts require physical backing free-space evidence"),
        ("disk_budget", effective_free is not None and effective_free >= budget[
            "minimum_effective_free_disk_gib"],
         f"requires at least {budget['minimum_effective_free_disk_gib']} GiB effective free storage"),
        ("nested_virtualization", bool(profile["virtualization_flags"]) and profile["kvm_present"]
         and profile["kvm_usable"], "requires vmx/svm, /dev/kvm and a successful bounded KVM probe"),
    ]
    warnings = []
    if thin and not physical_known:
        warnings.append("Physical backing capacity is unknown; thin-provisioned storage is unverified")
    if not data_known:
        warnings.append("Configured DevStack data-path capacity is unknown")
    if not path_matches:
        warnings.append("Saved capacity evidence does not match the effective DevStack data path")
    if effective_free is not None and effective_free < budget["minimum_effective_free_disk_gib"] * 1.25:
        warnings.append("Effective storage has less than 25% margin above the provisional minimum")
    if profile["kvm_present"] and not profile.get("kvm_accessible_to_probe_user", False):
        warnings.append("/dev/kvm is not directly accessible to the probe user; KVM usability uses the recorded probe")
    missing_tools = [name for name, present in profile.get("tools", {}).items() if not present]
    if missing_tools:
        warnings.append("Non-blocking tools not found: " + ", ".join(sorted(missing_tools)))
    results = [
        {"name": name, "status": "PASS" if passed else "BLOCK", "requirement": requirement}
        for name, passed, requirement in checks
    ]
    return {
        "schema_version": 2,
        "issue": "S01-05",
        "status": "READY" if all(passed for _, passed, _ in checks) else "BLOCKED",
        "budget": _safe_budget(budget),
        "storage": {
            "backing_type": profile["storage_backing_type"],
            "data_path": profile["data_path"],
            "data_path_free_gib": round(profile["data_path_free_gib"], 2)
            if profile.get("data_path_free_gib") is not None else None,
            "physical_backing_free_gib": round(profile["physical_backing_free_gib"], 2)
            if profile.get("physical_backing_free_gib") is not None else None,
            "effective_free_gib": round(effective_free, 2) if effective_free is not None else None,
        },
        "memory_plan": {
            "control_plane_reserved_mib": budget["control_plane_reserved_memory_mib"],
            "nova_guest_reserved_mib": budget["nova_guest_reserved_memory_mib"],
            "planned_remaining_mib": round(planned_remaining, 2),
            "planned_remaining_percent": round(planned_percent, 2),
        },
        "observed": _safe_profile(profile),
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
    parser.add_argument("--storage-backing-type", choices=("physical", "thin-provisioned"),
                        default="thin-provisioned")
    parser.add_argument("--data-path", type=Path,
                        help="DevStack data path; defaults to the path in the budget")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--enforce", action="store_true",
                        help="Return exit code 2 when the selected host profile is blocked")
    args = parser.parse_args(argv)
    if args.physical_free_gib is not None and (not math.isfinite(args.physical_free_gib)
                                                or args.physical_free_gib < 0):
        parser.error("--physical-free-gib must be finite and nonnegative")
    try:
        budget = load_json(args.budget)
        validate_budget(budget)
        effective_budget = dict(budget)
        if args.data_path is not None:
            effective_budget["devstack_data_path"] = str(args.data_path)
        validate_budget(effective_budget)
        profile = load_json(args.profile) if args.profile else collect(
            effective_budget["devstack_data_path"], args.physical_free_gib,
            args.storage_backing_type)
        result = evaluate(profile, effective_budget)
    except ValueError as error:
        parser.error(str(error))
    payload = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 2 if args.enforce and result["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    sys.exit(main())
