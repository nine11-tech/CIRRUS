"""Synthetic audit tests; fixtures stay in memory or disposable directories."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("clean_clone_audit", ROOT / "scripts/checks/audit_clean_clone.py")
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


class InspectionTests(unittest.TestCase):
    def test_fake_credential(self):
        payload = b"gh" + b"p_" + b"SYNTHETIC" * 5
        self.assertIn("credential-github-token", audit.inspect_content("fixture.txt", payload))

    def test_fake_private_header(self):
        payload = b"-----BEGIN " + b"PRIVATE KEY-----\nSYNTHETIC"
        self.assertIn("credential-private-key", audit.inspect_content("fixture.txt", payload))

    def test_fake_assignment(self):
        payload = b"export API_" + b"TOKEN=" + b"SYNTHETIC_NOT_VALID"
        self.assertIn("credential-assignment-review", audit.inspect_content("fixture.txt", payload))

    def test_state_filename(self):
        found = audit.inspect_content("fixture.tfstate.backup", b"synthetic marker")
        self.assertIn("terraform-state-or-input-path", found)

    def test_renamed_state_content(self):
        payload = json.dumps({"terraform_version": "synthetic", "resources": []}).encode()
        self.assertIn("terraform-state-content", audit.inspect_content("ordinary.json", payload))

    def test_synthetic_biometric_indicator(self):
        found = audit.inspect_content("fixtures/synthetic-face.jpg", b"plain marker; no image bytes")
        self.assertIn("biometric-or-model-artifact-path", found)

    def test_benign_text(self):
        self.assertEqual(audit.inspect_content("notes.txt", b"synthetic planning notes"), set())

    def test_placeholder_config(self):
        payload = (b"ADMIN_" + b"PASSWORD=CHANGE_ME\nSERVICE_" +
                   b"PASSWORD=$ADMIN_PASSWORD\nAPI_" + b"TOKEN=$" + b"{LOCAL_VALUE}\n")
        self.assertEqual(audit.inspect_content(".env.example", payload), set())

    def test_nonplaceholder_assignment_is_flagged(self):
        payload = b"PASSWORD=" + b"SYNTHETIC_ONLY"
        self.assertIn("credential-assignment-review", audit.inspect_content(".env.example", payload))

    def test_array_content_indicator(self):
        payload = bytes((147,)) + b"NUMPY" + b"synthetic marker"
        self.assertIn("image-or-array-magic", audit.inspect_content("ordinary.bin", payload))

    def test_unexpected_binary(self):
        self.assertIn("unexpected-binary", audit.inspect_content("ordinary.bin", bytes((0, 1, 2))))

    def test_official_document_archive(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("word/document.xml", "<document>synthetic brief</document>")
        self.assertEqual(audit.inspect_content("docs/source/requirements.docx", output.getvalue()), set())

    def test_document_embedded_artifact(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("word/media/synthetic.txt", "plain marker; no biometric data")
        found = audit.inspect_content("docs/source/requirements.docx", output.getvalue())
        self.assertIn("embedded-document-artifact", found)

    def test_malformed_document_fails(self):
        with self.assertRaises(audit.ScanError):
            audit.inspect_content("docs/source/requirements.docx", b"not a ZIP archive")

    def test_unsupported_input_fails(self):
        with self.assertRaises(audit.ScanError):
            audit.inspect_content("notes.txt", "bytes required")

    def test_oversized_input_fails(self):
        with self.assertRaises(audit.ScanError):
            audit.inspect_content("notes.txt", b"x" * (audit.MAX_BYTES + 1))

    def test_path_redaction(self):
        payload = "gh" + "p_" + "SYNTHETIC" * 5
        self.assertNotIn(payload, audit.safe_path("notes/" + payload))

    def test_lfs_pointer_is_not_silently_accepted(self):
        payload = b"version https://git-lfs.github.com/spec/v1\nsynthetic"
        self.assertIn("uninspected-lfs-content", audit.inspect_content("fixture.txt", payload))


class RepositoryTests(unittest.TestCase):
    def fixture_reader(self, *, historical_artifact=False, untracked_artifact=False, ignored=False):
        """Synthetic Git responses model deleted history without creating any commits."""
        reader = Mock()
        first, second, ordinary, state = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
        reader.paths.side_effect = lambda *args: (
            ["README.md"] if "--cached" in args else ["draft.txt"]
        )
        reader.working_file.side_effect = lambda path: (
            b"API_" + b"TOKEN=" + b"SYNTHETIC_ONLY"
            if path == "draft.txt" and untracked_artifact else b"ordinary synthetic text"
        )

        def command(*args, **kwargs):
            if args[0] == "rev-parse":
                return first.encode()
            if args[0] == "rev-list":
                return (first + "\n" + second + "\n").encode()
            if args[0] == "check-ignore":
                return b"README.md\0" if ignored else b""
            raise AssertionError("unexpected synthetic Git operation")
        reader.run.side_effect = command
        reader.tree.side_effect = lambda commit: (
            [("README.md", ordinary), ("removed.tfstate.backup", state)]
            if historical_artifact and commit == second else [("README.md", ordinary)]
        )
        reader.object.side_effect = lambda kind, oid: (
            json.dumps({"terraform_version": "synthetic", "resources": []}).encode()
            if kind == "blob" and oid == state else b"ordinary synthetic text"
        )
        return reader

    def invoke(self, args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = audit.main(args)
        return result, json.loads(output.getvalue())

    def test_removed_artifact_is_found_in_history(self):
        reader = self.fixture_reader(historical_artifact=True)
        with patch.object(audit, "Repository", return_value=reader):
            result = audit.scan_repository(Path("."))
        self.assertEqual(result["status"], "FINDINGS")
        self.assertEqual(result["history"]["commits"], 2)
        self.assertEqual(result["history"]["unique_blobs"], 2)
        self.assertTrue(any(f["scope"] == "history" and
                            f["path"] == "removed.tfstate.backup" for f in result["findings"]))

    def test_untracked_candidate_returns_one_without_payload(self):
        reader = self.fixture_reader(untracked_artifact=True)
        with patch.object(audit, "Repository", return_value=reader):
            code, result = self.invoke(["--include-untracked"])
        self.assertEqual(code, 1)
        self.assertEqual(result["working_tree"]["included_untracked_entries"], 1)
        self.assertTrue(any(f["scope"] == "working-tree" for f in result["findings"]))
        self.assertNotIn("SYNTHETIC_ONLY", json.dumps(result))

    def test_benign_repository_returns_zero(self):
        with patch.object(audit, "Repository", return_value=self.fixture_reader()):
            code, result = self.invoke([])
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "PASS")

    def test_ignore_policy_finding_returns_one(self):
        with patch.object(audit, "Repository", return_value=self.fixture_reader(ignored=True)):
            code, result = self.invoke([])
        self.assertEqual(code, 1)
        self.assertTrue(any("tracked-or-selected-path-is-ignored" in f["categories"]
                            for f in result["findings"]))

    def test_git_failure_never_prints_stderr(self):
        result = subprocess.CompletedProcess(["git"], 128, b"", b"SYNTHETIC_STDERR_NOT_FOR_OUTPUT")
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(audit.subprocess, "run", return_value=result):
                code, report = self.invoke(["--repo", folder])
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "ERROR")
        self.assertNotIn("SYNTHETIC_STDERR_NOT_FOR_OUTPUT", json.dumps(report))

    def test_unavailable_repository_returns_two(self):
        with tempfile.TemporaryDirectory() as folder:
            code, result = self.invoke(["--repo", str(Path(folder) / "missing")])
        self.assertEqual(code, 2)
        self.assertEqual(result["status"], "ERROR")

    def test_unavailable_git_returns_two(self):
        with patch.object(audit.subprocess, "run", side_effect=FileNotFoundError):
            code, result = self.invoke([])
        self.assertEqual(code, 2)
        self.assertEqual(result["status"], "ERROR")

    def test_shallow_history_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            replies = [
                subprocess.CompletedProcess(["git"], 0, str(Path(folder).resolve()).encode(), b""),
                subprocess.CompletedProcess(["git"], 0, b"true\n", b""),
            ]
            with patch.object(audit.subprocess, "run", side_effect=replies):
                code, result = self.invoke(["--repo", folder])
        self.assertEqual(code, 2)
        self.assertIn("shallow", result["errors"][0])

    def test_missing_tracked_file_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            reader = audit.Repository.__new__(audit.Repository)
            reader.root = Path(folder)
            with self.assertRaises(audit.ScanError):
                reader.working_file("missing.txt")

    def test_unreadable_blob_is_not_skipped(self):
        reader = self.fixture_reader()
        reader.object.side_effect = audit.ScanError("Git operation failed: cat-file")
        with patch.object(audit, "Repository", return_value=reader):
            code, result = self.invoke([])
        self.assertEqual(code, 2)
        self.assertEqual(result["status"], "ERROR")

    def test_parent_symlink_cannot_read_outside_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            (base / "repo").mkdir()
            (base / "outside").mkdir()
            (base / "outside/notes.txt").write_text("synthetic text")
            (base / "repo/linked").symlink_to(base / "outside", target_is_directory=True)
            reader = audit.Repository.__new__(audit.Repository)
            reader.root = base / "repo"
            with self.assertRaises(audit.ScanError):
                reader.working_file("linked/notes.txt")

    def test_parent_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            reader = audit.Repository.__new__(audit.Repository)
            reader.root = Path(folder).resolve()
            with self.assertRaises(audit.ScanError):
                reader.working_file("../outside.txt")

    def test_invalid_object_size_fails(self):
        reader = audit.Repository.__new__(audit.Repository)
        reader.run = Mock(return_value=b"-1")
        with self.assertRaises(audit.ScanError):
            reader.object("blob", "a" * 40)

    def test_gitlink_is_not_silently_skipped(self):
        reader = audit.Repository.__new__(audit.Repository)
        reader.run = Mock(return_value=b"160000 commit " + b"a" * 40 + b"\tfixture\0")
        with self.assertRaises(audit.ScanError):
            reader.tree("b" * 40)

    def test_malformed_tree_is_not_skipped(self):
        reader = audit.Repository.__new__(audit.Repository)
        reader.run = Mock(return_value=b"malformed-tree\0")
        with self.assertRaises(audit.ScanError):
            reader.tree("a" * 40)


if __name__ == "__main__":
    unittest.main()
