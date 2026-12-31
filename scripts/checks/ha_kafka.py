"""S03-19 isolated KRaft broker recovery rehearsal using a unique Compose project."""

import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


PROJECT = f"cirrus-s03-19-ha-{uuid.uuid4().hex[:10]}"
FILE = str(Path(__file__).resolve().parents[2] / "infrastructure/compose/ha-kafka.yaml")
TOPIC = "cirrus.s03_19.synthetic.v1"
# What the pinned apache/kafka image declares (as DATA_DIRS in k8s_render.py, kept equal by a test):
# its VOLUMEs, and the log folder a broker configured from the environment uses when
# KAFKA_LOG_DIRS is unset (Kafka's own default, seen in a broker run for #210).
IMAGE_VOLUMES = ("/etc/kafka/secrets", "/mnt/shared/config", "/var/lib/kafka/data")
IMAGE_LOG_DIRS = "/tmp/kafka-logs"


def within(path, folder):
    folder = folder.rstrip("/")
    return path.rstrip("/") == folder or path.startswith(folder + "/")


def check_storage(text):
    """Problems with where each broker in the Compose file keeps its logs: they must be on that
    broker's named volume, below its root, and not under an image VOLUME left unmounted."""
    head, _, body = text.partition("\nservices:\n")
    services, _, _ = body.partition("\nvolumes:\n")
    shared = re.findall(r"^    KAFKA_LOG_DIRS: *(\S+)", head, re.M)
    problems = []
    blocks = re.split(r"^  (kafka\d+):\n", services, flags=re.M)[1:]
    if not blocks:
        return ["no kafka<N> service found"]
    for name, block in zip(blocks[::2], blocks[1::2]):
        own = re.findall(r"^      KAFKA_LOG_DIRS: *(\S+)", block, re.M)
        folders = (own or shared or [IMAGE_LOG_DIRS])[0].split(",")
        listed = re.search(r"^    volumes: *\[(.*)\]", block, re.M)
        mounts = []
        for item in (listed.group(1).split(",") if listed else []):
            source, _, target = item.strip().partition(":")
            mounts.append((target.split(":")[0], source, not source.startswith(("/", ".", "~"))))
        exact = {path.rstrip("/") for path, _, _ in mounts}
        for folder in folders:
            layers = [(path, f"volume {source}", named) for path, source, named in mounts if within(folder, path)]
            layers += [(path, f"the image VOLUME {path}", False) for path in IMAGE_VOLUMES
                       if path.rstrip("/") not in exact and within(folder, path)]
            if not layers:
                problems.append(f"{name}: log dir {folder} is on no volume, so the named volume stays empty")
                continue
            path, what, named = max(layers, key=lambda layer: len(layer[0].rstrip("/")))
            if not named:
                problems.append(f"{name}: log dir {folder} is on {what}, not on its named volume")
            elif folder.rstrip("/") == path.rstrip("/"):
                problems.append(f"{name}: log dir {folder} is the root of {what}; use a folder below it")
    return problems
EXPECTED = ["fixture-001:alpha", "fixture-002:beta"]


def compose(*args, input=None, check=True):
    return subprocess.run(
        ["docker", "compose", "-p", PROJECT, "-f", FILE, *args],
        input=input, text=True, capture_output=True, check=check,
        timeout=180 if args and args[0] in ("up", "down") else 45,
    )


def cli(node, script, *args, input=None, check=True):
    return compose("exec", "-T", node, f"/opt/kafka/bin/{script}.sh", *args, input=input, check=check)


def description(node="kafka2"):
    return cli(node, "kafka-topics", "--bootstrap-server", f"{node}:19092", "--describe", "--topic", TOPIC).stdout


