"""Read-only candidate audit for Python 3.12+; see --help and the S01-07 report."""
import argparse
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import zipfile

MAX_BYTES = 8 * 1024 * 1024
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
CREDENTIAL_PATTERNS = (
    ("private-key", rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    ("github-token", rb"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,})\b"),
    ("aws-access-id", rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    ("service-token", rb"\b(?:xox[baprs]-[A-Za-z0-9-]{15,}|sk_live_[A-Za-z0-9]{16,})\b"),
    ("credential-url", rb"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"),
)
ASSIGNMENT = re.compile(
    rb"""(?im)^[ \t]*(?:export[ \t]+)?["']?[A-Za-z0-9_]*(?:password|passwd|secret|token|api_key|access_key)[A-Za-z0-9_]*["']?[ \t]*[:=][ \t]*["']?(?P<value>[^"'\s#,;]+)"""
)
PLACEHOLDER = re.compile(
    rb"(?:CHANGE[A-Z0-9_-]*|REPLACE[A-Z0-9_-]*|EXAMPLE[A-Z0-9_-]*|PLACEHOLDER|NOT_SET|"
    rb"<[^>]+>|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?)$", re.I
)
CREDENTIAL_PATHS = (
    ".env", ".env.*", "local.conf", "openrc*", "clouds.yaml", "secure.yaml",
    "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ed25519", "credentials",
)
ARTIFACT_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic",
    ".npy", ".npz", ".onnx", ".safetensors", ".pt", ".pth", ".h5", ".hdf5",
    ".pkl", ".pickle",
}
TEXT_SUFFIXES = {".md", ".txt", ".py", ".sh", ".html", ".yml", ".yaml"}
MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"\x93NUMPY")


class ScanError(Exception):
    """An incomplete scan, with a controlled message that never embeds Git stderr."""


def safe_path(path):
    """Redact selected credential shapes even when they occur in a filename."""
    data = os.fsencode(path)
    for _, pattern in CREDENTIAL_PATTERNS:
        data = re.sub(pattern, b"[REDACTED]", data)
    data = ASSIGNMENT.sub(lambda m: m.group(0)[:m.start("value") - m.start()] +
                          b"[REDACTED]", data)
    return os.fsdecode(data)


def inspect_document(data):
    """Inspect the sole allowed binary document without extracting or executing it."""
    categories = set()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if sum(m.file_size for m in members) > MAX_ARCHIVE_BYTES:
                raise ScanError("official document exceeds expanded-size limit")
            for member in members:
                name = member.filename.lower()
                if member.is_dir():
                    continue
                if member.file_size > MAX_BYTES:
                    raise ScanError("official document member exceeds size limit")
                if name.startswith(("word/media/", "word/embeddings/")):
                    categories.add("embedded-document-artifact")
                elif name.endswith((".xml", ".rels")):
                    categories.update(inspect_content(member.filename, archive.read(member)))
                else:
                    categories.add("unexpected-document-member")
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, NotImplementedError):
        raise ScanError("cannot inspect official document archive") from None
    return categories


def assignment_fingerprints(data):
    """Fingerprints of non-placeholder assignments (S01-11 allowlist key).

    A fingerprint is the first 16 hex digits of SHA-256 over the matched assignment text,
    so it changes whenever the name or the value changes and never contains the value.
    """
    return sorted({hashlib.sha256(m.group(0).strip()).hexdigest()[:16]
                   for m in ASSIGNMENT.finditer(data) if not PLACEHOLDER.fullmatch(m["value"])})


