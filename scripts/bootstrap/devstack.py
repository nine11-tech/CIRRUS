"""Prepare and run a pinned, single-host DevStack installation."""

import argparse
from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "infrastructure/devstack/local.conf.example"
DEVSTACK_REPOSITORY = "https://opendev.org/openstack/devstack"
HEAT_REPOSITORY = "https://opendev.org/openstack/heat"
REVISION = re.compile(r"[0-9a-f]{40}\Z")
REQUIRED = ("DEVSTACK_DIR", "DEVSTACK_REVISION", "HEAT_REVISION", "HOST_IP", "ADMIN_PASSWORD")


class BootstrapError(Exception):
    """Safe-to-display setup or command error."""


@dataclass(frozen=True)
class Settings:
    devstack_dir: Path
    devstack_revision: str
    heat_revision: str
    host_ip: str
    admin_value: str


def load_settings(environment):
    missing = [name for name in REQUIRED if not environment.get(name)]
    if missing:
        raise BootstrapError("missing required settings: " + ", ".join(missing))
    settings = Settings(
        devstack_dir=Path(environment["DEVSTACK_DIR"]).expanduser(),
        devstack_revision=environment["DEVSTACK_REVISION"],
        heat_revision=environment["HEAT_REVISION"],
        host_ip=environment["HOST_IP"],
        admin_value=environment["ADMIN_PASSWORD"],
    )
    if not REVISION.fullmatch(settings.devstack_revision):
        raise BootstrapError("DEVSTACK_REVISION must be a full 40-character lowercase commit SHA")
    if not REVISION.fullmatch(settings.heat_revision):
        raise BootstrapError("HEAT_REVISION must be a full 40-character lowercase commit SHA")
    try:
        address = ipaddress.ip_address(settings.host_ip)
    except ValueError as error:
        raise BootstrapError("HOST_IP must be a valid IPv4 address") from error
    if address.version != 4:
        raise BootstrapError("HOST_IP must be a valid IPv4 address")
    if not re.fullmatch(r"[A-Za-z0-9]{16,128}", settings.admin_value):
        raise BootstrapError("ADMIN_PASSWORD must be 16-128 alphanumeric characters")
    if not settings.devstack_dir.is_absolute() or settings.devstack_dir == Path("/"):
        raise BootstrapError("DEVSTACK_DIR must be an absolute, non-root path")
    return settings


def render_local_conf(template, settings):
    lines = template.splitlines()
    meaningful = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
    if not meaningful or meaningful[0] != "[[local|localrc]]":
        raise BootstrapError("local.conf template must begin with [[local|localrc]]")
    rendered = []
    host_count = credential_count = heat_count = 0
    data_dir_present = False
    for line in lines:
        if line == "HOST_IP=REPLACE_WITH_LOCAL_LINUX_GUEST_IP":
            rendered.append("HOST_IP=" + settings.host_ip)
            host_count += 1
        elif line == "ADMIN_PASSWORD=REPLACE_WITH_GENERATED_LOCAL_SECRET":
            rendered.append("ADMIN_PASSWORD=" + settings.admin_value)
            credential_count += 1
        elif line.startswith("# enable_plugin heat "):
            rendered.append(f"enable_plugin heat {HEAT_REPOSITORY} {settings.heat_revision}")
            heat_count += 1
        else:
            rendered.append(line)
            if line.startswith("DATA_DIR="):
                data_dir_present = True
    if (host_count, credential_count, heat_count) != (1, 1, 1):
        raise BootstrapError("local.conf template must contain exactly one host, password and Heat placeholder")
    if not data_dir_present:
        insert_at = next((i + 1 for i, line in enumerate(rendered)
                          if line.startswith("SERVICE_PASSWORD=")), len(rendered))
        rendered.insert(insert_at, "DATA_DIR=/opt/stack/data")
    return "\n".join(rendered) + "\n"