def wait_for(predicate, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except subprocess.CalledProcessError:
            pass
        time.sleep(2)
    raise AssertionError("Kafka state did not converge before deadline")


def consume(node, count=2):
    result = cli(node, "kafka-console-consumer", "--bootstrap-server", f"{node}:19092",
                 "--topic", TOPIC, "--from-beginning", "--max-messages", str(count), "--timeout-ms", "15000",
                 "--formatter-property", "print.offset=true")
    records = []
    for line in result.stdout.strip().splitlines():
        match = re.fullmatch(r"Offset:(\d+)\s+(.+)", line)
        if not match:
            raise AssertionError(f"unexpected consumer record: {line!r}")
        records.append((int(match.group(1)), match.group(2)))
    return records


def rehearse():
    # Docker Compose project name is unique. Only this project's volumes are deleted.
    overall_start = time.monotonic()
    problems = check_storage(Path(FILE).read_text(encoding="utf-8"))
    if problems:
        raise RuntimeError("Kafka logs would not be on the brokers' volumes: " + "; ".join(problems))
    try:
        started = compose("up", "-d", "--wait", check=False)
        if started.returncode:
            detail = (started.stderr or started.stdout).strip()
            raise RuntimeError(f"isolated Kafka start failed: {detail}")
        wait_for(lambda: cli("kafka1", "kafka-broker-api-versions", "--bootstrap-server", "kafka1:19092").returncode == 0)
        cli("kafka1", "kafka-topics", "--bootstrap-server", "kafka1:19092", "--create", "--topic", TOPIC,
            "--partitions", "1", "--replication-factor", "3", "--config", "min.insync.replicas=2")
        before = wait_for(lambda: description() if re.search(r"Isr: 1,2,3|Isr: 1,3,2|Isr: 2,1,3|Isr: 2,3,1|Isr: 3,1,2|Isr: 3,2,1", description()) else None)
        leader = re.search(r"Leader: (\d)", before).group(1)
        producer = cli("kafka2", "kafka-console-producer", "--bootstrap-server", "kafka2:19092", "--topic", TOPIC,
                       "--sync", "--producer-property", "acks=all", "--producer-property", "enable.idempotence=true",
                       input="\n".join(EXPECTED) + "\n")
        initial = consume("kafka2")
        if producer.returncode != 0 or [value for _, value in initial] != EXPECTED:
            raise AssertionError("initial Kafka fixture mismatch")
        start = time.monotonic()
        compose("stop", f"kafka{leader}")
        survivor = "kafka2" if leader != "2" else "kafka3"
        def converged():
            state = description(survivor)
            match = re.search(r"Isr: ([\d,]+)", state)
            return state if re.search(rf"Leader: (?!{leader})[123]", state) and match and set(match.group(1).split(",")) == ({"1", "2", "3"} - {leader}) else None
        after = wait_for(converged)
        election_seconds = round(time.monotonic() - start, 3)
        write_start = time.monotonic()
        extra = "fixture-003:while-leader-down"
        cli(survivor, "kafka-console-producer", "--bootstrap-server", f"{survivor}:19092", "--topic", TOPIC,
            "--sync", "--producer-property", "acks=all", "--producer-property", "enable.idempotence=true", input=extra + "\n")
        production_seconds = round(time.monotonic() - write_start, 3)
        consume_start = time.monotonic()
        recovered = consume(survivor, 3)
        consumption_seconds = round(time.monotonic() - consume_start, 3)
        elapsed = round(time.monotonic() - start, 3)
        if recovered[:2] != initial or [v for _, v in recovered] != EXPECTED + [extra]:
            raise AssertionError(f"recovered messages mismatch: {recovered!r}")
        restart_start = time.monotonic()
        compose("start", f"kafka{leader}")
        restored = wait_for(lambda: description(survivor) if len(re.search(r"Isr: ([\d,]+)", description(survivor)).group(1).split(",")) == 3 else None)
        isr_recovery_seconds = round(time.monotonic() - restart_start, 3)
        if consume(survivor, 3) != recovered:
            raise AssertionError("fixtures differ after ISR restoration")
        return {"status": "PASS", "recovered": [value for _, value in recovered],
                "count": len(recovered), "offsets": [offset for offset, _ in recovered],
                "failed_broker": int(leader), "recovery_seconds": elapsed, "election_seconds": election_seconds, "production_seconds": production_seconds, "consumption_seconds": consumption_seconds, "isr_recovery_seconds": isr_recovery_seconds, "rehearsal_seconds_before_cleanup": round(time.monotonic() - overall_start, 3), "before": before.strip(),
                "after": after.strip(), "restored": restored.strip(), "project": PROJECT}
    finally:
        active_error = sys.exc_info()[0] is not None
        try:
            down = compose("down", "--volumes", "--remove-orphans", check=False)
            if down.returncode:
                raise RuntimeError("compose down failed")
            for kind in ("container", "network", "volume"):
                args = ["docker", kind, "ls", "-q"]
                if kind == "container":
                    args.append("--all")
                result = subprocess.run([*args, "--filter", f"label=com.docker.compose.project={PROJECT}"], text=True, capture_output=True, check=True, timeout=30)
                if result.stdout.strip():
                    raise RuntimeError(f"{kind} resources remain")
        except Exception:
            message = f"Kafka cleanup unconfirmed for project {PROJECT}; recover with: docker compose -p {PROJECT} -f {FILE!r} down --volumes --remove-orphans"
            if active_error:
                print(message, file=sys.stderr)
            else:
                raise RuntimeError(message) from None


if __name__ == "__main__":
    print(json.dumps(rehearse(), indent=2))
