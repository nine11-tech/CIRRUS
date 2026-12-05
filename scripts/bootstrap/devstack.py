"""Prepare and run a pinned, single-host DevStack installation."""

import argparse
from dataclasses import dataclass
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "infrastructure/devstack/local.conf.example"
REVISIONS = ROOT / "infrastructure/devstack/revisions.env"
CONFIG_CHECKER = ROOT / "scripts/checks/devstack_config.py"
DEVSTACK_REPOSITORY = "https://opendev.org/openstack/devstack"
HEAT_REPOSITORY = "https://opendev.org/openstack/heat"
REVISION = re.compile(r"[0-9a-f]{40}\Z")
REQUIRED = ("DEVSTACK_DIR", "HOST_IP", "ADMIN_PASSWORD")
POST_EXIT_DRAIN_SECONDS = 1.0

_spec = importlib.util.spec_from_file_location("devstack_config", CONFIG_CHECKER)
devstack_config = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(devstack_config)


class BootstrapError(Exception):
    """Safe-to-display setup or command error."""


@dataclass(frozen=True)
class Settings:
    devstack_dir: Path
    devstack_revision: str
    heat_revision: str
    host_ip: str
    admin_value: str


def load_settings(environment, revision_file=REVISIONS):
    missing = [name for name in REQUIRED if not environment.get(name)]
    if missing:
        raise BootstrapError("missing required settings: " + ", ".join(missing))
    try:
        revision_text = revision_file.read_text(encoding="ascii")
        pins = devstack_config.assignments(revision_text)
    except (OSError, ValueError) as error:
        raise BootstrapError(f"cannot load reviewed DevStack pins: {error}") from None
    invalid = devstack_config.check_text(TEMPLATE.read_bytes(), revision_text)
    if invalid:
        raise BootstrapError("committed DevStack configuration is invalid: " + "; ".join(invalid))
    for variable, key in (("DEVSTACK_REVISION", "DEVSTACK_REVISION"),
                          ("HEAT_REVISION", "HEAT_REVISION")):
        if environment.get(variable) and environment[variable] != pins.get(key):
            raise BootstrapError(f"{variable} must match the reviewed pin in revisions.env")
    settings = Settings(
        devstack_dir=Path(environment["DEVSTACK_DIR"]).expanduser(),
        devstack_revision=pins.get("DEVSTACK_REVISION", ""),
        heat_revision=pins.get("HEAT_REVISION", ""),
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
    rendered = []
    host_count = credential_count = 0
    for line in lines:
        if line == "HOST_IP=REPLACE_WITH_LOCAL_LINUX_GUEST_IP":
            rendered.append("HOST_IP=" + settings.host_ip)
            host_count += 1
        elif line == "ADMIN_PASSWORD=REPLACE_WITH_GENERATED_LOCAL_SECRET":
            rendered.append("ADMIN_PASSWORD=" + settings.admin_value)
            credential_count += 1
        else:
            rendered.append(line)
    if (host_count, credential_count) != (1, 1):
        raise BootstrapError("local.conf template must contain exactly one host and password placeholder")
    result = "\n".join(rendered) + "\n"
    normalized = result.replace("HOST_IP=" + settings.host_ip,
                               "HOST_IP=REPLACE_WITH_LOCAL_LINUX_GUEST_IP", 1)
    normalized = normalized.replace("ADMIN_PASSWORD=" + settings.admin_value,
                                    "ADMIN_PASSWORD=REPLACE_WITH_GENERATED_LOCAL_SECRET", 1)
    failures = devstack_config.check_text(normalized, REVISIONS.read_text(encoding="ascii"))
    if failures:
        detail = "; ".join(failures).replace(settings.admin_value, "[REDACTED]")
        raise BootstrapError("rendered DevStack configuration is invalid: " + detail)
    return result


def child_environment(environment=None):
    result = dict(os.environ if environment is None else environment)
    result.pop("ADMIN_PASSWORD", None)
    return result


def logged_command(runner, args, cwd, environment, sensitive_value, log_path):
    """Pipe output through bounded redaction before any bytes reach disk."""
    sensitive_bytes = (sensitive_value or "").encode("utf-8")
    read_fd, write_fd = os.pipe()
    failures = []
    producer_done = threading.Event()
    producer_done_at = []
    drain_expired = threading.Event()
    process_group = []

    def consume():
        try:
            with os.fdopen(read_fd, "rb", buffering=0) as source, open(log_path, "ab") as log:
                pending = b""
                while True:
                    if producer_done.is_set():
                        remaining = (POST_EXIT_DRAIN_SECONDS
                                     - (time.monotonic() - producer_done_at[0]))
                        if remaining <= 0:
                            drain_expired.set()
                            break
                        timeout = min(0.1, remaining)
                    else:
                        timeout = 0.1
                    ready, _, _ = select.select([source], [], [], timeout)
                    if not ready:
                        continue
                    chunk = source.read(8192)
                    if not chunk:
                        break
                    pending += chunk
                    while pending:
                        position = pending.find(sensitive_bytes) if sensitive_bytes else -1
                        if position >= 0:
                            log.write(pending[:position] + b"[REDACTED]")
                            pending = pending[position + len(sensitive_bytes):]
                        else:
                            count = (max(0, len(pending) - len(sensitive_bytes) + 1)
                                     if sensitive_bytes else len(pending))
                            log.write(pending[:count])
                            pending = pending[count:]
                            break
                    log.flush()
                # A stopped writer may leave a secret prefix after ordinary trailing bytes.
                if sensitive_bytes:
                    upper = min(len(sensitive_bytes) - 1, len(pending))
                    for length in range(upper, 0, -1):
                        if pending.endswith(sensitive_bytes[:length]):
                            pending = pending[:-length] + b"[REDACTED]"
                            break
                log.write(pending)
                log.flush()
        except OSError as error:
            failures.append(error)

    os.chmod(log_path, 0o600)
    consumer = threading.Thread(target=consume)
    consumer.start()
    try:
        if runner is subprocess.run:
            try:
                process = subprocess.Popen(
                    args, cwd=cwd, env=environment, stdin=subprocess.DEVNULL,
                    stdout=write_fd, stderr=subprocess.STDOUT, start_new_session=True,
                )
                process_group.append(process.pid)
            finally:
                os.close(write_fd)
            try:
                returncode = process.wait()
            except KeyboardInterrupt:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                raise
            result = subprocess.CompletedProcess(args, returncode)
        else:
            with os.fdopen(write_fd, "wb", buffering=0) as output:
                result = runner(args, cwd=cwd, env=environment, text=True,
                                stdout=output, stderr=subprocess.STDOUT, check=False)
                if getattr(result, "stdout", None):
                    output.write(result.stdout.encode("utf-8"))
    finally:
        producer_done_at.append(time.monotonic())
        producer_done.set()
        consumer.join()
        if drain_expired.is_set():
            if process_group:
                try:
                    os.killpg(process_group[0], signal.SIGTERM)
                except ProcessLookupError:
                    pass
                time.sleep(0.1)
                try:
                    os.killpg(process_group[0], signal.SIGKILL)
                except ProcessLookupError:
                    pass
            raise BootstrapError(
                f"{Path(args[0]).name} left background output open beyond "
                f"{POST_EXIT_DRAIN_SECONDS:g}s; see private log: {log_path}"
            )
    if failures:
        raise failures[0]
    return result


def command(runner, args, *, cwd=None, environment=None, sensitive_value=None, log_path=None):
    environment = child_environment(environment)
    try:
        if log_path:
            result = logged_command(runner, args, cwd, environment, sensitive_value, log_path)
        else:
            result = runner(args, cwd=cwd, env=environment, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    except OSError as error:
        raise BootstrapError(f"cannot run {Path(args[0]).name}: {error.strerror or 'execution failed'}") from None
    output = result.stdout or ""
    if result.returncode:
        if log_path:
            raise BootstrapError(f"{Path(args[0]).name} failed with exit code {result.returncode}; see private log: {log_path}")
        if sensitive_value:
            output = output.replace(sensitive_value, "[REDACTED]")
        detail = output.strip().splitlines()
        suffix = f": {detail[-1]}" if detail else ""
        raise BootstrapError(f"{Path(args[0]).name} failed with exit code {result.returncode}{suffix}")
    return output


def ensure_checkout(settings, expected_config, runner):
    path = settings.devstack_dir
    created = not path.exists()
    if created:
        path.parent.mkdir(parents=True, exist_ok=True)
        command(runner, ["git", "clone", "--no-checkout", DEVSTACK_REPOSITORY, str(path)])
    if not path.is_dir() or not (path / ".git").exists():
        raise BootstrapError("DEVSTACK_DIR must be a DevStack Git checkout; refusing to overwrite it")
    origin = command(runner, ["git", "-C", str(path), "remote", "get-url", "origin"]).strip()
    if origin.rstrip("/") != DEVSTACK_REPOSITORY:
        raise BootstrapError("DEVSTACK_DIR origin must be the official DevStack repository")
    if created:
        command(runner, ["git", "-C", str(path), "fetch", "--depth=1", "origin",
                         settings.devstack_revision])
        command(runner, ["git", "-C", str(path), "checkout", "--detach",
                         settings.devstack_revision])
    status = command(runner, ["git", "-C", str(path), "status", "--porcelain", "-z",
                              "--untracked-files=all"])
    allowed_untracked = {"local.conf", ".cirrus-bootstrap-state.json"}
    dirty = []
    records = status.split("\0")
    index = 0
    while index < len(records):
        row = records[index]
        index += 1
        if not row:
            continue
        state, name = row[:2], row[3:]
        if "R" in state or "C" in state:
            index += 1
            dirty.append(name)
        elif state != "??" or name not in allowed_untracked:
            dirty.append(name)
        elif name == "local.conf" and (not (path / name).is_file()
                                        or (path / name).is_symlink()
                                        or (path / name).read_text(encoding="utf-8") != expected_config):
            dirty.append(name)
    if dirty:
        raise BootstrapError("DevStack checkout has local changes; inspect before bootstrap: "
                             + ", ".join(dirty))
    head = command(runner, ["git", "-C", str(path), "rev-parse", "HEAD"]).strip()
    if head != settings.devstack_revision:
        try:
            present = runner(["git", "-C", str(path), "cat-file", "-e",
                              settings.devstack_revision + "^{commit}"], cwd=None,
                             env=child_environment(), text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, check=False)
        except OSError as error:
            raise BootstrapError(f"cannot inspect pinned commit: {error.strerror or 'execution failed'}") from None
        if present.returncode:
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
    try:
        descriptor, log_name = tempfile.mkstemp(
            prefix=settings.devstack_dir.name + "-cirrus-stack-", suffix=".log",
            dir=settings.devstack_dir.parent,
        )
        os.close(descriptor)
    except OSError as error:
        raise BootstrapError(f"cannot create private stack log: {error.strerror or 'creation failed'}") from None
    command(runner, ["./stack.sh"], cwd=settings.devstack_dir,
            environment=child_environment, sensitive_value=settings.admin_value,
            log_path=Path(log_name))
    write_state(settings)
    return "DevStack bootstrap completed; secret-free pin state recorded; stack output: " + log_name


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
