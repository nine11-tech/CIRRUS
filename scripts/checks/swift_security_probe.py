"""S04-04: fail-closed evaluation of recorded Swift security responses.

Input is an operator-supplied transcript, not independently collected live proof.
No credentials, object bodies or encryption keys belong in this transcript.
"""
import argparse
import json
import re
from pathlib import Path

from scripts.checks.swift_container_plan import DEFAULT_CONTAINERS, mock_plan


class ProbeError(ValueError):
    """A missing, malformed or unsafe observation."""


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def exact_fields(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ProbeError("missing or unsupported transcript fields")


def headers(response, success):
    exact_fields(response, ("status", "headers"))
    if not isinstance(response, dict) or type(response.get("status")) is not int or response["status"] not in success:
        raise ProbeError("missing or unsuccessful HTTP response")
    raw = response.get("headers")
    if not isinstance(raw, dict):
        raise ProbeError("HTTP headers must be recorded")
    normalized = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not isinstance(value, str) or name.lower() in normalized:
            raise ProbeError("invalid or ambiguous HTTP headers")
        if "\r" in value or "\n" in value:
            raise ProbeError("invalid header value")
        if name.lower() in {"authorization", "x-auth-token", "x-storage-token", "set-cookie"}:
            raise ProbeError("credential-bearing response headers must be removed")
        normalized[name.lower()] = value
    return normalized


def validate(transcript):
    exact_fields(transcript, ("schema_version", "observed_at", "max_retention_seconds", "expected_containers", "containers"))
    if not isinstance(transcript, dict) or transcript.get("schema_version") != 1 or type(transcript.get("schema_version")) is not int:
        raise ProbeError("unsupported transcript schema")
    observed = transcript.get("observed_at")
    retention = transcript.get("max_retention_seconds")
    if not integer(observed, 1) or not integer(retention, 1):
        raise ProbeError("observation time and retention bound must be positive integer seconds")
    expected = transcript.get("expected_containers")
    containers = transcript.get("containers")
    if (not isinstance(expected, list) or not expected or
            any(not isinstance(name, str) or not name for name in expected) or len(set(expected)) != len(expected)):
        raise ProbeError("explicit unique container inventory required")
    required = {item["name"] for item in DEFAULT_CONTAINERS.values()}
    if not required <= set(expected):
        raise ProbeError("inventory must include the required photos and references containers")
    if not isinstance(containers, list) or len(containers) != len(expected):
        raise ProbeError("container observations do not cover inventory")
    seen = set()
    count = 0
    for container in containers:
        exact_fields(container, ("name", "head", "head_as_owner", "anonymous_get", "objects"))
        name = container.get("name")
        if name not in expected or name in seen:
            raise ProbeError("unknown or duplicate container")
        seen.add(name)
        response_headers = headers(container.get("head"), {204})
        # Swift omits empty metadata; non-owner responses can also strip ACLs.
        # Owner provenance is operator-attested, like the rest of this transcript.
        if container["head_as_owner"] is not True:
            raise ProbeError("container HEAD must be collected as the Swift owner")
        try:
            mock_plan({"containers": {key: {"name": item, "read_acl": response_headers.get("x-container-read", ""),
                                          "write_acl": response_headers.get("x-container-write", "")}
                                      for key, item in (("photos", "probe-photos"), ("references", "probe-references"))}})
        except ValueError:
            raise ProbeError("public or unsupported container ACL") from None
        headers(container.get("anonymous_get"), {401, 403})
        objects = container.get("objects")
        if not isinstance(objects, list) or not objects:
            raise ProbeError("each container needs an explicit object sample")
        names = set()
        for obj in objects:
            exact_fields(obj, ("name", "head", "anonymous_get", "encryption"))
            if not isinstance(obj, dict) or not isinstance(obj.get("name"), str) or not obj["name"] or obj["name"] in names:
                raise ProbeError("invalid or duplicate object sample")
            names.add(obj["name"])
            object_headers = headers(obj.get("head"), {200})
            expiry = object_headers.get("x-delete-at", "")
            if not re.fullmatch(r"[0-9]{1,12}", expiry) or not observed < int(expiry) <= observed + retention:
                raise ProbeError("object expiry missing, expired or beyond retention bound")
            headers(obj.get("anonymous_get"), {401, 403})
            evidence = obj.get("encryption")
            exact_fields(evidence, ("source", "plaintext_sha256", "backend_sha256", "roundtrip_sha256", "missing_key_rejected"))
            if not isinstance(evidence, dict) or evidence.get("source") != "operator-backend-roundtrip":
                raise ProbeError("independent backend encryption evidence required; API labels are insufficient")
            digests = [evidence.get(key) for key in ("plaintext_sha256", "backend_sha256", "roundtrip_sha256")]
            if any(not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{64}", item) for item in digests):
                raise ProbeError("encryption comparison digests are missing or malformed")
            if digests[0] == digests[1] or digests[0] != digests[2] or evidence.get("missing_key_rejected") is not True:
                raise ProbeError("unencrypted, unsuccessful round trip or missing-key failure")
            count += 1
    return {"result": "PASS", "containers_checked": len(seen), "object_samples_checked": count,
            "scope": "recorded response evaluation; not independent live collection or exhaustive object audit"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript", type=Path)
    args = parser.parse_args()
    try:
        result = validate(json.loads(args.transcript.read_text()))
    except (OSError, ValueError, TypeError):
        parser.exit(1, "FAIL: invalid or unsafe Swift security transcript\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
