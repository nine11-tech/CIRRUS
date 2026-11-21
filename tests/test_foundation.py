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

    def test_bootstrap_preserves_existing_config(self):
        # Exercise a disposable checkout so developer secrets are never read or changed.
        import subprocess
        import tempfile
        import shutil
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / 'repo'
            shutil.copytree(ROOT, target, ignore=shutil.ignore_patterns('.git', '.env', '__pycache__', '.venv', '.local'))
            subprocess.run(['bash', 'scripts/bootstrap/setup.sh'], cwd=target, check=True, stdout=subprocess.DEVNULL)
            config = target / '.env'
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            config.write_text('LOCAL_SENTINEL=true\n')
            subprocess.run(['bash', 'scripts/bootstrap/setup.sh'], cwd=target, check=True, stdout=subprocess.DEVNULL)
            self.assertEqual(config.read_text(), 'LOCAL_SENTINEL=true\n')
