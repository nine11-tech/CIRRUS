import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('validate', ROOT / 'scripts/checks/validate.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FoundationTests(unittest.TestCase):
    def test_preserved_contracts(self):
        self.assertEqual(module.validate(), [])

    def test_validation_excludes_local_experiment_artifacts_only(self):
        import tempfile
        import shutil
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / 'repo'
            shutil.copytree(ROOT, target, ignore=shutil.ignore_patterns(
                '.git', '.env', '__pycache__', '.local', '.venv'))
            for name in ('.local', '.venv'):
                cache = target / name
                cache.mkdir()
                (cache / 'third-party.md').write_text('[not project documentation](missing.txt)')
                (cache / 'third-party.sh').write_text('if broken shell')
            with patch.object(module, 'ROOT', target):
                self.assertEqual(module.validate(), [])
                (target / 'broken.md').write_text('[project documentation](missing.txt)')
                self.assertIn('broken.md: broken link missing.txt', module.validate())

    def test_bootstrap_preserves_existing_config(self):
        # Exercise a disposable checkout so developer secrets are never read or changed.
        import subprocess
        import tempfile
        import shutil
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / 'repo'
            shutil.copytree(ROOT, target, ignore=shutil.ignore_patterns(
                '.git', '.env', '__pycache__', '.local', '.venv'))
            subprocess.run(['bash', 'scripts/bootstrap/setup.sh'], cwd=target, check=True, stdout=subprocess.DEVNULL)
            config = target / '.env'
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            config.write_text('LOCAL_SENTINEL=true\n')
            subprocess.run(['bash', 'scripts/bootstrap/setup.sh'], cwd=target, check=True, stdout=subprocess.DEVNULL)
            self.assertEqual(config.read_text(), 'LOCAL_SENTINEL=true\n')
