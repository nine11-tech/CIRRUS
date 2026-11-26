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

    def test_validation_excludes_only_web_node_modules(self):
        import shutil
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            for name in ('roadmap.html', 'docs/sprints/backlog.json', '.env.example'):
                destination = target / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, destination)

            installed = target / 'apps/web/node_modules/vendor'
            installed.mkdir(parents=True)
            (installed / 'broken.md').write_text('[package documentation](missing.txt)')
            (installed / 'broken.sh').write_text('if broken shell')

            with patch.object(module, 'ROOT', target):
                self.assertEqual(module.validate(), [])
                expected_errors = []
                for location in ('apps/web/src', 'docs/node_modules'):
                    source = target / location
                    source.mkdir(parents=True)
                    (source / 'broken.md').write_text('[project documentation](missing.txt)')
                    (source / 'broken.sh').write_text('if broken shell')
                    expected_errors.extend([
                        f'{location}/broken.md: broken link missing.txt',
                        f'Invalid shell: {source / "broken.sh"}',
                    ])
                self.assertCountEqual(module.validate(), expected_errors)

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