def command(runner, args, *, cwd=None, environment=None, sensitive_value=None):
    if environment is None:
        environment = os.environ.copy()
    environment.pop("ADMIN_PASSWORD", None)
    try:
        result = runner(args, cwd=cwd, env=environment, text=True,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    except OSError as error:
        raise BootstrapError(f"cannot run {Path(args[0]).name}: {error.strerror or 'execution failed'}") from None
    output = result.stdout or ""
    if sensitive_value:
        output = output.replace(sensitive_value, "[REDACTED]")
    if result.returncode:
        detail = output.strip().splitlines()
        suffix = f": {detail[-1]}" if detail else ""
        raise BootstrapError(f"{Path(args[0]).name} failed with exit code {result.returncode}{suffix}")
    return output


def ensure_checkout(settings, expected_config, runner):
    path = settings.devstack_dir
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        command(runner, ["git", "clone", "--no-checkout", DEVSTACK_REPOSITORY, str(path)])
    if not path.is_dir() or not (path / ".git").exists():
        raise BootstrapError("DEVSTACK_DIR must be a DevStack Git checkout; refusing to overwrite it")
    origin = command(runner, ["git", "-C", str(path), "remote", "get-url", "origin"]).strip()
    if origin.rstrip("/") != DEVSTACK_REPOSITORY:
        raise BootstrapError("DEVSTACK_DIR origin must be the official DevStack repository")
    status = command(runner, ["git", "-C", str(path), "status", "--porcelain", "--untracked-files=all"])
    allowed_untracked = {"local.conf", ".cirrus-bootstrap-state.json"}
    dirty = []
    for row in status.splitlines():
        name = row[3:].strip()
        if name not in allowed_untracked:
            dirty.append(name)
        elif name == "local.conf" and (not (path / name).is_file()
                                       or (path / name).read_text(encoding="utf-8") != expected_config):
            dirty.append(name)
    if dirty:
        raise BootstrapError("DevStack checkout has local changes; inspect before bootstrap: "
                             + ", ".join(dirty))
    try:
        head = command(runner, ["git", "-C", str(path), "rev-parse", "HEAD"]).strip()
    except BootstrapError:
        head = ""
    if head != settings.devstack_revision:
        command(runner, ["git", "-C", str(path), "fetch", "--depth=1", "origin",
                         settings.devstack_revision])
        command(runner, ["git", "-C", str(path), "checkout", "--detach",
                         settings.devstack_revision])
        head = command(runner, ["git", "-C", str(path), "rev-parse", "HEAD"]).strip()
    if head != settings.devstack_revision:
        raise BootstrapError("DevStack checkout does not match DEVSTACK_REVISION after checkout")


def ensure_local_conf(path, expected):
    config = path / "local.conf"
    if config.is_symlink():
        raise BootstrapError("local.conf is a symbolic link; refusing to write through it")
    if config.exists():
        if not config.is_file() or config.read_text(encoding="utf-8") != expected:
            raise BootstrapError("existing local.conf differs from generated configuration; inspect it manually")
        os.chmod(config, 0o600)
        return
    descriptor = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(expected)


def state_path(devstack_dir):
    return devstack_dir / ".cirrus-bootstrap-state.json"


def already_completed(settings, expected_config):
    state = state_path(settings.devstack_dir)
    if not state.is_file():
        return False
    try:
        record = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise BootstrapError("bootstrap state is unreadable; inspect before rerunning") from None
    matches = (record == {"status": "complete", "devstack_revision": settings.devstack_revision,
                          "heat_revision": settings.heat_revision})
    if not matches:
        raise BootstrapError("bootstrap state pins differ; a clean rebuild needs explicit review")
    return (settings.devstack_dir / "local.conf").read_text(encoding="utf-8") == expected_config


def write_state(settings):
    state = state_path(settings.devstack_dir)
    record = {"status": "complete", "devstack_revision": settings.devstack_revision,
              "heat_revision": settings.heat_revision}
    descriptor, temporary = tempfile.mkstemp(prefix=".cirrus-state-", dir=settings.devstack_dir)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(record, stream, sort_keys=True)
            stream.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, state)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def bootstrap(settings, template_text, *, runner=subprocess.run, user_id=None, which=shutil.which):
    user_id = os.geteuid() if user_id is None else user_id
    if user_id == 0:
        raise BootstrapError("run as the non-root DevStack user; stack.sh refuses root")
    if not which("git") or not which("sudo"):
        raise BootstrapError("git and sudo must be installed and available on PATH")
    expected = render_local_conf(template_text, settings)
    ensure_checkout(settings, expected, runner)
    ensure_local_conf(settings.devstack_dir, expected)
    state = state_path(settings.devstack_dir)
    if state.is_file() and already_completed(settings, expected):
        return "DevStack bootstrap already completed for these pins; no changes made"
    command(runner, ["sudo", "-n", "true"], sensitive_value=settings.admin_value)
    stack = settings.devstack_dir / "stack.sh"
    if not stack.is_file() or not os.access(stack, os.X_OK):
        raise BootstrapError("pinned DevStack checkout is missing executable stack.sh")
    child_environment = os.environ.copy()
    child_environment.pop("ADMIN_PASSWORD", None)
    output = command(runner, ["./stack.sh"], cwd=settings.devstack_dir,
                     environment=child_environment, sensitive_value=settings.admin_value)
    if output:
        print(output, end="" if output.endswith("\n") else "\n")
    write_state(settings)
    return "DevStack bootstrap completed; secret-free pin state recorded"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="validate settings and template without changes")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(os.environ)
        template = TEMPLATE.read_text(encoding="utf-8")
        if args.check:
            render_local_conf(template, settings)
            if os.geteuid() == 0:
                raise BootstrapError("run as the non-root DevStack user; stack.sh refuses root")
            print("DevStack bootstrap settings and template are valid; no changes made")
        else:
            print(bootstrap(settings, template))
    except (BootstrapError, OSError) as error:
        print(f"DevStack bootstrap error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
