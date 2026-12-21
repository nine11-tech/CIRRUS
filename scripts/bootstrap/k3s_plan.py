"""S03-12: render repeatable k3s guest configuration from simulated Nova data."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[2]
ROLES = {"control": (4096, 2), "general_worker": (6144, 2), "recognition_worker": (8192, 4)}


class BootstrapError(ValueError):
    """Invalid bootstrap input; contains no credential values."""


def plan(inventory):
    if not isinstance(inventory, dict) or set(inventory) != {"heat_outputs", "servers"}:
        raise BootstrapError("inventory requires Heat outputs and Nova servers")
    outputs, servers = inventory["heat_outputs"], inventory["servers"]
    keys = {"network_id"} | {role + suffix for role in ROLES for suffix in ("_id", "_address")}
    if not isinstance(outputs, dict) or set(outputs) != keys:
        raise BootstrapError("Heat output schema does not match S02-03")
    if (not isinstance(servers, list) or len(servers) != 3
            or any(not isinstance(s, dict) or set(s) != {"id", "name", "status", "ram_mib", "vcpus"}
                   for s in servers)):
        raise BootstrapError("exactly three closed-schema Nova server records are required")
    if any(not isinstance(outputs[k], str) or not outputs[k] for k in keys):
        raise BootstrapError("Heat output identifiers and addresses must be nonempty strings")
    if len({s["id"] for s in servers if isinstance(s["id"], str)}) != 3:
        raise BootstrapError("Nova identifiers must be unique strings")
    names, addresses = set(), set()
    version = tomllib.loads((ROOT / "infrastructure/versions.toml").read_text())["kubernetes"]["k3s"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+\+k3s\d+", version["target"]):
        raise BootstrapError("an exact k3s version is required")
    nodes = []
    for role, (ram, cpu) in ROLES.items():
        found = [s for s in servers if s["id"] == outputs[role + "_id"]]
        if len(found) != 1:
            raise BootstrapError("Heat output must identify one Nova server per role")
        server = found[0]
        name = server["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name):
            raise BootstrapError("node name must be a safe Kubernetes DNS label")
        if name in names:
            raise BootstrapError("node names must be unique")
        names.add(name)
        if (server["status"] != "ACTIVE" or type(server["ram_mib"]) is not int
                or type(server["vcpus"]) is not int
                or (server["ram_mib"], server["vcpus"]) != (ram, cpu)):
            raise BootstrapError("Nova server must be ACTIVE and match the 4/6/8 GiB, 2/2/4 vCPU budget")
        try:
            address = ipaddress.IPv4Address(outputs[role + "_address"])
        except ipaddress.AddressValueError:
            raise BootstrapError("guest address must be IPv4") from None
        private = any(address in network for network in (
            ipaddress.IPv4Network("10.0.0.0/8"), ipaddress.IPv4Network("172.16.0.0/12"),
            ipaddress.IPv4Network("192.168.0.0/16")))
        if not private or str(address) in addresses:
            raise BootstrapError("guest addresses must be distinct RFC1918 IPv4 addresses")
        addresses.add(str(address))
        config = {"node-name": name, "node-ip": str(address)}
        if role == "control":
            config.update({"write-kubeconfig-mode": "0600",
                           "node-taint": ["CriticalAddonsOnly=true:NoExecute"]})
        else:
            config.update({"server": "https://" + outputs["control_address"] + ":6443",
                           "token-file": "/etc/rancher/k3s/join-token",
                           "node-label": ["cirrus.nine11.tech/pool=" +
                                          ("general" if role == "general_worker" else "recognition")]})
            if role == "general_worker":
                config["node-label"].append("svccontroller.k3s.cattle.io/enablelb=true")
            else:
                config["node-taint"] = ["cirrus.nine11.tech/pool=recognition:NoSchedule"]
        nodes.append({"role": role, "name": name, "ram_mib": ram, "vcpus": cpu,
                      "config": config, "command": "server" if role == "control" else "agent"})
    return {"schema_version": 1, "k3s_version": version["target"], "pin_status": version["status"],
            "deployment_performed": False, "nodes": nodes}


def check_health(planned, observed):
    if not isinstance(observed, dict) or observed.get("kind") != "NodeList" or not isinstance(observed.get("items"), list):
        raise BootstrapError("health evidence must be a Kubernetes NodeList")
    expected = {n["name"]: n for n in planned["nodes"]}
    found = set()
    for node in observed["items"]:
        if not isinstance(node, dict):
            raise BootstrapError("node health record must be an object")
        metadata, status = node.get("metadata"), node.get("status")
        if not isinstance(metadata, dict) or not isinstance(status, dict):
            raise BootstrapError("node metadata and status must be objects")
        name = metadata.get("name")
        if not isinstance(name, str) or name not in expected or name in found:
            raise BootstrapError("node inventory has missing, extra or duplicate names")
        found.add(name)
        conditions = status.get("conditions", [])
        if not isinstance(conditions, list) or not isinstance(status.get("nodeInfo"), dict):
            raise BootstrapError("node conditions and version metadata are invalid")
        ready = [c for c in conditions if isinstance(c, dict) and c.get("type") == "Ready"]
        if len(ready) != 1 or ready[0].get("status") != "True":
            raise BootstrapError("each expected node must report Ready=True exactly once")
        if any(c.get("status") != "False" for c in conditions if isinstance(c, dict)
               and c.get("type") in {"MemoryPressure", "DiskPressure", "PIDPressure"}):
            raise BootstrapError("node reports resource pressure or unknown pressure")
        if status.get("nodeInfo", {}).get("kubeletVersion") != planned["k3s_version"]:
            raise BootstrapError("node kubelet version differs from the selected pin")
    if found != set(expected):
        raise BootstrapError("all three planned nodes must be present")
    return {"ready_nodes": len(found), "scope": "provided node responses; no live deployment implied"}


def bootstrap_node(node, version, binary, checksum, *, root=Path("/"), runner=subprocess.run):
    """Install an already-downloaded verified binary on one node.

    `root` and `runner` support disposable tests. No download, SSH, guest creation,
    token transfer or live execution is performed by the planning CLI.
    """
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise BootstrapError("binary SHA-256 must be supplied explicitly")
    binary = Path(binary)
    if binary.is_symlink() or not binary.is_file():
        raise BootstrapError("staged binary checksum mismatch or unsafe file")
    binary_contents = binary.read_bytes()
    if hashlib.sha256(binary_contents).hexdigest() != checksum:
        raise BootstrapError("staged binary checksum mismatch or unsafe file")
    root = Path(root).absolute()
    if any(c.isspace() for c in str(root)):
        raise BootstrapError("bootstrap root must not contain whitespace")
    if root == Path("/") and os.geteuid() != 0:
        raise BootstrapError("guest installation requires root")
    if root == Path("/"):
        memory = re.search(r"^MemTotal:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M)
        if (not memory or not node["ram_mib"] * 1024 * 0.95 <= int(memory[1]) <= node["ram_mib"] * 1024 * 1.05
                or os.cpu_count() != node["vcpus"]):
            raise BootstrapError("guest visible capacity does not match the planned role")

    def run(args):
        try:
            result = runner(args, capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise BootstrapError("bootstrap command failed or timed out") from None
        if result.returncode:
            raise BootstrapError("bootstrap command returned an error")
        return result.stdout

    if not re.search(r"^k3s version " + re.escape(version) + r"(?:\s|$)", run([str(binary), "--version"])):
        raise BootstrapError("staged k3s version differs from the selected pin")
    role, name = node["command"], node["name"]
    if role not in {"server", "agent"} or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
        raise BootstrapError("invalid node command or name")
    paths = {
        "config": root / "etc/rancher/k3s/config.yaml",
        "unit": root / "etc/systemd/system" / ("k3s.service" if role == "server" else "k3s-agent.service"),
        "binary": root / "usr/local/bin/k3s",
        "marker": root / "var/lib/cirrus/k3s-bootstrap.json",
    }
    for path in paths.values():
        if path.resolve() != path or any(parent.is_symlink() for parent in path.parents):
            raise BootstrapError("bootstrap destinations cannot use symlinks")
    marker = {"name": name, "command": role}
    managed = paths["marker"].exists()
    activation_pending = True
    if managed:
        try:
            previous = json.loads(paths["marker"].read_text())
            same = (isinstance(previous, dict) and set(marker) <= set(previous)
                    and set(previous) <= set(marker) | {"activation_pending"}
                    and all(previous[key] == value for key, value in marker.items())
                    and type(previous.get("activation_pending", True)) is bool)
            if same:
                activation_pending = previous.get("activation_pending", True)
        except (OSError, ValueError):
            same = False
        if not same:
            raise BootstrapError("existing bootstrap identity differs")
    elif any(paths[key].exists() for key in ("config", "unit", "binary")):
        raise BootstrapError("refusing to overwrite an unmanaged k3s installation")
    if role == "agent":
        token = root / "etc/rancher/k3s/join-token"
        try:
            info = token.lstat()
            valid = (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                     and info.st_uid == os.geteuid() and info.st_size > 0 and info.st_nlink == 1)
        except OSError:
            valid = False
        if not valid:
            raise BootstrapError("agent requires an owner-only mode-0600 token file")
    unit = ("# Managed by CIRRUS S03-12\n[Unit]\nDescription=CIRRUS k3s " + role +
            "\nWants=network-online.target\nAfter=network-online.target\n[Service]\nType=simple\n" +
            "ExecStart=" + str(paths["binary"]) + " " + role + " --config " + str(paths["config"]) +
            "\nExecStartPre=/sbin/modprobe br_netfilter\nExecStartPre=/sbin/modprobe overlay" +
            "\nRestart=on-failure\nRestartSec=5s\nKillMode=process\nDelegate=yes\n" +
            "LimitNOFILE=1048576\nTasksMax=infinity\n[Install]\nWantedBy=multi-user.target\n")

    def write(path, data, mode):
        if path.exists() and path.read_bytes() == data:
            os.chmod(path, mode)
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".cirrus-")
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), mode)
                stream.write(data)
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        return True

    # Claim this validated identity before any installation write, so partial
    # managed installs can be retried without accepting pre-existing unmanaged files.
    write(paths["marker"], json.dumps({**marker, "activation_pending": True}, sort_keys=True).encode(), 0o600)
    changed = write(paths["binary"], binary_contents, 0o755)
    changed = write(paths["config"], json.dumps(node["config"], sort_keys=True).encode(), 0o600) or changed
    changed = write(paths["unit"], unit.encode(), 0o644) or changed
    changed = changed or activation_pending
    service = paths["unit"].name
    if changed:
        run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", service])
    if changed:
        run(["systemctl", "restart", service])
    else:
        run(["systemctl", "start", service])
    run(["systemctl", "is-active", "--quiet", service])
    write(paths["marker"], json.dumps({**marker, "activation_pending": False}, sort_keys=True).encode(), 0o600)
    return {"changed": changed, "service": service}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("--health", type=Path)
    parser.add_argument("--apply-node", choices=tuple(ROLES))
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--binary-sha256")
    args = parser.parse_args()
    try:
        result = plan(json.loads(args.inventory.read_text()))
        if args.health:
            result["health"] = check_health(result, json.loads(args.health.read_text()))
        if args.apply_node:
            if args.binary is None or args.binary_sha256 is None:
                parser.exit(2, "node bootstrap requires a staged binary and its independently verified SHA-256\n")
            node = next(n for n in result["nodes"] if n["role"] == args.apply_node)
            result["bootstrap"] = bootstrap_node(node, result["k3s_version"], args.binary, args.binary_sha256)
    except BootstrapError as error:
        parser.exit(2, str(error) + "\n")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        parser.exit(2, "invalid bootstrap inventory or health evidence\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
