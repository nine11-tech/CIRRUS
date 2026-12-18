"""Explicit root-only disposable LUKS/PostgreSQL test; never accepts a disk device."""
import argparse
import json
import os
from pathlib import Path
import pwd
import secrets
import shutil
import subprocess
import tempfile


def verify_key_rejection(run, backing, correct_key, wrong_key):
    """Distinguish a cryptographic rejection from a missing file/tool failure."""
    correct = run(["cryptsetup", "open", "--test-passphrase", "--key-file", correct_key, backing], check=False)
    wrong = run(["cryptsetup", "open", "--test-passphrase", "--key-file", wrong_key, backing], check=False)
    if correct.returncode != 0 or wrong.returncode != 2:
        raise ValueError("LUKS key verification requires correct-key success and wrong-key exit 2")


def probe(binary_directory, account):
    if os.geteuid() != 0:
        raise ValueError("root is required for a disposable mapper and mount")
    identity = pwd.getpwnam(account)
    if identity.pw_uid == 0:
        raise ValueError("PostgreSQL must run as an unprivileged account")
    binaries = Path(binary_directory).resolve(strict=True)
    for name in ("initdb", "pg_ctl", "postgres", "psql"):
        if not (binaries / name).is_file():
            raise ValueError("PostgreSQL server and client binaries are required")
    client = binaries / "psql"
    workspace = Path(tempfile.mkdtemp(prefix="cirrus-encryption-"))
    workspace.chmod(0o711)
    mountpoint = workspace / "mounted"
    mountpoint.mkdir()
    backing = workspace / "disposable.luks"
    keyfile = workspace / "ephemeral.key"
    wrong_keyfile = workspace / "wrong.key"
    mapper_name = "cirrus-test-" + secrets.token_hex(6)
    mapper = Path("/dev/mapper") / mapper_name
    mounted = opened = started = False

    def run(args, user=False, check=True):
        command = [str(part) for part in args]
        if user:
            command = ["runuser", "-u", account, "--"] + command
        return subprocess.run(command, check=check, capture_output=True, text=True, timeout=60)

    data = mountpoint / "database"
    socket = workspace / "socket"
    socket.mkdir()
    os.chown(socket, identity.pw_uid, identity.pw_gid)
    try:
        with backing.open("xb") as stream:
            stream.truncate(192 * 1024 * 1024)
        keyfile.touch(mode=0o600)
        keyfile.write_bytes(os.urandom(64))
        wrong_keyfile.touch(mode=0o600)
        wrong_keyfile.write_bytes(os.urandom(64))
        run(["cryptsetup", "luksFormat", "--batch-mode", "--type", "luks2", "--pbkdf", "pbkdf2",
             "--iter-time", "10", "--key-file", keyfile, backing])
        verify_key_rejection(run, backing, keyfile, wrong_keyfile)
        run(["cryptsetup", "open", "--key-file", keyfile, backing, mapper_name])
        opened = True
        run(["mkfs.ext4", "-q", "-m", "0", mapper])
        run(["mount", "-o", "nosuid,nodev", mapper, mountpoint])
        mounted = True
        data.mkdir()
        os.chown(data, identity.pw_uid, identity.pw_gid)
        run([binaries / "initdb", "-D", data, "--no-locale", "--encoding=UTF8", "--auth-local=trust", "--auth-host=reject"], user=True)
        # A private socket directory, no TCP listener and no system service.
        options = f"-c listen_addresses='' -c unix_socket_directories='{socket}' -c shared_buffers=16MB"
        run([binaries / "pg_ctl", "-D", data, "-l", data / "test.log", "-o", options, "-w", "start"], user=True)
        started = True
        marker = "CIRRUS_SYNTHETIC_" + secrets.token_hex(24)
        sql = "CREATE TABLE probe(value text); INSERT INTO probe VALUES ('" + marker + "'); CHECKPOINT;"
        run([client, "-h", socket, "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", sql], user=True)
        run([binaries / "pg_ctl", "-D", data, "-m", "fast", "-w", "stop"], user=True)
        started = False
        run(["umount", mountpoint])
        mounted = False
        run(["cryptsetup", "close", mapper_name])
        opened = False
        if marker.encode() in backing.read_bytes():
            raise ValueError("plaintext found in closed encrypted backing image")
        run(["cryptsetup", "open", "--key-file", keyfile, backing, mapper_name])
        opened = True
        run(["mount", "-o", "nosuid,nodev", mapper, mountpoint])
        mounted = True
        run([binaries / "pg_ctl", "-D", data, "-l", data / "test.log", "-o", options, "-w", "start"], user=True)
        started = True
        result = run([client, "-h", socket, "-d", "postgres", "-At", "-c", "SELECT value FROM probe"], user=True)
        if result.stdout.strip() != marker:
            raise ValueError("database persistence round trip failed")
        version = run([binaries / "postgres", "--version"]).stdout.strip()
        return {"postgres_version": version, "missing_key_rejected": True,
                "correct_key_accepted": True, "wrong_key_exit_code": 2,
                "plaintext_absent_from_closed_image": True, "database_reopen_matches": True,
                "scope": "disposable 192 MiB LUKS2 image; not existing volumes or application-version qualification"}
    finally:
        # Fail closed: retain the workspace rather than delete through a mount.
        if started or (data / "postmaster.pid").exists():
            run([binaries / "pg_ctl", "-D", data, "-m", "fast", "-w", "stop"], user=True)
        if mounted or os.path.ismount(mountpoint):
            run(["umount", mountpoint])
        if opened or mapper.exists():
            run(["cryptsetup", "close", mapper_name])
        if os.path.ismount(mountpoint) or mapper.exists():
            raise RuntimeError("disposable storage remains active; workspace retained")
        shutil.rmtree(workspace)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--postgres-bin", required=True)
    parser.add_argument("--account", required=True)
    arguments = parser.parse_args()
    print(json.dumps(probe(arguments.postgres_bin, arguments.account), sort_keys=True))
