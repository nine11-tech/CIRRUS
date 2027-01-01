"""Collect the S04-18 brief observations of one clean deployment run (S04-10).

The operator writes a manifest with one observation per brief requirement of
config/release-checklist.json and the evidence files behind it. This collector
checks the manifest, hashes every evidence file, writes the collector record
next to the evidence, and prints the part of the S04-15 run bundle that
scripts/checks/release_acceptance.py reads: ``brief_observations`` and the
``collector_artifact`` entry. Any missing, unknown or invalid field stops it
before anything is written.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "config/release-checklist.json"
IDENT = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
COMMIT = r"(?!0{40}$)[0-9a-f]{40}"
STATUSES = ("observed", "not_observed")
# The same relative-path form as release_acceptance.local_artifact.
PATH = r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*"
MAX_NOTE = 600
LIVE_ORIGIN = "designated-host"
# Public evidence must not carry Keystone IDs or addresses (team rule on #61).
PRIVATE_VALUES = (
    (re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])"), "a 32-character hex ID"),
    # A trailing "." is allowed ("on 10.0.0.5." or "10.0.0.5.txt"); a fifth number is not.
    (re.compile(r"(?<![0-9])(?<![0-9]\.)(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?!\.?[0-9])"), "an IPv4 address"),
)


class ManifestError(ValueError):
    """The manifest or its evidence cannot be collected."""


def require(condition, message):
    if not condition:
        raise ManifestError(message)


def fields(value, label, names):
    require(isinstance(value, dict), f"{label} must be an object")
    expected = set(names.split())
    missing = sorted(expected - value.keys())
    require(not missing, f"{label} is missing {', '.join(missing)}")
    require(value.keys() <= expected, f"{label} contains unexpected fields")
    return value


def match(value, pattern, label):
    require(isinstance(value, str) and re.fullmatch(pattern, value), f"invalid {label}")
    return value


def public(value, label):
    for pattern, kind in PRIVATE_VALUES:
        require(not pattern.search(value), f"{label} contains {kind}; describe it without the value")
    return value


def observation_note(value, label):
    require(isinstance(value, str) and value.strip(), f"{label} must contain an observation")
    require(len(value) <= MAX_NOTE, f"{label} is longer than {MAX_NOTE} characters")
    return public(value, label).strip()


def requirements(policy_path):
    policy = json.loads(Path(policy_path).read_text(encoding="utf-8"))
    brief = policy.get("brief_requirements")
    require(isinstance(brief, dict) and brief, "the policy has no brief requirements")
    return sorted(brief)


def evidence_file(root, relative, label):
    require(isinstance(relative, str) and re.fullmatch(PATH, relative), f"invalid {label}")
    # Check the raw segments: PurePosixPath drops "." and would hide a duplicate name.
    require(not {".", ".."} & set(relative.split("/")),
            f"{label} must be a plain path inside the evidence folder")
    public(relative, label)
    current = root
    for part in PurePosixPath(relative).parts:
        current = current / part
        info = os.lstat(current) if os.path.lexists(current) else None
        require(info is not None, f"{label} does not exist")
        require(not stat.S_ISLNK(info.st_mode), f"{label} goes through a symbolic link")
    require(stat.S_ISREG(info.st_mode), f"{label} is not a regular file")
    # O_NOFOLLOW and fstat: a link swapped in after the lstat checks is not followed.
    descriptor = os.open(current, os.O_RDONLY | os.O_NOFOLLOW)
    require(stat.S_ISREG(os.fstat(descriptor).st_mode), f"{label} is not a regular file")
    digest = hashlib.sha256()
    with os.fdopen(descriptor, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def collect(manifest, root, expected):
    fields(manifest, "manifest", "schema_version run_id host_id commit observations")
    require(type(manifest["schema_version"]) is int and manifest["schema_version"] == 1,
            "unsupported manifest schema version")
    public(match(manifest["run_id"], IDENT, "run ID"), "run ID")
    public(match(manifest["host_id"], IDENT, "host ID"), "host ID")
    match(manifest["commit"], COMMIT, "commit")
    observations = manifest["observations"]
    require(isinstance(observations, dict), "observations must be an object")
    missing = sorted(set(expected) - observations.keys())
    require(not missing, f"missing brief requirements: {', '.join(missing)}")
    unknown = sorted(observations.keys() - set(expected))
    require(not unknown, f"unknown brief requirements: {', '.join(unknown)}")
    record = {}
    for item in expected:
        entry = fields(observations[item], f"brief requirement {item}", "status observation evidence")
        require(entry["status"] in STATUSES, f"brief requirement {item} has an invalid status")
        note = observation_note(entry["observation"], f"brief requirement {item}")
        files = entry["evidence"]
        require(isinstance(files, list) and files, f"brief requirement {item} has no evidence file")
        require(len(set(files)) == len(files), f"brief requirement {item} lists an evidence file twice")
        hashes = {name: evidence_file(root, name, f"evidence {name!r} of {item}") for name in files}
        record[item] = {"status": entry["status"], "observation": note, "evidence": hashes}
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--output", required=True,
                        help="collector record, relative to the evidence root; must not exist")
    parser.add_argument("--artifact-id", required=True)
    parser.add_argument("--policy", type=Path, default=POLICY)
    args = parser.parse_args(argv)
    try:
        root = args.evidence_root.resolve(strict=True)
        require(root.is_dir(), "the evidence root is not a folder")
        public(match(args.artifact_id, IDENT, "artifact ID"), "artifact ID")
        require(re.fullmatch(r"[A-Za-z0-9_.-]+", args.output) and args.output not in (".", ".."),
                "the output must be a file name directly in the evidence folder")
        public(args.output, "the output name")
        output = PurePosixPath(args.output)
        target = root / output.name
        require(not os.path.lexists(target), "the output already exists; collect into a new file")
        try:
            manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ManifestError("the manifest cannot be read as JSON") from exc
        record = collect(manifest, root, requirements(args.policy))
        collector = {"schema_version": 1, "run_id": manifest["run_id"], "host_id": manifest["host_id"],
                     "commit": manifest["commit"], "brief": record}
        data = (json.dumps(collector, indent=2, sort_keys=True) + "\n").encode()
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
    except ManifestError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        # A missing root or an unreadable file is a refusal, never exit 1 (not observed).
        print(f"FAIL: {exc.strerror or 'operating system error'}: {exc.filename or 'a file'}", file=sys.stderr)
        return 2
    not_observed = sorted(item for item, value in record.items() if value["status"] != "observed")
    fragment = {
        "collector_artifact": args.artifact_id,
        "brief_observations": {item: {"status": value["status"], "observation": value["observation"]}
                               for item, value in record.items()},
        "artifacts": {args.artifact_id: {
            "issue": "S04-18", "scope": manifest["run_id"], "origin": LIVE_ORIGIN,
            "host_id": manifest["host_id"], "commit": manifest["commit"],
            "sha256": hashlib.sha256(data).hexdigest(), "path": output.name}},
    }
    print(json.dumps(fragment, indent=2, sort_keys=True))
    if not_observed:
        print(f"NOT OBSERVED: {', '.join(not_observed)} (the S04-15 gate will block this run)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
