"""S03-19: isolated physical streaming replication and manual recovery rehearsal."""

import json
import os
import pathlib
import secrets
import shutil
import socket
import subprocess
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
ATTENDANCE_QUERY = ("SELECT json_build_object('session', s.session_id, 'snapshot', s.snapshot_id, "
                    "'revision', s.revision, 'roster', (SELECT json_agg(json_build_array(r.student_id, "
                    "r.student_name, r.roster_position) ORDER BY r.roster_position) FROM attendance.roster_rows r "
                    "WHERE r.snapshot_id=s.snapshot_id)) FROM attendance.sessions s "
                    "WHERE s.session_id='s03-23-session'")


def verify_attendance_snapshot(before, after):
    """Reject absent or changed synthetic Attendance rows without echoing row values."""
    try:
        expected, actual = json.loads(before), json.loads(after)
        frozen = json.loads((ROOT / 'tests/fixtures/attendance/official-roster.json').read_text(encoding='utf-8'))
    except (TypeError, ValueError):
        raise AssertionError('Attendance fixture is absent or malformed') from None
    rows = [[student['student_id'], student['student_name'], index]
            for index, student in enumerate(frozen['students'], 1)]
    if (not isinstance(expected, dict) or expected != actual or expected.get('session') != 's03-23-session'
            or expected.get('snapshot') != 's03-23-roster' or expected.get('revision') != 1
            or expected.get('roster') != rows):
        raise AssertionError('Attendance fixture mismatch')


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


def provision_password(psql, sockets, port, env, credential):
    try:
        result = subprocess.run(
            [psql, "-X", "-v", "ON_ERROR_STOP=1", "-h", str(sockets), "-p", str(port), "-d", "postgres", "-c", "\\password cirrus_replication"],
            input=credential + "\n" + credential + "\n", text=True, capture_output=True,
            env=env, timeout=30, start_new_session=True,
        )
    except (subprocess.SubprocessError, OSError):
        raise RuntimeError("replication password provisioning failed (output suppressed)") from None
    if result.returncode:
        raise RuntimeError("replication password provisioning failed (output suppressed)")


def write_passfile(path, port, credential):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as secret:
        secret.write(f"127.0.0.1:{port}:replication:cirrus_replication:{credential}\n")


def check_standby_configuration(path, credential):
    if credential in path.read_text():
        raise RuntimeError("standby configuration contains a credential; output suppressed")


def wait_for(predicate, message, ignored=()):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except ignored:
            pass
        time.sleep(0.2)
    raise AssertionError(message)


def cleanup_instances(pg_ctl, root, paths, started, ctl):
    failures = []
    for path in paths:
        if path not in started:
            continue
        try:
            status = subprocess.run([pg_ctl, "-D", str(path), "status"], text=True, capture_output=True, timeout=30)
            if status.returncode == 0:
                ctl(path, "stop", "-m", "immediate", "-w")
            elif status.returncode != 3:
                raise RuntimeError("status uncertain")
            status = subprocess.run([pg_ctl, "-D", str(path), "status"], text=True, capture_output=True, timeout=30)
            if status.returncode != 3:
                raise RuntimeError("shutdown unconfirmed")
        except Exception:
            failures.append(path.name)
    if not failures:
        try:
            shutil.rmtree(root)
        except OSError:
            failures.append("temporary directory")
    return failures


