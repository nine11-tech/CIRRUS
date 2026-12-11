"""S03-19 isolated KRaft broker recovery rehearsal using a unique Compose project."""

import json
import re
import subprocess
import time
import uuid


PROJECT = f"cirrus-s03-19-ha-{uuid.uuid4().hex[:10]}"
FILE = "infrastructure/compose/ha-kafka.yaml"
TOPIC = "cirrus.s03_19.synthetic.v1"
EXPECTED = ["fixture-001:alpha", "fixture-002:beta"]


def compose(*args, input=None, check=True):
    return subprocess.run(
        ["docker", "compose", "-p", PROJECT, "-f", FILE, *args],
        input=input, text=True, capture_output=True, check=check,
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


def consume(node):
    result = cli(node, "kafka-console-consumer", "--bootstrap-server", f"{node}:19092",
                 "--topic", TOPIC, "--from-beginning", "--max-messages", "2", "--timeout-ms", "15000",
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
                       "--producer-property", "acks=all", "--producer-property", "enable.idempotence=true",
                       input="\n".join(EXPECTED) + "\n")
        initial = consume("kafka2")
        if producer.returncode != 0 or [value for _, value in initial] != EXPECTED:
            raise AssertionError("initial Kafka fixture mismatch")
        start = time.monotonic()
        compose("stop", f"kafka{leader}")
        survivor = "kafka2" if leader != "2" else "kafka3"
        after = wait_for(lambda: description(survivor) if re.search(rf"Leader: (?!{leader})[123]", description(survivor)) else None)
        recovered = consume(survivor)
        elapsed = round(time.monotonic() - start, 3)
        if recovered != initial:
            raise AssertionError(f"recovered messages mismatch: {recovered!r}")
        compose("start", f"kafka{leader}")
        restored = wait_for(lambda: description(survivor) if len(re.search(r"Isr: ([\d,]+)", description(survivor)).group(1).split(",")) == 3 else None)
        return {"status": "PASS", "recovered": [value for _, value in recovered],
                "count": len(recovered), "offsets": [offset for offset, _ in recovered],
                "failed_broker": int(leader), "recovery_seconds": elapsed, "before": before.strip(),
                "after": after.strip(), "restored": restored.strip(), "project": PROJECT}
    finally:
        compose("down", "--volumes", check=False)


if __name__ == "__main__":
    print(json.dumps(rehearse(), indent=2))
