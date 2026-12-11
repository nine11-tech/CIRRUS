"""S03-19: isolated physical streaming replication and manual recovery rehearsal."""

import json
import os
import pathlib
import secrets
import socket
import subprocess
import tempfile
import time


def binary(name):
    bindir = subprocess.check_output(["pg_config", "--bindir"], text=True).strip()
    path = pathlib.Path(bindir) / name
    if not path.is_file():
        raise RuntimeError(f"required PostgreSQL server tool missing: {path}")
    return str(path)


def run(args, *, env=None):
    return subprocess.run(args, check=True, text=True, capture_output=True, env=env).stdout.strip()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def rehearse():
    if os.geteuid() == 0:
        raise RuntimeError("run as a non-root user; initdb refuses root")
    initdb, pg_ctl, psql, basebackup = (binary(x) for x in ("initdb", "pg_ctl", "psql", "pg_basebackup"))
    with tempfile.TemporaryDirectory(prefix="cirrus-s03-19-pg-") as tmp:
        root = pathlib.Path(tmp)
        primary, standby, sockets = (root / x for x in ("primary", "standby", "sockets"))
        sockets.mkdir(mode=0o700)
        primary_port, standby_port = free_port(), free_port()
        replication_key = secrets.token_urlsafe(32)
        env = {**os.environ, "PGPASSWORD": replication_key, "PGPASSFILE": "/dev/null", "PGSERVICEFILE": "/dev/null"}
        started = []

        def ctl(path, action, *extra):
            return run([pg_ctl, "-D", str(path), "-l", str(root / (path.name + ".log")), action, *extra])

        def sql(port, query):
            return run([psql, "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-h", str(sockets), "-p", str(port), "-d", "postgres", "-c", query], env=env)

        try:
            run([initdb, "-D", str(primary), "--auth-local=trust", "--auth-host=scram-sha-256", "--no-instructions"])
            with (primary / "postgresql.conf").open("a") as config:
                config.write(f"\nlisten_addresses = '127.0.0.1'\nport = {primary_port}\nunix_socket_directories = '{sockets}'\nwal_level = replica\nmax_wal_senders = 3\nmax_replication_slots = 3\nwal_keep_size = '64MB'\nfsync = on\n")
            ctl(primary, "start", "-w")
            started.append(primary)
            sql(primary_port, "CREATE ROLE cirrus_replication WITH REPLICATION LOGIN PASSWORD '" + replication_key + "'")
            sql(primary_port, "CREATE TABLE ha_fixture (id text PRIMARY KEY, value text NOT NULL)")
            run([basebackup, "-D", str(standby), "-h", "127.0.0.1", "-p", str(primary_port), "-U", "cirrus_replication", "-X", "stream", "-R", "-C", "-S", "cirrus_s03_19"], env=env)
            with (standby / "postgresql.conf").open("a") as config:
                config.write(f"\nport = {standby_port}\nlisten_addresses = ''\nunix_socket_directories = '{sockets}'\n")
            # postgres uses this private password file to reconnect after startup.
            passfile = root / "standby.pgpass"
            passfile.write_text(f"127.0.0.1:{primary_port}:replication:cirrus_replication:{replication_key}\n")
            passfile.chmod(0o600)
            with (standby / "postgresql.auto.conf").open("a") as config:
                config.write(f"\nprimary_conninfo = 'host=127.0.0.1 port={primary_port} user=cirrus_replication passfile={passfile} application_name=cirrus_standby'\n")
            ctl(standby, "start", "-w")
            started.append(standby)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if sql(primary_port, "SELECT count(*) FROM pg_stat_replication WHERE state='streaming'") == "1" and sql(standby_port, "SELECT pg_is_in_recovery()") == "t":
                    break
                time.sleep(0.2)
            else:
                raise AssertionError("standby did not enter physical streaming replication")
            sql(primary_port, "INSERT INTO ha_fixture VALUES ('fixture-001','alpha'),('fixture-002','beta')")
            committed_lsn = sql(primary_port, "SELECT pg_current_wal_lsn()")
            expected = "fixture-001|alpha\nfixture-002|beta"
            while time.monotonic() < deadline:
                try:
                    if sql(standby_port, "SELECT * FROM ha_fixture ORDER BY id") == expected:
                        break
                except subprocess.CalledProcessError:
                    pass
                time.sleep(0.2)
            else:
                raise AssertionError("standby did not receive exact committed fixture")
            replay_lsn = sql(standby_port, "SELECT pg_last_wal_replay_lsn()")
            # An asynchronous primary continues to acknowledge writes while the
            # standby is absent; wait for replay before making a recovery claim.
            ctl(standby, "stop", "-m", "immediate", "-w")
            started.remove(standby)
            sql(primary_port, "INSERT INTO ha_fixture VALUES ('fixture-003','while-standby-down')")
            ctl(standby, "start", "-w")
            started.append(standby)
            expected += "\nfixture-003|while-standby-down"
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if sql(standby_port, "SELECT * FROM ha_fixture ORDER BY id") == expected:
                    break
                time.sleep(0.2)
            else:
                raise AssertionError("standby failed to catch up after interruption")
            replay_lsn = sql(standby_port, "SELECT pg_last_wal_replay_lsn()")
            start = time.monotonic()
            ctl(primary, "stop", "-m", "immediate", "-w")
            started.remove(primary)
            ctl(standby, "promote", "-w")
            recovered = sql(standby_port, "SELECT * FROM ha_fixture ORDER BY id")
            elapsed = round(time.monotonic() - start, 3)
            if recovered != expected or sql(standby_port, "SELECT pg_is_in_recovery()") != "f":
                raise AssertionError(f"recovery mismatch: {recovered!r}")
            return {"status": "PASS", "postgres_version": sql(standby_port, "SHOW server_version"), "recovered": recovered.splitlines(), "row_count": 3, "first_commit_lsn": committed_lsn, "standby_replay_lsn_before_failure": replay_lsn, "recovery_seconds": elapsed, "mode": "asynchronous; manual promotion; verified fixture only"}
        finally:
            for path in reversed(started):
                try:
                    ctl(path, "stop", "-m", "immediate", "-w")
                except subprocess.CalledProcessError:
                    # Preserve data for diagnosis if a server could not be stopped safely.
                    raise RuntimeError(f"could not stop isolated {path}; data at {root}")


if __name__ == "__main__":
    print(json.dumps(rehearse(), indent=2))