def rehearse(*, attendance_fixture=False):
    if os.geteuid() == 0:
        raise RuntimeError("run as a non-root user; initdb refuses root")
    initdb, pg_ctl, psql, basebackup = (binary(x) for x in ("initdb", "pg_ctl", "psql", "pg_basebackup"))
    tmp = tempfile.mkdtemp(prefix="cirrus-s03-19-pg-")
    if True:
        root = pathlib.Path(tmp)
        primary, standby, sockets = (root / x for x in ("primary", "standby", "sockets"))
        sockets.mkdir(mode=0o700)
        primary_port, standby_port = free_port(), free_port()
        replication_key = secrets.token_urlsafe(32)
        passfile = root / "standby.pgpass"
        write_passfile(passfile, primary_port, replication_key)
        env = {**os.environ, "PGPASSFILE": str(passfile), "PGSERVICEFILE": "/dev/null"}
        env.pop("PGPASSWORD", None)
        # Mark before invoking start: a failed start may still have launched a server.
        started = set()

        def ctl(path, action, *extra):
            if action == "start":
                started.add(path)
            return run([pg_ctl, "-D", str(path), "-l", str(root / (path.name + ".log")), action, *extra])

        def sql(port, query):
            return run([psql, "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-h", str(sockets), "-p", str(port), "-d", "postgres", "-c", query], env=env)

        try:
            run([initdb, "-D", str(primary), "--auth-local=trust", "--auth-host=scram-sha-256", "--no-instructions"])
            with (primary / "postgresql.conf").open("a") as config:
                config.write(f"\nlisten_addresses = '127.0.0.1'\nport = {primary_port}\nunix_socket_directories = '{sockets}'\nwal_level = replica\nmax_wal_senders = 3\nmax_replication_slots = 3\nwal_keep_size = '64MB'\nfsync = on\n")
            ctl(primary, "start", "-w")
            sql(primary_port, "CREATE ROLE cirrus_replication WITH REPLICATION LOGIN")
            # psql's password command encrypts locally; raw input is never SQL or argv.
            provision_password(psql, sockets, primary_port, env, replication_key)
            sql(primary_port, "CREATE TABLE ha_fixture (id text PRIMARY KEY, value text NOT NULL)")
            if attendance_fixture:
                run([psql, "-X", "-v", "ON_ERROR_STOP=1", "-h", str(sockets), "-p", str(primary_port),
                     "-d", "postgres", "-f", str(ROOT / "database/migrations/attendance/001_initial.sql")], env=env)
            run([basebackup, "-D", str(standby), "-h", "127.0.0.1", "-p", str(primary_port), "-U", "cirrus_replication", "-X", "stream", "-R", "-C", "-S", "cirrus_s03_19"], env=env)
            check_standby_configuration(standby / "postgresql.auto.conf", replication_key)
            with (standby / "postgresql.conf").open("a") as config:
                config.write(f"\nport = {standby_port}\nlisten_addresses = ''\nunix_socket_directories = '{sockets}'\n")
            # postgres uses this private password file to reconnect after startup.
            with (standby / "postgresql.auto.conf").open("a") as config:
                config.write(f"\nprimary_conninfo = 'host=127.0.0.1 port={primary_port} user=cirrus_replication passfile={passfile} application_name=cirrus_standby'\n")
            ctl(standby, "start", "-w")
            wait_for(lambda: sql(primary_port, "SELECT count(*) FROM pg_stat_replication WHERE state='streaming'") == "1" and sql(standby_port, "SELECT pg_is_in_recovery()") == "t", "standby did not enter physical streaming replication")
            if attendance_fixture:
                run([psql, "-X", "-v", "ON_ERROR_STOP=1", "-h", str(sockets), "-p", str(primary_port),
                     "-d", "postgres", "-f", str(ROOT / "tests/fixtures/postgresql/s03_23_attendance.sql")], env=env)
                attendance_before = sql(primary_port, ATTENDANCE_QUERY)
                verify_attendance_snapshot(attendance_before, attendance_before)
                attendance_lsn = sql(primary_port, "SELECT pg_current_wal_lsn()")
                wait_for(lambda: sql(standby_port, ATTENDANCE_QUERY) == attendance_before,
                         "standby did not replay committed Attendance fixture", (subprocess.CalledProcessError,))
            sql(primary_port, "INSERT INTO ha_fixture VALUES ('fixture-001','alpha'),('fixture-002','beta')")
            committed_lsn = sql(primary_port, "SELECT pg_current_wal_lsn()")
            expected = "fixture-001|alpha\nfixture-002|beta"
            wait_for(lambda: sql(standby_port, "SELECT * FROM ha_fixture ORDER BY id") == expected, "standby did not receive exact committed fixture", (subprocess.CalledProcessError,))
            replay_lsn = sql(standby_port, "SELECT pg_last_wal_replay_lsn()")
            # An asynchronous primary continues to acknowledge writes while the
            # standby is absent; wait for replay before making a recovery claim.
            ctl(standby, "stop", "-m", "immediate", "-w")
            sql(primary_port, "INSERT INTO ha_fixture VALUES ('fixture-003','while-standby-down')")
            if attendance_fixture:
                sql(primary_port, "INSERT INTO attendance.sessions (session_id,snapshot_id,created_by,correlation_id) VALUES ('s03-23-down','s03-23-roster','synthetic-teacher','synthetic-down')")
                down_lsn = sql(primary_port, "SELECT pg_current_wal_lsn()")
            ctl(standby, "start", "-w")
            expected += "\nfixture-003|while-standby-down"
            wait_for(lambda: sql(standby_port, "SELECT * FROM ha_fixture ORDER BY id") == expected, "standby failed to catch up after interruption")
            if attendance_fixture:
                wait_for(lambda: sql(standby_port, "SELECT count(*) FROM attendance.sessions WHERE session_id='s03-23-down' AND snapshot_id='s03-23-roster' AND created_by='synthetic-teacher' AND correlation_id='synthetic-down'") == '1', "standby failed to replay Attendance write")
            replay_lsn = sql(standby_port, "SELECT pg_last_wal_replay_lsn()")
            start = time.monotonic()
            ctl(primary, "stop", "-m", "immediate", "-w")
            ctl(standby, "promote", "-w")
            recovered = sql(standby_port, "SELECT * FROM ha_fixture ORDER BY id")
            elapsed = round(time.monotonic() - start, 3)
            if recovered != expected or sql(standby_port, "SELECT pg_is_in_recovery()") != "f":
                raise AssertionError(f"recovery mismatch: {recovered!r}")
            result = {"status": "PASS", "postgres_version": sql(standby_port, "SHOW server_version"), "recovered": recovered.splitlines(), "row_count": 3, "first_commit_lsn": committed_lsn, "standby_replay_lsn_before_failure": replay_lsn, "recovery_seconds": elapsed, "mode": "asynchronous; manual promotion; verified fixture only"}
            if attendance_fixture:
                verify_attendance_snapshot(attendance_before, sql(standby_port, ATTENDANCE_QUERY))
                if sql(standby_port, "SELECT count(*) FROM attendance.sessions WHERE session_id='s03-23-down' AND snapshot_id='s03-23-roster' AND created_by='synthetic-teacher' AND correlation_id='synthetic-down'") != '1':
                    raise AssertionError('Attendance outage write missing after promotion')
                sql(standby_port, "INSERT INTO attendance.sessions (session_id,snapshot_id,created_by,correlation_id) VALUES ('s03-23-promoted','s03-23-roster','synthetic-teacher','synthetic-promoted')")
                if sql(standby_port, "SELECT count(*) FROM attendance.sessions WHERE session_id='s03-23-promoted' AND snapshot_id='s03-23-roster' AND created_by='synthetic-teacher' AND correlation_id='synthetic-promoted'") != '1':
                    raise AssertionError('Attendance write after promotion did not persist')
                result['attendance_fixture'] = 'six ordered synthetic rows and session match after promotion'
                result['attendance_commit_lsn'] = attendance_lsn
                result['attendance_standby_down_commit_lsn'] = down_lsn
                result['attendance_recovery_seconds'] = round(time.monotonic() - start, 3)
            return result
        finally:
            failures = cleanup_instances(pg_ctl, root, (standby, primary), started, ctl)
            if failures:
                import sys
                message = (f"PostgreSQL cleanup unconfirmed for {', '.join(failures)}; preserved {root}. "
                           f"Inspect only those data directories with pg_ctl -D <directory> status; "
                           "stop confirmed owned servers with pg_ctl -D <directory> stop -m immediate -w, "
                           "verify shutdown, then remove the preserved directory securely.")
                if sys.exc_info()[0] is not None:
                    print(message, file=sys.stderr)
                else:
                    raise RuntimeError(message)


if __name__ == "__main__":
    print(json.dumps(rehearse(), indent=2))