def inspect_content(path, data):
    """Return suspicious categories, never payloads; no finding confirms a real secret."""
    if not isinstance(data, bytes):
        raise ScanError("unsupported content input; bytes required")
    if len(data) > MAX_BYTES:
        raise ScanError("content exceeds per-file size limit")
    item = PurePosixPath(path)
    name, suffix = item.name.lower(), item.suffix.lower()
    categories = set()
    if name != ".env.example" and any(fnmatch.fnmatch(name, p) for p in CREDENTIAL_PATHS):
        categories.add("credential-artifact-path")
    if ".tfstate" in name or name.endswith((".tfvars", ".tfvars.json")) or ".terraform" in item.parts:
        categories.add("terraform-state-or-input-path")
    if suffix in ARTIFACT_SUFFIXES or (
        re.search(r"embedding|dataset|student[-_]photo", path, re.I)
        and suffix not in TEXT_SUFFIXES
    ):
        categories.add("biometric-or-model-artifact-path")
    for category, pattern in CREDENTIAL_PATTERNS:
        if re.search(pattern, data):
            categories.add("credential-" + category)
    for match in ASSIGNMENT.finditer(data):
        if not PLACEHOLDER.fullmatch(match["value"]):
            categories.add("credential-assignment-review")
    if data.startswith(MAGIC) or (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        categories.add("image-or-array-magic")
    if data.startswith(b"version https://git-lfs.github.com/spec/v1"):
        categories.add("uninspected-lfs-content")
    try:
        parsed = json.loads(data)
    except (ValueError, UnicodeError):
        parsed = None
    if isinstance(parsed, dict) and "terraform_version" in parsed and (
        "resources" in parsed or "serial" in parsed
    ):
        categories.add("terraform-state-content")
    try:
        binary = "\0" in data.decode("utf-8")
    except UnicodeError:
        binary = True
    if binary:
        if path == "docs/source/requirements.docx":
            categories.update(inspect_document(data))
        else:
            categories.add("unexpected-binary")
    elif path == "docs/source/requirements.docx":
        raise ScanError("official document is not a ZIP archive")
    return categories


class Repository:
    """Offline Git reader; no optional locks, filters, replacement objects or lazy fetch."""

    def __init__(self, path):
        self.root = Path(path).expanduser().resolve()
        self.env = {k: v for k, v in os.environ.items() if k not in {
            "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
        }}
        self.env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
        top = Path(os.fsdecode(self.run("rev-parse", "--show-toplevel")).strip()).resolve()
        if top != self.root:
            raise ScanError("--repo must select a repository root")
        if self.run("rev-parse", "--is-shallow-repository").strip() != b"false":
            raise ScanError("shallow history is unsupported; scan would be incomplete")

    def run(self, *args, data=None, allowed=(0,)):
        try:
            result = subprocess.run(
                ["git", "-c", "core.excludesFile=", "-c", "core.fsmonitor=false", *args], cwd=self.root,
                env=self.env, input=data, capture_output=True, check=False,
            )
        except OSError:
            raise ScanError("Git unavailable or repository inaccessible") from None
        if result.returncode not in allowed:
            raise ScanError("Git operation failed: " + args[0])
        return result.stdout

    def paths(self, *args):
        return [os.fsdecode(p) for p in self.run(*args).split(b"\0") if p]

    def tree(self, commit):
        entries = []
        for entry in self.run("ls-tree", "-r", "-z", commit).split(b"\0"):
            if not entry:
                continue
            try:
                meta, raw_path = entry.split(b"\t", 1)
                mode, kind, oid = meta.decode("ascii").split()
            except (ValueError, UnicodeError):
                raise ScanError("malformed Git tree response") from None
            if kind != "blob" or mode not in ("100644", "100755"):
                raise ScanError("unsupported Git tree entry: " + safe_path(os.fsdecode(raw_path)))
            entries.append((os.fsdecode(raw_path), oid))
        return entries

    def object(self, kind, oid):
        try:
            size = int(self.run("cat-file", "-s", oid))
        except ValueError:
            raise ScanError("malformed Git object size") from None
        if size < 0 or size > MAX_BYTES:
            raise ScanError("Git object has unsupported size")
        return self.run("cat-file", kind, oid)

    def working_file(self, path):
        target = self.root / path
        try:
            if Path(path).is_absolute() or ".." in Path(path).parts:
                raise ScanError("unsupported working-tree path")
            if not target.resolve().is_relative_to(self.root):
                raise ScanError("working-tree path escapes repository")
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise ScanError("unsupported working-tree entry: " + safe_path(path))
            if info.st_size > MAX_BYTES:
                raise ScanError("working-tree file exceeds size limit: " + safe_path(path))
            with target.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ScanError("working-tree file exceeds size limit: " + safe_path(path))
            return data
        except (OSError, RuntimeError):
            raise ScanError("cannot read working-tree file: " + safe_path(path)) from None


def scan_repository(path, *, include_untracked=False, history_ref="HEAD", all_refs=False):
    """Scan current tracked worktree contents and committed history as separate scopes."""
    repo = Repository(path)
    tracked = repo.paths("ls-files", "--cached", "-z")
    extra = repo.paths("ls-files", "--others", "--exclude-standard", "-z") if include_untracked else []
    working_paths = sorted(set(tracked + extra))
    if all_refs:
        commits = repo.run("rev-list", "--all").decode("ascii").splitlines()
    else:
        oid = repo.run("rev-parse", "--verify", "--end-of-options", history_ref + "^{commit}").strip()
        commits = repo.run("rev-list", oid.decode("ascii")).decode("ascii").splitlines()
    if not commits:
        raise ScanError("no reachable commits selected")
    entries = {entry for commit in commits for entry in repo.tree(commit)}
    findings = []

    def record(scope, path, categories, oid=None, data=None):
        if categories:
            finding = {"scope": scope, "path": safe_path(path), "categories": sorted(categories)}
            if oid:
                finding["object"] = oid
            if data is not None and "credential-assignment-review" in categories:
                finding["fingerprints"] = assignment_fingerprints(data)
            findings.append(finding)

    for path in working_paths:
        data = repo.working_file(path)
        record("working-tree", path, inspect_content(path, data), data=data)
    blobs = {}
    for path, oid in sorted(entries):
        if oid not in blobs:
            blobs[oid] = repo.object("blob", oid)
        record("history", path, inspect_content(path, blobs[oid]), oid, blobs[oid])
    for commit in commits:
        record("commit-metadata", commit, inspect_content("commit.txt", repo.object("commit", commit)))

    policy_paths = sorted(set(working_paths) | {p for p, _ in entries})
    ignored = repo.run("check-ignore", "--no-index", "-z", "--stdin",
                       data=b"\0".join(os.fsencode(p) for p in policy_paths) + b"\0",
                       allowed=(0, 1))
    for raw in ignored.split(b"\0"):
        if raw:
            record("current-ignore-policy", os.fsdecode(raw), {"tracked-or-selected-path-is-ignored"})
    return {
        "status": "FINDINGS" if findings else "PASS",
        "interpretation": "Suspicious candidates require human review; not confirmed sensitive material.",
        "working_tree": {"tracked_entries": len(set(tracked)),
                         "included_untracked_entries": len(set(extra)),
                         "scanned_entries": len(working_paths)},
        "history": {"selection": "all locally available refs" if all_refs else safe_path(history_ref),
                    "commits": len(commits), "path_versions": len(entries), "unique_blobs": len(blobs)},
        "findings": findings,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Offline candidate audit; Python 3.12+. Exit 0: no findings; 1: candidates; 2: incomplete scan."
    )
    parser.add_argument("--repo", type=Path, default=Path("."),
                        help="repository root (default: current directory)")
    parser.add_argument("--include-untracked", action="store_true",
                        help="also scan nonignored untracked files; ignored local files remain excluded")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--history-ref", default="HEAD", help="commit/ref ancestry to inspect (default: HEAD)")
    group.add_argument("--all-refs", action="store_true", help="inspect ancestry of all locally available refs")
    args = parser.parse_args(argv)
    try:
        if sys.version_info < (3, 12):
            raise ScanError("Python 3.12+ required")
        result = scan_repository(args.repo, include_untracked=args.include_untracked,
                                 history_ref=args.history_ref, all_refs=args.all_refs)
    except ScanError as error:
        result = {"status": "ERROR", "errors": [str(error)], "interpretation": "Scan incomplete; no PASS."}
    except (OSError, ValueError, UnicodeError, RecursionError):
        result = {"status": "ERROR", "errors": ["input could not be fully inspected"],
                  "interpretation": "Scan incomplete; no PASS."}
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return {"PASS": 0, "FINDINGS": 1, "ERROR": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
