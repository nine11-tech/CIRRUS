#!/usr/bin/env bash
# S01-14: start, stop or smoke-test one Compose role profile.
#
#   profile.sh up <profile>       start the profile for development (ports on 127.0.0.1, data kept)
#   profile.sh down               stop the development stack (database volume kept)
#   profile.sh smoke <profile>    start a throwaway copy, compare its output with the fixtures,
#                                 then remove that copy and only that copy
#   profile.sh check-kafka-host   produce and consume through localhost:<CIRRUS_KAFKA_PORT>
#                                 against the running development stack
#   profile.sh info               print this checkout's project, database volume and password
#                                 directory as shell assignments (used by the README migration)
#
# Profiles: data, events, full. See infrastructure/compose/README.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

DIR=infrastructure/compose
FIXTURES=tests/fixtures/compose
LOCAL="${CIRRUS_LOCAL_DIR:-$ROOT/.local/compose}"
# Containers may use at most half of the 8 GB development machine; the rest is for the OS,
# editor, browser and the developer's own tools. The override may only lower the cap.
MAX_BUDGET_MIB=4096
# "-" not ":-": a variable that is set but empty is refused below, not replaced by the default.
BUDGET_MIB="${CIRRUS_PROFILE_BUDGET_MIB-$MAX_BUDGET_MIB}"
# Seconds to wait for the profile to become healthy; raise it for slow (emulated) hosts.
WAIT="${CIRRUS_WAIT_TIMEOUT-300}"
# Docker Engine 28 stopped other machines on the local network from reaching ports
# published on 127.0.0.1; older engines do not keep loopback ports private.
MIN_DOCKER_MAJOR=28

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# Compose resolves relative paths from infrastructure/compose, this script from the checkout,
# so a relative directory would mean two different places.
case "$LOCAL" in
  /*) ;;
  *) fail "CIRRUS_LOCAL_DIR must be an absolute path, got '$LOCAL'" ;;
esac

usage() {
  echo "usage: $0 up <data|events|full> | down | smoke <data|events|full> | check-kafka-host | info" >&2
  exit 2
}

action="${1:-}"
profile="${2:-}"
case "$action" in
  up | smoke)
    case "$profile" in data | events | full) ;; *) usage ;; esac
    [ $# -eq 2 ] || usage ;;
  down | check-kafka-host | info) [ $# -eq 1 ] || usage ;;
  *) usage ;;
esac

case "$profile" in
  data) checks=(data) ;;
  events) checks=(events) ;;
  full) checks=(data events) ;;
esac

# Whole numbers only, checked by length before any comparison: bash cannot compare a number
# longer than 64 bits, and its failed test would otherwise let the value through.
in_range() { # value min max
  case "$1" in '' | *[!0-9]*) return 1 ;; esac
  [ "${#1}" -le "${#3}" ] && [ "$1" -ge "$2" ] && [ "$1" -le "$3" ]
}
in_range "$BUDGET_MIB" 1 "$MAX_BUDGET_MIB" \
  || fail "CIRRUS_PROFILE_BUDGET_MIB must be a whole number of MiB from 1 to $MAX_BUDGET_MIB, got '$BUDGET_MIB'"
in_range "$WAIT" 1 86400 \
  || fail "CIRRUS_WAIT_TIMEOUT must be a whole number of seconds from 1 to 86400, got '$WAIT'"
WAIT=$((10#$WAIT))
# Longest a start waits for another start of this checkout to release the lock: by default
# the other start's own health wait plus 5 minutes for pulling and creating containers.
if [ -n "${CIRRUS_LOCK_TIMEOUT+set}" ]; then
  LOCK_TIMEOUT="$CIRRUS_LOCK_TIMEOUT"
  in_range "$LOCK_TIMEOUT" 1 86400 \
    || fail "CIRRUS_LOCK_TIMEOUT must be a whole number of seconds from 1 to 86400, got '$LOCK_TIMEOUT'"
else
  LOCK_TIMEOUT=$((WAIT + 300))
fi

# One project per checkout, so two clones on one machine never share a stack.
CHECKOUT_ID="$(python3 -c 'import hashlib, sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:8])' "$ROOT")"
DEV_PROJECT="cirrus-$CHECKOUT_ID"

# 1b: one `up` or `check-kafka-host` at a time per Compose project. Two parallel starts would
# each check the budget before the other's containers exist, and the budget reserves room for
# one host-check client only. The lock belongs to the project and its place is fixed
# here, never taken from the environment (CIRRUS_LOCAL_DIR, TMPDIR, ...), so every start of
# this project uses the same file: a private per-user directory under /tmp. Python's flock
# takes it (macOS has no flock(1)) on a handle it opens itself, then the script re-executes
# itself holding it and releases it on exit.
# Nothing a caller passes in counts as holding the lock: not a variable, not an inherited
# handle (flock belongs to the open file description, so one handle shared by two processes
# would count as held by both). After taking the lock, the locker writes its process ID and a
# random token into the lock file; exec keeps the process ID. The re-executed script skips
# locking only if the file holds its own process ID and that token. No two running processes
# share an ID, and the file changes only under the lock.
# A caller could also hand down a handle that is already locked. Each copy keeps the lock
# held, and two starts given one would wait for each other forever. The locker closes the
# copies in its own process; copies kept by a parent (make, a shell) it cannot close, so while
# it waits it reads the lock file: if the start named there is not running for 5 seconds, the
# holder is not a start and it stops with a clear error instead of waiting forever. A start is
# named by its process ID and that process's start time, so an unrelated process that has the
# same ID (reused) does not count as the start.
# The record is only a hint: any process of this user can write the file, and no portable call
# says which process holds a flock. So the wait also has a deadline, LOCK_TIMEOUT seconds
# from when it starts, whatever the record says. A start that reaches it stops before Docker.
LOCK_BASE=/tmp
LOCK_FILE="$LOCK_BASE/cirrus-compose-$(id -u)/$DEV_PROJECT.up.lock"

holds_up_lock() {
  local pid token
  [ -n "${CIRRUS_UP_LOCK_TOKEN:-}" ] && [ ! -L "$LOCK_FILE" ] && [ -f "$LOCK_FILE" ] \
    && read -r pid token _ <"$LOCK_FILE" 2>/dev/null \
    && [ "$pid" = "$$" ] && [ "$token" = "$CIRRUS_UP_LOCK_TOKEN" ]
}

case "$action" in up | check-kafka-host) needs_lock=yes ;; *) needs_lock=no ;; esac
if [ "$needs_lock" = yes ] && ! holds_up_lock; then
  # Restarted by the locker (same process ID) but the lock file no longer names this process:
  # stop instead of waiting on the lock this process already holds.
  if [ "${CIRRUS_UP_LOCK_PID:-}" = "$$" ]; then
    fail "the start lock $LOCK_FILE changed while this start held it; retry"
  fi
  exec python3 -c '
import fcntl, os, secrets, stat, subprocess, sys, time
lock_file, script, timeout = sys.argv[1:4]
# How long the lock may stay held with no running start named in it before this start gives
# up. A start names itself within microseconds of taking the lock.
ORPHAN_SECONDS = 5
directory = os.path.dirname(lock_file)
try:
    os.mkdir(directory, 0o700)
except FileExistsError:
    pass
info = os.lstat(directory)
if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o077):
    sys.exit(f"FAIL: lock directory {directory} must be a directory owned by you with mode 0700")
fd = os.open(lock_file, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
mine = os.fstat(fd)
for name in os.listdir("/dev/fd"):
    other = int(name)
    try:
        info = os.fstat(other)
    except OSError:
        continue
    if other != fd and (info.st_dev, info.st_ino) == (mine.st_dev, mine.st_ino):
        if other <= 2:
            null = os.open(os.devnull, os.O_RDWR)
            os.dup2(null, other)
            os.close(null)
        else:
            os.close(other)
def started_at(pid):
    """When process pid started, as text, or None if it is not running. With the ID, this
    names one process: a later process given the same ID has a later start time."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as stat_file:
            # Field 22, counted after the parenthesized command name, which may hold spaces.
            return stat_file.read().rsplit(b")", 1)[1].split()[19].decode()
    except FileNotFoundError:
        if os.path.isdir("/proc/self"):
            return None
    except (OSError, IndexError):
        return None
    # No /proc (macOS): ps prints the start time to the second.
    result = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                            text=True, env={"LC_ALL": "C", "PATH": os.environ.get("PATH", "")})
    return "_".join(result.stdout.split()) or None if result.returncode == 0 else None

def holder_is_running():
    # A start writes its process ID, a token and its start time right after taking the lock.
    try:
        pid, _, start = os.pread(fd, 256, 0).decode().split()
        pid = int(pid)
    except (ValueError, OSError):
        return False
    return pid > 0 and started_at(pid) == start

def try_lock():
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False

if not try_lock():
    deadline = time.monotonic() + int(timeout)
    print(f"waiting for another make up-* or check-kafka-host of this checkout to finish ({lock_file})...",
          file=sys.stderr, flush=True)
    orphaned_since = None
    while True:
        # Scheduling can also delay us between the clock check and the flock syscall.
        acquired = time.monotonic() < deadline and try_lock()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            sys.exit(f"FAIL: the start lock {lock_file} is still held after {timeout} s. If "
                     f"another make up-* or check-kafka-host of this checkout is still running, "
                     f"let it finish and retry, or raise CIRRUS_LOCK_TIMEOUT.")
        if acquired:
            break
        if holder_is_running():
            orphaned_since = None
        elif orphaned_since is None:
            orphaned_since = time.monotonic()
        elif time.monotonic() - orphaned_since > ORPHAN_SECONDS:
            sys.exit(f"FAIL: the start lock {lock_file} is held, but not by a running start of "
                     f"this checkout: the start named in it is not running. A handle on the lock "
                     f"file was probably passed down from a parent process (for example make or "
                     f"a shell), which still holds it. Close that handle or end that process, "
                     f"then retry.")
        time.sleep(min(0.2, remaining))
token = secrets.token_hex(16)
os.ftruncate(fd, 0)
me = started_at(os.getpid())
if me is None:
    sys.exit("FAIL: cannot read the start time of this process")
os.pwrite(fd, f"{os.getpid()} {token} {me}\n".encode(), 0)
os.set_inheritable(fd, True)
for name in ("CIRRUS_UP_LOCK_FD", "CIRRUS_UP_LOCK_HELD"):
    os.environ.pop(name, None)
os.environ["CIRRUS_UP_LOCK_TOKEN"] = token
os.environ["CIRRUS_UP_LOCK_PID"] = str(os.getpid())
os.execvp("bash", ["bash", script, *sys.argv[4:]])
' "$LOCK_FILE" "$ROOT/scripts/compose/profile.sh" "$LOCK_TIMEOUT" "$@"
fi

server="$(docker version --format '{{.Server.Version}}' 2>/dev/null)" \
  || fail "cannot reach the Docker daemon; start Docker and retry"
case "${server%%.*}" in '' | *[!0-9]*) fail "cannot read the Docker Engine version '$server'" ;; esac
if [ "${server%%.*}" -lt "$MIN_DOCKER_MAJOR" ]; then
  fail "Docker Engine $server is too old; $MIN_DOCKER_MAJOR.0 or newer is required to keep 127.0.0.1 ports private"
fi

# The single project name used by the first version of this tool (before per-checkout names).
LEGACY_PROJECT=cirrus
LEGACY_VOLUME="${LEGACY_PROJECT}_postgres-data"

# Everything Compose labels with this project: containers, volumes and networks. Returns
# non-zero if any lookup fails, so callers never mistake "could not list" for "nothing there".
project_resources() {
  local filter="label=com.docker.compose.project=$1" containers volumes networks
  containers="$(docker ps -aq --filter "$filter")" || return 1
  volumes="$(docker volume ls -q --filter "$filter")" || return 1
  networks="$(docker network ls -q --filter "$filter")" || return 1
  printf '%s\n' "$containers" "$volumes" "$networks" | sed '/^$/d'
}

# 0 if the volume exists, 1 if Docker says "no such volume"; any other error stops the run.
volume_exists() {
  local error
  if error="$(docker volume inspect "$1" 2>&1 >/dev/null)"; then
    return 0
  fi
  case "$error" in
    *'no such volume'*) return 1 ;;
    *) fail "cannot check whether volume $1 exists: $error" ;;
  esac
}

# Create the database password once, atomically: concurrent starts either create the same
# file or find it already there. The file is world-readable so the postgres user inside the
# container can read the bind-mounted secret; its directory must be private (0700).
# Some filesystems ignore chmod (for example a Windows drive under WSL, /mnt/c), so the
# permissions are read back, and the runner stops if the password could not stay private.
ensure_secret() {
  # A symbolic link here would let mkdir, chmod and the checks below act on a directory
  # elsewhere, and the password would be written there.
  [ ! -L "$CIRRUS_SECRETS_DIR" ] \
    || fail "the database password directory must be a real directory, not a symbolic link"
  (umask 077 && mkdir -p "$CIRRUS_SECRETS_DIR") 2>/dev/null \
    || fail "cannot create the database password directory"
  chmod 700 "$CIRRUS_SECRETS_DIR" 2>/dev/null \
    || fail "cannot set permissions on the database password directory"
  python3 - "$CIRRUS_SECRETS_DIR/postgres-password" <<'PY'
import errno, fcntl, os, secrets, stat, sys
path = sys.argv[1]
directory, NAME = os.path.split(path)

# Every file operation below is relative to one opened, verified and locked directory
# handle, so renaming or replacing the directory path mid-run cannot redirect them. The
# path is checked again at the end, because Docker Compose later reads the file by path.

def private(info, target, mask, wanted):
    mode = stat.S_IMODE(info.st_mode)
    if mode & mask or info.st_uid != os.geteuid():
        sys.exit(
            f"FAIL: {target} has mode {mode:04o} (owner uid {info.st_uid}), but must be {wanted} "
            f"and owned by you, so the database password stays private. This filesystem does "
            f"not keep Linux permissions (for example a Windows drive under WSL, /mnt/c). "
            f"Clone the repository inside the Linux filesystem (for example ~/), or set "
            f"CIRRUS_LOCAL_DIR to a directory there.")

def changed():
    sys.exit("FAIL: the database password directory was moved or replaced while in use. "
             "Nothing was started. Check who else can change it, then run the command again.")

def inspect_password():
    try:
        return os.lstat(NAME, dir_fd=directory_fd)
    except FileNotFoundError:
        return None
    except OSError:
        sys.exit("FAIL: cannot read the permissions of postgres-password")

def create_password():
    try:
        generated = secrets.token_urlsafe(32)
    except Exception:
        sys.exit("FAIL: cannot generate the database password")
    tmp = f".{NAME}.{secrets.token_hex(8)}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                     dir_fd=directory_fd)
    except OSError:
        sys.exit("FAIL: cannot create a temporary database password file")
    try:
        operation = "write the temporary database password file"
        with os.fdopen(fd, 'w') as f:
            f.write(generated + '\n')
            f.flush()
            operation = "set permissions on the temporary database password file"
            os.fchmod(f.fileno(), 0o644)
            if stat.S_IMODE(os.fstat(f.fileno()).st_mode) != 0o644:
                sys.exit(f"FAIL: cannot {operation}")
        operation = "publish the database password file"
        try:
            os.link(tmp, NAME, src_dir_fd=directory_fd, dst_dir_fd=directory_fd,
                    follow_symlinks=False)
        except FileExistsError:
            pass  # Another creator won. Validate its file before using it.
    except OSError:
        sys.exit(f"FAIL: cannot {operation}")
    finally:
        try:
            os.unlink(tmp, dir_fd=directory_fd)
        except OSError:
            sys.exit("FAIL: cannot remove the temporary database password file")

try:
    directory_info = os.lstat(directory)
except OSError:
    sys.exit("FAIL: cannot read the permissions of the database password directory")
# lstat, not stat: a symbolic link put in place after the shell's check is refused too.
if not stat.S_ISDIR(directory_info.st_mode):
    sys.exit("FAIL: the database password directory must be a real directory, not a symbolic link")

# Hold the directory lock until this subprocess exits. A concurrent validator must
# wait for the publisher to unlink its temporary name before checking the link count.
try:
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
except OSError as error:
    if error.errno in (errno.ELOOP, errno.ENOTDIR):
        changed()  # Replaced by a link or a file since the lstat above.
    sys.exit("FAIL: cannot lock the database password directory")
try:
    fcntl.flock(directory_fd, fcntl.LOCK_EX)
except OSError:
    sys.exit("FAIL: cannot lock the database password directory")
try:
    locked = os.fstat(directory_fd)
except OSError:
    sys.exit("FAIL: cannot read the permissions of the database password directory")
if (locked.st_dev, locked.st_ino) != (directory_info.st_dev, directory_info.st_ino):
    changed()
private(locked, directory, 0o077, "0700")

info = inspect_password()
if info is None:
    create_password()
    info = inspect_password()
    if info is None:
        sys.exit("FAIL: postgres-password disappeared during creation")
if not stat.S_ISREG(info.st_mode):
    sys.exit("FAIL: postgres-password must be a regular file")

# Refuse a symlink substituted after lstat. Nonblocking open also avoids waiting on a
# substituted FIFO. Check the opened file before reading any bytes.
try:
    with os.fdopen(os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                           dir_fd=directory_fd), newline='') as f:
        try:
            opened = os.fstat(f.fileno())
        except OSError:
            sys.exit("FAIL: cannot read the permissions of postgres-password")
        if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
            sys.exit("FAIL: postgres-password changed while opening it")
        if opened.st_nlink != 1:
            sys.exit("FAIL: postgres-password must have exactly one hard link")
        private(opened, path, 0o022, "0644 or stricter")
        content = f.read()
except (OSError, UnicodeError):
    sys.exit("FAIL: cannot read postgres-password")
# Only one final "\n" is removed; everything else is checked as written. str.splitlines()
# would also drop a trailing \v, \x1e, \r and other separators, so it is not used.
password = content[:-1] if content.endswith('\n') else content
if not password or password != password.strip() or not password.isprintable():
    sys.exit(f"FAIL: {path} must hold exactly one password line, without spaces around it "
             f"or control characters (such as NUL). "
             f"Nothing was changed. Restore the file, or, if the database holds nothing you need, "
             f"delete the file and the database volume.")

# Docker Compose reads the password by path: that path must still lead, without links,
# to the locked directory and the file just checked.
try:
    now_directory, now_file = os.lstat(directory), os.lstat(path)
except OSError:
    changed()
if ((now_directory.st_dev, now_directory.st_ino) != (locked.st_dev, locked.st_ino)
        or (now_file.st_dev, now_file.st_ino) != (opened.st_dev, opened.st_ino)):
    changed()
PY
}

# Sum the memory limits of the services that will be running (the profile's, plus any
# already running in this project from an earlier `up`) and the largest smoke container
# (the smoke checks run one at a time). Every service must declare a positive limit.
# Arguments: names of services already running.
check_budget() {
  "${compose[@]}" --profile full --profile smoke config --format json \
    | python3 -c '
import json, re, sys
budget = int(sys.argv[1]) * 2**20
profile, running = sys.argv[2], set(sys.argv[3:])
units = {"": 1, "b": 1, "k": 2**10, "m": 2**20, "g": 2**30}
services, smokes, extra = 0, [0], []
for name, service in sorted(json.load(sys.stdin)["services"].items()):
    match = re.fullmatch(r"([0-9]+)([bkmg]?)", str(service.get("mem_limit", "")).lower())
    if not match:
        sys.exit(f"FAIL: service {name} has no valid memory limit")
    size = int(match[1]) * units[match[2]]
    if size <= 0:
        sys.exit(f"FAIL: service {name} has memory limit 0, which Docker treats as unlimited")
    if name.startswith("smoke-"):
        smokes.append(size)
    elif profile in service.get("profiles", []):
        services += size
    elif name in running:
        services += size
        extra.append(name)
total = services + max(smokes)
names = ", ".join(extra)
also = f" (includes already running: {names}; make down to stop them)" if extra else ""
print(f"memory limit: {total // 2**20} MiB of {budget // 2**20} MiB budget{also}")
if total > budget:
    sys.exit(f"FAIL: profile needs {total // 2**20} MiB, over the {budget // 2**20} MiB budget")
' "$BUDGET_MIB" "$profile" "$@"
}

# Run one smoke service and compare its output with the fixture.
run_check() {
  local service="$1" fixture="$2" output="$3"
  local rc=0
  # Checked explicitly: when the caller uses `run_check ... || status=1`, bash ignores
  # `set -e` inside this function, and output that matches would otherwise hide a failure.
  "${compose[@]}" run --rm --no-deps -T "$service" > "$output" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "FAIL: $service exited with status $rc; output not compared" >&2
    return 1
  fi
  if diff -u "$fixture" "$output"; then
    echo "PASS: $service output matches $fixture"
  else
    echo "FAIL: $service output differs from $fixture" >&2
    return 1
  fi
}

case "$action" in
  up | down | check-kafka-host | info)
    # The default directory is inside this checkout. A shared CIRRUS_LOCAL_DIR gets one
    # directory per checkout, so two clones never use the same password file.
    if [ -n "${CIRRUS_LOCAL_DIR:-}" ]; then
      export CIRRUS_SECRETS_DIR="$LOCAL/$DEV_PROJECT/dev"
    else
      export CIRRUS_SECRETS_DIR="$LOCAL/dev"
    fi
    compose=(docker compose -p "$DEV_PROJECT" -f "$DIR/compose.yaml" -f "$DIR/compose.ports.yaml")
    volume="${DEV_PROJECT}_postgres-data"

    if [ "$action" = info ]; then
      # Read-only. Quoted for the shell, so the README can load it with eval.
      if volume_exists "$volume"; then exists=yes; else exists=no; fi
      printf 'project=%q\nvolume=%q\nvolume_exists=%s\nsecrets_dir=%q\nlegacy_password=%q\n' \
        "$DEV_PROJECT" "$volume" "$exists" "$CIRRUS_SECRETS_DIR" "$LOCAL/dev/postgres-password"
      exit 0
    fi

    if [ "$action" = down ]; then
      # Remove the containers with their anonymous volumes (the Kafka image declares some),
      # then the network. The named database volume is kept. No password is created here.
      "${compose[@]}" --profile full --profile smoke rm --stop --force --volumes
      "${compose[@]}" --profile full --profile smoke down --remove-orphans
      exit 0
    fi

    if [ "$action" = check-kafka-host ]; then
      [ -n "$("${compose[@]}" --profile events --profile full ps -q --status running kafka)" ] \
        || fail "Kafka is not running in $DEV_PROJECT; run make up-events (or make up-full) first"
      out="$(mktemp -d)"
      trap 'rm -rf "$out"' EXIT
      run_check smoke-kafka-host "$FIXTURES/kafka-host.expected" "$out/kafka-host.out"
      exit 0
    fi

    # The first version of this tool used one project, "cirrus", for every checkout. Its
    # stack would clash on ports, and its database would be silently replaced by an empty one.
    legacy="$(docker ps -q --filter label=com.docker.compose.project=$LEGACY_PROJECT)" \
      || fail "cannot list containers of the old project $LEGACY_PROJECT"
    if [ -n "$legacy" ]; then
      fail "the stack from the first version of this tool (project $LEGACY_PROJECT) is running and would clash on ports. Stop it, keeping its data: docker compose -p $LEGACY_PROJECT down"
    fi
    if [ "$profile" != events ] && [ "${CIRRUS_LEGACY_VOLUME:-}" != keep ] \
      && ! volume_exists "$volume" && volume_exists "$LEGACY_VOLUME"; then
      fail "found $LEGACY_VOLUME from the first version of this tool. make up-$profile would start an empty database in $volume instead. To keep the data, follow 'Moving from the first version' in infrastructure/compose/README.md. To start without it, rerun with CIRRUS_LEGACY_VOLUME=keep (the old volume is left untouched)."
    fi

    # A new password must never be paired with an existing database: it would not match.
    db_file="$CIRRUS_SECRETS_DIR/postgres-password"
    # Leave symlinks (including dangling ones) for ensure_secret to reject.
    if [ ! -L "$db_file" ] && [ ! -s "$db_file" ] && volume_exists "$volume"; then
      hint="Restore the file"
      if [ -n "${CIRRUS_LOCAL_DIR:-}" ] && [ -s "$LOCAL/dev/postgres-password" ]; then
        hint="If the older shared file $LOCAL/dev/postgres-password belongs to this checkout, copy it there"
      fi
      fail "volume $volume exists but $CIRRUS_SECRETS_DIR/postgres-password is missing or empty. $hint, or delete the database with: docker volume rm $volume"
    fi
    # Paused and restarting containers keep their memory, so they count like running ones.
    running="$("${compose[@]}" --profile full ps --services \
      --status running --status paused --status restarting)" \
      || fail "cannot list the running services of $DEV_PROJECT"
    ensure_secret
    # shellcheck disable=SC2086 # one service name per word
    check_budget $running
    "${compose[@]}" --profile "$profile" up --detach --wait --wait-timeout "$WAIT"
    "${compose[@]}" --profile "$profile" ps
    echo "project: $DEV_PROJECT (database volume: $volume)"
    ;;

  smoke)
    # A throwaway project: never reuse or remove a stack this script did not create.
    project="cirrus-smoke-$CHECKOUT_ID-$$-$RANDOM"
    existing="$(project_resources "$project")" \
      || fail "cannot list Docker containers, volumes or networks; not starting $project"
    if [ -n "$existing" ]; then
      fail "project $project already has containers, volumes or networks; refusing to touch it"
    fi
    (umask 077 && mkdir -p "$LOCAL")
    CIRRUS_SECRETS_DIR="$(mktemp -d "$LOCAL/smoke.XXXXXX")"
    export CIRRUS_SECRETS_DIR
    compose=(docker compose -p "$project" -f "$DIR/compose.yaml")
    out="$(mktemp -d)"
    # Written before anything starts and removed only after a verified cleanup, so a second
    # Ctrl-C during teardown cannot lose it. Paths are shell-quoted.
    recovery="$CIRRUS_SECRETS_DIR/RECOVERY"
    {
      printf 'Smoke project %s was not confirmed removed. Remove it with:\n' "$project"
      printf 'cd %q && CIRRUS_SECRETS_DIR=%q' "$ROOT" "$CIRRUS_SECRETS_DIR"
      printf ' %q' "${compose[@]}" --profile full --profile smoke down --volumes --remove-orphans
      printf '\nThen delete %q\n' "$CIRRUS_SECRETS_DIR"
    } > "$recovery"
    echo "smoke project: $project (if interrupted, see $recovery)"

    # shellcheck disable=SC2329 # called by the trap below
    cleanup() {
      local status=$?
      trap - EXIT INT TERM
      local failed=0 left
      "${compose[@]}" --profile full --profile smoke down --volumes --remove-orphans \
        > "$out/cleanup.log" 2>&1 || failed=1
      # Removal counts as done only if a successful lookup finds nothing left.
      if ! left="$(project_resources "$project" 2>> "$out/cleanup.log")"; then
        failed=1
        left="(unknown: listing Docker containers, volumes or networks failed)"
      fi
      if [ "$failed" -eq 1 ] || [ -n "$left" ]; then
        cat "$out/cleanup.log" >&2
        echo "FAIL: could not remove smoke project $project, or could not confirm it. Left in place:" >&2
        printf '%s\n' "${left:-(none listed)}" | sed 's/^/  /' >&2
        sed -n '2p' "$recovery" | sed 's/^/Remove it with: /' >&2
        echo "(password and these steps kept in $CIRRUS_SECRETS_DIR, log in $out/cleanup.log)" >&2
        exit 1
      fi
      rm -rf "$CIRRUS_SECRETS_DIR" "$out"
      exit "$status"
    }
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    ensure_secret
    check_budget
    if ! "${compose[@]}" --profile "$profile" up --detach --wait --wait-timeout "$WAIT"; then
      echo "FAIL: profile $profile did not become healthy; last logs of $project:" >&2
      "${compose[@]}" --profile "$profile" logs --no-color --tail 50 >&2 || true
      exit 1
    fi

    status=0
    for check in "${checks[@]}"; do
      run_check "smoke-$check" "$FIXTURES/$check.expected" "$out/$check.out" || status=1
    done
    if [ "$status" -ne 0 ]; then
      echo "last logs of $project:" >&2
      "${compose[@]}" --profile "$profile" logs --no-color --tail 50 >&2 || true
    fi
    ids="$("${compose[@]}" ps -q)" || ids=""
    if [ -n "$ids" ]; then
      echo "memory in use:"
      # shellcheck disable=SC2086 # one container ID per word
      docker stats --no-stream --format '  {{.Name}} {{.MemUsage}}' $ids
    fi
    # Evidence only, not part of the fixture: the CPU architecture the containers ran on.
    for id in $ids; do
      echo "  machine: $(docker exec "$id" uname -m)"
    done
    exit "$status"
    ;;
esac
