"""S03 release images of the five services: the recipe rules and the image checks, offline.

`make service-images` builds the images and runs the image checks against them. These tests use
copies of the recipes and of the code they ship, and synthetic image reports; no Docker.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('service_images', ROOT / 'scripts/checks/service_images.py')
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)

REVISION = '0123456789abcdef0123456789abcdef01234567'
COPIED = ('infrastructure/versions.toml', 'infrastructure/docker', 'infrastructure/swift', 'infrastructure/kafka',
          'services', 'scripts/checks', 'scripts/kafka', 'contracts', 'tests/contracts/requirements.lock',
          'tests/kafka/requirements.lock', 'database')


class Recipes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp())
        for rel in COPIED:
            source, target = ROOT / rel, cls.base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'node_modules'))
            else:
                shutil.copy2(source, target)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base)

    def copy(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        shutil.copytree(self.base, root, dirs_exist_ok=True)
        return root

    def edit(self, root, rel, old, new, count=1):
        path = root / rel
        text = path.read_text(encoding='utf-8')
        self.assertIn(old, text, f'{rel}: test fixture out of date')
        path.write_text(text.replace(old, new, count), encoding='utf-8')

    def rejected(self, root, service, needle):
        problems = images.config_problems(root, service)
        self.assertTrue(any(needle in p for p in problems), problems)

    def dockerfile(self, service):
        return f'infrastructure/docker/{service}/Dockerfile'

    def ignore(self, service):
        return f'infrastructure/docker/{service}/Dockerfile.dockerignore'

    def test_the_repository_recipes_pass(self):
        self.assertEqual(images.config_problems(ROOT), [])

    def test_every_service_has_a_recipe_and_a_manifest_entry(self):
        manifest = (ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8')
        for service in images.SERVICES:
            self.assertTrue((ROOT / self.dockerfile(service)).is_file(), service)
            self.assertIn(f'[images.cirrus-{service}]', manifest)

    def test_stop_signal_rule(self):
        root = self.copy()
        self.edit(root, self.dockerfile('recognition'), 'STOPSIGNAL SIGINT\n', '')
        self.rejected(root, 'recognition', 'STOPSIGNAL must be SIGINT')
        self.edit(root, self.dockerfile('notifications'), 'STOPSIGNAL SIGINT', 'STOPSIGNAL SIGTERM')
        self.rejected(root, 'notifications', 'STOPSIGNAL must be SIGINT')
        self.edit(root, self.dockerfile('auth'), 'USER 10001:10001\n', 'USER 10001:10001\nSTOPSIGNAL SIGINT\n')
        self.rejected(root, 'auth', 'STOPSIGNAL must be absent')

    def test_a_base_not_pinned_in_the_manifest_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'python:3.12.16-slim-trixie@sha256:', 'python:3.12-slim@sha256:', 2)
        self.rejected(root, 'auth', 'stages must be')

    def test_a_package_manager_or_download_fails(self):
        for line in ('RUN apt-get update && apt-get install -y libpq5', 'RUN curl -fsSL https://example.invalid/x'):
            root = self.copy()
            self.edit(root, self.dockerfile('students'), 'WORKDIR /opt/cirrus', f'{line}\nWORKDIR /opt/cirrus')
            self.rejected(root, 'students', 'no package manager')

    def test_add_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'WORKDIR /opt/cirrus', 'ADD https://example.invalid/x /x\nWORKDIR /opt/cirrus')
        self.rejected(root, 'auth', 'no ADD')

    def test_pip_outside_the_deps_stage_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'WORKDIR /opt/cirrus', 'RUN python3 -m pip install x\nWORKDIR /opt/cirrus')
        self.rejected(root, 'auth', 'pip runs only in the deps stage')

    def test_pip_without_the_lock_flags_fails(self):
        flags = 'pip install --require-hashes --no-deps --only-binary=:all:'
        for flag in ('--require-hashes', '--no-deps', '--only-binary=:all:'):
            root = self.copy()
            self.edit(root, self.dockerfile('notifications'), flags, flags.replace(f' {flag}', ''))
            self.rejected(root, 'notifications', f'pip install needs {flag}')

    def test_a_lock_left_out_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('notifications'), ' -r /locks/kafka.lock', '')
        self.rejected(root, 'notifications', 'pip install must read exactly')

    def test_an_unlisted_requirement_file_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'COPY tests/contracts/requirements.lock /locks/contracts.lock',
                  'COPY tests/contracts/requirements.lock /locks/contracts.lock\n'
                  'COPY tests/kafka/requirements.lock /locks/kafka.lock')
        self.rejected(root, 'auth', 'must COPY exactly the locks')

    def test_no_pip_check_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'python3 -m pip check', 'true')
        self.rejected(root, 'auth', 'pip check')

    def test_the_libpq_stage_must_copy_every_library(self):
        root = self.copy()
        self.edit(root, self.dockerfile('students'), ' libsasl2.so.2', '')
        self.rejected(root, 'students', 'one RUN that copies exactly')

    def test_no_ldconfig_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('recognition'), 'RUN ldconfig && rm -f /var/cache/ldconfig/aux-cache \\\n    && rm',
                  'RUN rm')
        self.rejected(root, 'recognition', 'RUN ldconfig')

    def test_python_environment_settings_are_required(self):
        for setting in ('PYTHONUNBUFFERED=1', 'PYTHONDONTWRITEBYTECODE=1'):
            root = self.copy()
            path = root / self.dockerfile('auth')
            text = path.read_text(encoding='utf-8')
            final = text.rindex('FROM ')
            path.write_text(text[:final] + text[final:].replace(setting, 'CIRRUS_UNUSED=1'), encoding='utf-8')
            self.rejected(root, 'auth', f'set ENV {setting}')

    def test_root_or_another_user_fails(self):
        for user in ('USER root', 'USER 1000:1000', 'USER 10001'):
            root = self.copy()
            self.edit(root, self.dockerfile('attendance'), 'USER 10001:10001', user)
            self.rejected(root, 'attendance', 'must run as USER 10001:10001')

    def test_another_command_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('recognition'), '"services.recognition.consumer"', '"services.recognition"')
        self.rejected(root, 'recognition', 'must end with CMD')

    def test_an_entrypoint_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'CMD [', 'ENTRYPOINT ["python3"]\nCMD [')
        self.rejected(root, 'auth', 'no ENTRYPOINT')

    def test_the_port_must_match_the_chart(self):
        root = self.copy()
        self.edit(root, self.dockerfile('students'), 'EXPOSE 8080', 'EXPOSE 8000')
        self.rejected(root, 'students', 'EXPOSE must be 8080')
        root = self.copy()
        self.edit(root, self.dockerfile('notifications'), 'CMD [', 'EXPOSE 8080\nCMD [')
        self.rejected(root, 'notifications', 'EXPOSE must be absent')

    def test_copy_without_read_only_modes_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'COPY --chmod=u=rwX,go=rX services/auth/', 'COPY services/auth/')
        self.rejected(root, 'auth', 'must be COPY --chmod=u=rwX,go=rX')

    def test_copy_must_keep_the_repository_layout(self):
        root = self.copy()
        self.edit(root, self.dockerfile('auth'), 'services/auth/ services/auth/', 'services/auth/ auth/')
        self.rejected(root, 'auth', 'must keep the repository layout')

    def test_a_sent_file_that_is_not_copied_fails(self):
        root = self.copy()
        self.edit(root, self.dockerfile('notifications'), 'scripts/kafka/events.py scripts/kafka/retry.py scripts/kafka/',
                  'scripts/kafka/events.py scripts/kafka/')
        self.rejected(root, 'notifications', 'scripts/kafka/retry.py is sent but not copied')

    def test_a_needed_module_that_is_not_sent_fails(self):
        root = self.copy()
        self.edit(root, self.ignore('auth'), '!services/startup.py\n', '')
        self.rejected(root, 'auth', 'services/startup.py is imported or read by the image but not sent')

    def test_a_file_the_image_does_not_need_fails(self):
        root = self.copy()
        self.edit(root, self.ignore('notifications'), '!services/libpq_env.py',
                  '!services/libpq_env.py\n!services/notifications/broker_check.py')
        self.rejected(root, 'notifications', 'broker_check.py is sent but the image does not need it')

    def test_a_new_function_local_import_must_be_sent(self):
        root = self.copy()
        self.edit(root, 'services/auth/http.py', '\n\ndef ', '\n\ndef _late():\n    from services import libpq_env\n'
                  '    return libpq_env\n\n\ndef ')
        self.rejected(root, 'auth', 'services/libpq_env.py is imported or read by the image but not sent')

    def test_a_context_that_is_not_an_allow_list_fails(self):
        root = self.copy()
        self.edit(root, self.ignore('auth'), '\n*\n', '\n.git\n')
        self.rejected(root, 'auth', 'must start with "*"')

    def test_model_weights_or_secrets_are_never_sent(self):
        for name in ('services/recognition/experiments/face.onnx', 'services/recognition/.env', 'contracts/kafka/v1/x.pem'):
            root = self.copy()
            (root / name).write_bytes(b'synthetic')
            self.edit(root, self.ignore('recognition'), '**/__pycache__', f'!{name}\n**/__pycache__')
            self.rejected(root, 'recognition', f'{name} must never be in an image')


class MigrationsRecipe(unittest.TestCase):
    """The chart's Job image (--also migrations): pinned bases, no install, the Jobs' files only."""

    # The copies and edits of Recipes, without running its tests a second time.
    setUpClass = classmethod(Recipes.setUpClass.__func__)
    tearDownClass = classmethod(Recipes.tearDownClass.__func__)
    copy, edit = Recipes.copy, Recipes.edit

    DOCKERFILE = 'infrastructure/docker/migrations/Dockerfile'
    IGNORE = 'infrastructure/docker/migrations/Dockerfile.dockerignore'

    def migrations_rejected(self, root, needle):
        problems = images.migrations_config_problems(root)
        self.assertTrue(any(needle in p for p in problems), problems)

    def test_the_repository_recipe_passes(self):
        self.assertEqual(images.migrations_config_problems(ROOT), [])
        self.assertEqual(images.migrations_config_problems(self.copy()), [])

    def test_the_image_holds_exactly_what_the_jobs_run(self):
        files = images.migrations_needed(ROOT)
        self.assertIn('database/migrate.py', files)
        self.assertIn('database/roles/students_api.sql', files)
        self.assertFalse([f for f in files if f.startswith('database/rollback/') or f == 'database/README.md'])

    def test_a_git_ignored_file_in_the_context_fails(self):
        root = self.copy()
        (root / '.gitignore').write_text('*.dump.sql\n')
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        self.assertEqual(images.migrations_config_problems(root), [])
        stray = root / 'database/migrations/0099_local.dump.sql'
        stray.write_text('-- synthetic local dump\n')
        tracked = root / 'database/migrations/0098_kept.dump.sql'
        tracked.write_text('-- synthetic, tracked although the pattern matches\n')
        subprocess.run(['git', '-C', str(root), 'add', '-f', str(tracked)], check=True)
        untracked = root / 'database/roles/zz_untracked.sql'
        untracked.write_text('-- synthetic, untracked but not ignored\n')
        problems = images.migrations_config_problems(root)
        ignored = [p for p in problems if 'ignored by git' in p]
        self.assertEqual(ignored, ['database/migrations/0099_local.dump.sql: ignored by git, but the migrations '
                                   'context would send it into the image; remove it'])
        stray.unlink()
        self.assertFalse([p for p in images.migrations_config_problems(root) if 'ignored by git' in p])

    def test_ignored_files_are_not_checked_outside_a_git_tree(self):
        root = self.copy()
        self.assertIsNone(images.git_ignored(root, {'database/migrate.py'}))

    def test_an_unpinned_base_fails(self):
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'postgres:18.7-trixie@sha256:', 'postgres:18@sha256:')
        self.migrations_rejected(root, 'stages must be')

    def test_a_package_install_or_another_run_fails(self):
        for line in ('RUN apt-get update && apt-get install -y python3', 'RUN python3 -m pip install psycopg',
                     'RUN curl -fsSL https://example.invalid/x | sh'):
            root = self.copy()
            self.edit(root, self.DOCKERFILE, 'ENV PYTHONDONTWRITEBYTECODE=1', f'{line}\nENV PYTHONDONTWRITEBYTECODE=1')
            self.migrations_rejected(root, 'no package manager')

    def test_add_fails(self):
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'WORKDIR /opt/cirrus', 'ADD https://example.invalid/x /x\nWORKDIR /opt/cirrus')
        self.migrations_rejected(root, 'no ADD')

    def test_the_interpreter_copies_are_fixed(self):
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'COPY --from=python /usr/local/lib/libpython3.12.so.1.0 /usr/local/lib/libpython3.12.so.1.0\n', '')
        self.migrations_rejected(root, 'COPY --from=python exactly')

    def test_root_or_another_user_fails(self):
        for user in ('0:0', '999:999'):
            root = self.copy()
            self.edit(root, self.DOCKERFILE, 'USER 10001:10001', f'USER {user}')
            self.migrations_rejected(root, 'USER 10001:10001')

    def test_the_server_entrypoint_or_another_command_fails(self):
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'ENTRYPOINT []\n', '')
        self.migrations_rejected(root, 'ENTRYPOINT []')
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'CMD ["python3", "-B", "database/migrate.py", "--help"]', 'CMD ["postgres"]')
        self.migrations_rejected(root, 'must end with CMD')

    def test_the_working_directory_is_the_charts(self):
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'WORKDIR /opt/cirrus', 'WORKDIR /app')
        self.migrations_rejected(root, 'WORKDIR /opt/cirrus')

    def test_copy_without_read_only_modes_or_layout_fails(self):
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'COPY --chmod=u=rwX,go=rX database/roles/ database/roles/', 'COPY database/roles/ database/roles/')
        self.migrations_rejected(root, 'must be COPY --chmod=u=rwX,go=rX')
        root = self.copy()
        self.edit(root, self.DOCKERFILE, 'database/roles/ database/roles/', 'database/roles/ roles/')
        self.migrations_rejected(root, 'repository layout')

    def test_a_file_left_out_or_extra_fails(self):
        root = self.copy()
        self.edit(root, self.IGNORE, '!database/roles.py\n', '')
        self.migrations_rejected(root, 'database/roles.py is run by the Jobs but not sent')
        root = self.copy()
        self.edit(root, self.IGNORE, '!database/roles/\n', '!database/roles/\n!database/README.md\n')
        self.migrations_rejected(root, 'database/README.md is sent but the Jobs do not need it')

    def test_a_context_that_is_not_an_allow_list_fails(self):
        root = self.copy()
        self.edit(root, self.IGNORE, '*\n!database/migrate.py', '!database/migrate.py')
        self.migrations_rejected(root, 'must start with "*"')

    def test_validate_checks_the_migrations_recipe(self):
        output = subprocess.run(['python3', '-B', 'scripts/checks/service_images.py', '--config'], cwd=ROOT,
                                capture_output=True, text=True, check=False).stdout
        self.assertIn('migrations recipes', output)


class MigrationsImage(unittest.TestCase):
    INFO = {'Config': {'User': '10001:10001', 'Cmd': ['python3', '-B', 'database/migrate.py', '--help'],
                       'Entrypoint': None, 'WorkingDir': '/opt/cirrus',
                       'Env': ['PYTHONDONTWRITEBYTECODE=1', 'PYTHONUNBUFFERED=1'],
                       'Labels': {images.REVISION_LABEL: REVISION}}}
    FILES = {'database/migrate.py', 'database/roles.py', 'database/roles/students_api.sql'}

    def report(self, **changes):
        report = {'uid': ['10001'], 'gid': ['10001'], 'tool': ['sh', 'rm', 'cat', 'psql', 'python3'],
                  'psql': ['psql (PostgreSQL) 18.3 (Debian 18.3-1.pgdg13+1)'], 'python': ['3.12'],
                  'file': sorted(self.FILES)}
        report.update(changes)
        return report

    def test_a_good_image_passes(self):
        self.assertEqual(images.migrations_image_problems(self.INFO, self.report(), self.FILES), [])

    def test_each_failure_is_named(self):
        cases = (({'uid': ['0']}, 'runs as uid'), ({'tool': ['sh', 'python3']}, 'missing cat, psql, rm'),
                 ({'psql': ['psql (PostgreSQL) 17.6']}, 'expected major 18'), ({'python': ['3.13']}, 'python'),
                 ({'file': ['database/migrate.py', 'database/roles.py']}, 'students_api.sql is missing'),
                 ({'file': sorted(self.FILES | {'database/README.md'})}, 'README.md is not from the recipe'),
                 ({'writable': ['/opt/cirrus/database']}, 'writable'))
        for change, needle in cases:
            problems = images.migrations_image_problems(self.INFO, self.report(**change), self.FILES)
            self.assertTrue(any(needle in p for p in problems), (change, problems))
        for config, needle in (({'User': '0'}, 'image user'), ({'Entrypoint': ['docker-entrypoint.sh']}, 'image command'),
                               ({'WorkingDir': '/'}, 'working directory'), ({'Env': []}, 'lacks PYTHONUNBUFFERED=1')):
            info = {'Config': {**self.INFO['Config'], **config}}
            problems = images.migrations_image_problems(info, self.report(), self.FILES)
            self.assertTrue(any(needle in p for p in problems), (config, problems))

    def test_the_revision_label(self):
        self.assertEqual(images.migrations_image_problems(self.INFO, self.report(), self.FILES, REVISION), [])
        for labels, revision, needle in ((None, None, 'no org.opencontainers.image.revision label'),
                                         ({images.REVISION_LABEL: 'f' * 40}, REVISION, 'expected')):
            info = {'Config': {**self.INFO['Config'], 'Labels': labels}}
            problems = images.migrations_image_problems(info, self.report(), self.FILES, revision)
            self.assertTrue(any(needle in p for p in problems), (labels, problems))

    def test_the_probe_prints_one_key_per_line(self):
        # The real probe, run by sh with stand-ins for the image's tools: each key on its own line,
        # so the uid and gid parse as numbers (the first build printed them on one line).
        bin_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, bin_dir)
        app = bin_dir / 'opt'
        (app / 'database').mkdir(parents=True)
        (app / 'database' / 'migrate.py').write_text('')
        for name, out in (('id', 'echo 10001'), ('psql', 'echo "psql (PostgreSQL) 18.7"'), ('python3', 'echo 3.12')):
            tool = bin_dir / name
            tool.write_text(f'#!/bin/sh\n{out}\n')
            tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        probe = images.MIGRATIONS_PROBE.replace('/opt/cirrus', str(app))
        result = subprocess.run(['sh', '-c', probe], capture_output=True, text=True, check=False,
                                env={'PATH': f'{bin_dir}:{os.environ.get("PATH", "/usr/bin:/bin")}'})
        report = images.key_values(result.stdout)
        self.assertEqual((report.get('uid'), report.get('gid')), (['10001'], ['10001']), result.stdout)
        self.assertEqual(report.get('file'), ['database/migrate.py'])
        self.assertEqual(report.get('python'), ['3.12'])

    def test_the_probe_report_is_parsed(self):
        self.assertEqual(images.key_values('uid=10001\nfile=a\nfile=b\nnoise\n'),
                         {'uid': ['10001'], 'file': ['a', 'b']})

    def test_job_env_keeps_no_secret_reference(self):
        container = {'env': [{'name': 'PGHOST', 'value': 'cirrus-postgres'}, {'name': 'PGPORT', 'value': '5432'},
                             {'name': 'PGPASSWORD', 'valueFrom': {'secretKeyRef': {'name': 'x', 'key': 'y'}}}]}
        self.assertEqual(images.plain_env(container, '127.0.0.1'),
                         ['-e', 'PGHOST=127.0.0.1', '-e', 'PGPORT=5432'])


class Context(unittest.TestCase):
    def sent(self, text, paths):
        patterns = images.ignore_patterns(text)
        return {p for p in paths if images.is_sent(p, patterns)}

    def test_allow_list_semantics(self):
        paths = ['a/x.py', 'a/b/y.py', 'a/README.md', 'a/__pycache__/x.cpython-312.pyc', 'z.py', 'a/x.pyc']
        self.assertEqual(self.sent('*\n!a/*.py\n**/__pycache__\n**/*.py[co]\n', paths), {'a/x.py'})
        self.assertEqual(self.sent('*\n!a/**\n**/__pycache__\n', paths), {'a/x.py', 'a/b/y.py', 'a/README.md', 'a/x.pyc'})

    def test_walking_only_the_allowed_folders_misses_nothing(self):
        text = (ROOT / 'infrastructure/docker/recognition/Dockerfile.dockerignore').read_text(encoding='utf-8')
        patterns = images.ignore_patterns(text)
        everything = {rel for rel in images.tree(ROOT) if images.is_sent(rel, patterns)}
        self.assertEqual(images.sent_files(ROOT, 'recognition'), everything)
        self.assertEqual(images.walk_roots(images.ignore_patterns('.git\n!x/y.py\n')), {''})

    def test_the_last_matching_pattern_decides(self):
        self.assertEqual(self.sent('*\n!a/*.py\na/x.py\n', ['a/x.py', 'a/y.py']), {'a/y.py'})
        self.assertEqual(self.sent('a\n!a/x.py\n', ['a/x.py', 'a/y.py', 'b']), {'a/x.py', 'b'})


class Closure(unittest.TestCase):
    def files(self, service):
        return images.closure(ROOT, service)[0]

    def test_bare_imports_from_a_folder_put_on_sys_path(self):
        # handlers.py puts scripts/kafka on sys.path and imports `events` and `retry`.
        files = self.files('notifications')
        for rel in ('scripts/kafka/events.py', 'scripts/kafka/retry.py', 'scripts/checks/contracts.py',
                    'infrastructure/kafka/topics.json', 'contracts/common/v1.json'):
            self.assertIn(rel, files)
        self.assertNotIn('services/notifications/broker_check.py', files)

    def test_the_model_lock_ships_but_no_weights(self):
        files = self.files('recognition')
        self.assertIn('services/recognition/experiments/feasibility.py', files)
        self.assertIn('services/recognition/experiments/models.lock.json', files)
        self.assertFalse([f for f in files if images.FORBIDDEN.search(f)])

    def test_attendance_decodes_photos_with_the_recognition_policy(self):
        self.assertIn('services/recognition/image_policy.py', self.files('attendance'))
        self.assertIn('cv2', images.third_party(ROOT, 'attendance'))

    def test_third_party_packages(self):
        self.assertEqual(images.third_party(ROOT, 'auth'), ['jsonschema', 'referencing'])
        self.assertIn('psycopg', images.third_party(ROOT, 'students'))
        self.assertTrue({'cv2', 'numpy', 'psycopg', 'confluent_kafka'} <= set(images.third_party(ROOT, 'recognition')))

    def test_every_third_party_package_is_in_the_locks(self):
        names = {'cv2': 'opencv-python-headless', 'confluent_kafka': 'confluent-kafka'}
        for service in images.SERVICES:
            pins = {p.split('==')[0] for p in images.lock_pins(ROOT, service)}
            for module in images.third_party(ROOT, service):
                self.assertIn(names.get(module, module), pins, f'{service}: {module}')


class Commands(unittest.TestCase):
    """The images' commands are the ones the chart runs."""

    def chart_command(self, service):
        values = (ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml').read_text(encoding='utf-8')
        block = re.search(rf'^  {re.escape(service)}:\n((?:    .*\n|\s*\n)+)', values, re.M)
        found = re.search(r'^    command: (\[.*\])$', block[1], re.M) if block else None
        return json.loads(found[1]) if found else None

    def test_notifications_runs_the_chart_command_by_default(self):
        self.assertEqual(images.SERVICES['notifications']['cmd'], self.chart_command('notifications'))

    def test_the_read_api_command_is_checked_on_the_recognition_image(self):
        self.assertIn(tuple(self.chart_command('recognition-api')), images.SERVICES['recognition']['refusals'])
        self.assertIsNone(self.chart_command('recognition'))
        self.assertEqual(images.SERVICES['recognition']['cmd'][-1], 'services.recognition.consumer')

    def test_commands_name_real_modules(self):
        for service, spec_ in images.SERVICES.items():
            for command in [spec_['cmd'], *[list(c) for c in spec_['refusals'] if c]]:
                module = command[command.index('-m') + 1]
                self.assertIsNotNone(images.module_file(ROOT, module + '.__main__') or images.module_file(ROOT, module),
                                     f'{service}: {module}')


class ImageChecks(unittest.TestCase):
    def info(self, service, **config):
        spec_ = images.SERVICES[service]
        base = {'User': '10001:10001', 'Cmd': spec_['cmd'], 'Entrypoint': None, 'WorkingDir': '/opt/cirrus',
                'Env': ['PATH=/usr/local/bin:/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE=1', 'PYTHONUNBUFFERED=1'],
                'ExposedPorts': {f'{spec_["port"]}/tcp': {}} if spec_['port'] else None,
                'StopSignal': spec_['stopsignal'], 'Labels': {images.REVISION_LABEL: REVISION}}
        return {'Config': {**base, **config}}

    def test_stop_signal(self):
        # Attendance, Notifications and Recognition stop on SIGINT as PID 1 (#208); Auth and Students on SIGTERM.
        self.assertEqual({s for s, spec_ in images.SERVICES.items() if spec_['stopsignal']},
                         {'attendance', 'notifications', 'recognition'})
        for service in ('attendance', 'notifications', 'recognition'):
            for signal in (None, 'SIGTERM', 'SIGQUIT'):
                problems = images.image_config_problems(self.info(service, StopSignal=signal), service)
                self.assertTrue(any('stop signal' in p for p in problems), (service, signal))
        for signal in (None, '', 'SIGTERM'):
            self.assertEqual(images.image_config_problems(self.info('auth', StopSignal=signal), 'auth'), [])
        self.assertTrue(images.image_config_problems(self.info('students', StopSignal='SIGINT'), 'students'))

    def test_stop_result(self):
        self.assertEqual(images.stop_problems('x', 0.4, 0, True), [])
        self.assertEqual(images.stop_problems('x', 1.2, 130, True), [])
        for seconds, code, running, needle in ((10.3, 137, True, 'killed'), (2.0, 137, True, 'killed'),
                                               (10.0, 0, True, 'killed'), (0.5, 1, True, 'expected 0 or 130'),
                                               (0.5, 0, False, 'not running')):
            problems = images.stop_problems('x', seconds, code, running)
            self.assertTrue(any(needle in p for p in problems), (seconds, code, running, problems))

    def test_stop_cases_use_the_fakes_and_real_commands(self):
        fakes = (ROOT / 'scripts/checks/service_stop_fakes.py').read_text(encoding='utf-8')
        for service, spec_ in images.SERVICES.items():
            for label, case in spec_['stops'].items():
                command = ' '.join(case.get('command') or spec_['cmd'])
                self.assertRegex(command, r'python3 -B -m services\.' + service, (service, label))
                for value in list(case.get('env', {}).values()) + (case.get('command') or []):
                    if 'service_stop_fakes:' in value:
                        self.assertIn(f'def {value.split(":")[1]}(', fakes, (service, label))
        self.assertEqual(set(images.SERVICES['recognition']['stops']), {'worker', 'read-api'})
        self.assertEqual(set(images.SERVICES['attendance']['stops']), {'http', 'finalizer'})

    def test_notifications_is_stopped_only_once_its_consumers_run(self):
        # A fixed wait is not readiness: under a busy builder the stop landed in the imports (#208).
        pattern = images.SERVICES['notifications']['stops']['consumer']['ready_log']
        line = ('%3|1798332394.811|FAIL|rdkafka#consumer-2| [thrd:127.0.0.1:9/bootstrap]: 127.0.0.1:9/bootstrap: '
                'Connect to ipv4#127.0.0.1:9 failed: Connection refused')
        self.assertRegex(line, pattern)
        for early in ('', 'Traceback (most recent call last):', '%3|1|FAIL|rdkafka#producer-1| 127.0.0.1:9'):
            self.assertNotRegex(early, pattern)

    def test_image_configuration(self):
        for service in images.SERVICES:
            self.assertEqual(images.image_config_problems(self.info(service), service), [], service)
            self.assertEqual(images.image_config_problems(self.info(service), service, REVISION), [], service)
        bad = [({'User': ''}, 'image user'), ({'User': '0:0'}, 'image user'), ({'Cmd': ['sh']}, 'image command'),
               ({'Entrypoint': ['python3']}, 'image command'), ({'WorkingDir': '/'}, 'working directory'),
               ({'Env': ['PYTHONUNBUFFERED=1']}, 'lacks PYTHONDONTWRITEBYTECODE=1'), ({'ExposedPorts': None}, 'exposes')]
        for change, needle in bad:
            problems = images.image_config_problems(self.info('students', **change), 'students')
            self.assertTrue(any(needle in p for p in problems), (change, problems))

    def test_the_revision_label(self):
        """scripts/release/release.py refuses an image whose label is missing or names another commit."""
        other = 'f' * 40
        bad = [({'Labels': None}, None, 'no org.opencontainers.image.revision label'),
               ({'Labels': {}}, None, 'no org.opencontainers.image.revision label'),
               ({'Labels': {'org.opencontainers.image.source': 'x'}}, None, 'no org.opencontainers.image.revision'),
               ({'Labels': {images.REVISION_LABEL: ''}}, None, 'no org.opencontainers.image.revision label'),
               ({'Labels': {images.REVISION_LABEL: REVISION[:12]}}, None, 'not a full 40-character commit'),
               ({'Labels': {images.REVISION_LABEL: REVISION.upper()}}, None, 'not a full 40-character commit'),
               ({'Labels': {images.REVISION_LABEL: REVISION + '-dirty'}}, None, 'not a full 40-character commit'),
               ({'Labels': {images.REVISION_LABEL: other}}, REVISION, f'is {other}, expected {REVISION}')]
        for change, revision, needle in bad:
            problems = images.image_config_problems(self.info('notifications', **change), 'notifications', revision)
            self.assertTrue(any(needle in p for p in problems), (change, problems))
        # Without an expected commit, any full commit is accepted (--image on a published image).
        self.assertEqual(images.image_config_problems(self.info('notifications', Labels={images.REVISION_LABEL: other}),
                                                      'notifications'), [])

    def test_refusal(self):
        expected = images.SERVICES['students']['refusals'][()]
        good = 'Students cannot start: CIRRUS_STUDENTS_BIND_HOST must be set, without spaces around it\n'
        self.assertEqual(images.refusal_problems([], 1, good, expected), [])
        self.assertTrue(images.refusal_problems([], 0, good, expected))
        missing = 'Traceback ...\nModuleNotFoundError: No module named psycopg\n'
        self.assertTrue(any('missing module' in p for p in images.refusal_problems([], 1, missing, expected)))
        library = "ImportError: no pq wrapper available.\n- couldn't import psycopg 'python' implementation: libpq library not found\n"
        self.assertTrue(images.refusal_problems([], 1, library, expected))
        self.assertTrue(any('last line' in p for p in images.refusal_problems([], 1, 'Killed\n', expected)))

    def report(self, service, **change):
        files = sorted(str(f) for f in images.image_files(ROOT, service))
        loaded = {'libpq': 'python 190000', 'cv2': '4.12.0 decode=ok', 'librdkafka': '2.16.0'}
        base = {'uid': 10001, 'gid': 10001, 'tools': {'sh': '/usr/bin/sh', 'rm': '/usr/bin/rm', 'cat': '/usr/bin/cat'},
                'files': files, 'writable': [], 'dists': images.lock_pins(ROOT, service), 'failed': {}, 'loaded': loaded}
        return {**base, **change}

    def test_inside_report(self):
        for service in images.SERVICES:
            self.assertEqual(images.inside_problems(self.report(service), ROOT, service), [], service)
        report = self.report('recognition')
        bad = [({'uid': 0}, 'runs as 0'), ({'tools': {'sh': '/usr/bin/sh', 'rm': None, 'cat': '/usr/bin/cat'}}, 'no rm'),
               ({'files': report['files'] + ['services/recognition/experiments/face.onnx']}, 'differs from the recipe'),
               ({'files': report['files'][1:]}, 'differs from the recipe'),
               ({'writable': ['services']}, 'writable'),
               ({'dists': report['dists'] + ['pip==25.0.1']}, 'installed distributions differ'),
               ({'failed': {'services.recognition.api': 'ModuleNotFoundError: x'}}, 'import services.recognition.api'),
               ({'loaded': {'cv2': '4.12.0 decode=ok', 'librdkafka': '2.16.0'}}, 'libpq did not load'),
               ({'loaded': {'libpq': 'python 190000', 'cv2': '4.12.0 decode=failed', 'librdkafka': '2.16.0'}}, 'OpenCV'),
               ({'loaded': {'libpq': 'python 190000', 'cv2': '4.12.0 decode=ok'}}, 'Kafka client')]
        for change, needle in bad:
            problems = images.inside_problems(self.report('recognition', **change), ROOT, 'recognition')
            self.assertTrue(any(needle in p for p in problems), (change, problems))

    def test_the_lock_pins_are_the_installed_set(self):
        pins = images.lock_pins(ROOT, 'recognition')
        self.assertIn('opencv-python-headless==4.12.0.88', pins)
        self.assertIn('psycopg==3.2.13', pins)
        self.assertEqual(len(pins), len({p.split('==')[0] for p in pins}), 'one version per distribution')


class Revision(unittest.TestCase):
    """--build labels the images with HEAD, and only when HEAD is exactly what the context holds."""

    def repo(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)

        def git(*args):
            subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)
        git('init', '-q')
        git('config', 'user.email', 'fixture@example.invalid')
        git('config', 'user.name', 'fixture')
        git('config', 'commit.gpgsign', 'false')
        (root / 'tracked.txt').write_text('a\n', encoding='utf-8')
        (root / '.gitignore').write_text('.local/\n', encoding='utf-8')
        git('add', '-A')
        git('commit', '-q', '-m', 'fixture')
        head = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], check=True, capture_output=True,
                              text=True).stdout.strip()
        return root, head

    def test_a_clean_checkout_gives_head(self):
        root, head = self.repo()
        (root / '.local/service-images').mkdir(parents=True)  # The build output is ignored.
        (root / '.local/service-images/auth.tar').write_bytes(b'x')
        self.assertEqual(images.source_revision(root), head)

    def test_a_changed_file_is_refused(self):
        root, _ = self.repo()
        (root / 'tracked.txt').write_text('b\n', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, r'has changes \(tracked.txt\); commit first'):
            images.source_revision(root)

    def test_an_untracked_file_is_refused(self):
        root, _ = self.repo()
        (root / 'services').mkdir()
        (root / 'services/new.py').write_text('', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, r'services/new.py'):
            images.source_revision(root)

    def test_a_staged_change_is_refused(self):
        root, _ = self.repo()
        (root / 'tracked.txt').write_text('c\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(root), 'add', 'tracked.txt'], check=True)
        with self.assertRaisesRegex(RuntimeError, 'has changes'):
            images.source_revision(root)

    def test_not_a_checkout_is_refused(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        with self.assertRaisesRegex(RuntimeError, 'git rev-parse'):
            images.source_revision(root)

    def test_a_changed_tree_builds_nothing(self):
        root, _ = self.repo()
        (root / 'tracked.txt').write_text('d\n', encoding='utf-8')
        started = []
        original = images.Builder
        images.Builder = lambda *args, **_: started.append(args)
        self.addCleanup(setattr, images, 'Builder', original)
        original_config = images.config_problems
        images.config_problems = lambda *_: []  # Only the revision gate is under test here.
        self.addCleanup(setattr, images, 'config_problems', original_config)
        with self.assertRaisesRegex(RuntimeError, 'has changes'):
            images.build(root, ('auth',), ('linux/amd64',))
        self.assertEqual(started, [])


class BuilderOptions(unittest.TestCase):
    def builder(self, calls):
        builder = object.__new__(images.Builder)  # No buildkitd: only the buildctl argv is checked.
        builder.name = 'cirrus-svc-buildkit-test'

        def docker(*args, **_):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, '', '')
        original = images.docker
        images.docker = docker
        self.addCleanup(setattr, images, 'docker', original)
        return builder

    def test_every_build_carries_the_label_and_the_epoch(self):
        calls = []
        self.builder(calls).build('auth', ['linux/amd64', 'linux/arm64'], 'type=oci,dest=/out/auth.tar', REVISION)
        argv = list(calls[0])
        self.assertIn(f'label:{images.REVISION_LABEL}={REVISION}', argv)
        self.assertEqual(argv[argv.index(f'label:{images.REVISION_LABEL}={REVISION}') - 1], '--opt')
        self.assertIn(f'build-arg:SOURCE_DATE_EPOCH={images.SOURCE_DATE_EPOCH}', argv)

    def test_a_build_without_a_full_commit_is_refused(self):
        for revision in (None, '', 'HEAD', REVISION[:7], REVISION.upper(), REVISION + '\n'):
            calls = []
            with self.assertRaisesRegex(RuntimeError, 'not a full commit'):
                self.builder(calls).build('auth', ['linux/amd64'], 'type=oci,dest=/out/auth.tar', revision)
            self.assertEqual(calls, [], revision)


class LoadedBuildImages(unittest.TestCase):
    def test_release_record_requires_matching_loaded_images(self):
        platforms = images.PLATFORMS
        pairs = {platform: ('sha256:' + str(i + 1) * 64, 'sha256:' + str(i + 3) * 64)
                 for i, platform in enumerate(platforms)}
        index = 'sha256:' + 'a' * 64
        for source in ('manifest', 'config', 'index', 'other platform', 'foreign'):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                out = root / images.OUT
                out.mkdir(parents=True)
                builder = unittest.mock.MagicMock()
                builder.__enter__.return_value = builder
                builder.out, builder.image = out, 'synthetic-buildkit'

                def build_archive(service, requested_platforms, output, revision, no_cache=False):
                    name = output.split('dest=/out/')[1].split(',')[0]
                    (out / name).write_bytes(b'synthetic archive')

                def docker(*args, **kwargs):
                    if args[:2] != ('image', 'inspect'):
                        return unittest.mock.Mock(returncode=0, stdout='')
                    platform = 'linux/' + args[-1].rsplit('-', 1)[1]
                    manifest, config = pairs[platform]
                    loaded = {
                        'manifest': manifest,
                        'config': config,
                        'index': index,
                        'other platform': next(pair[0] for name, pair in pairs.items() if name != platform),
                        'foreign': 'sha256:' + 'b' * 64,
                    }[source]
                    return unittest.mock.Mock(stdout=json.dumps([{'Id': loaded, 'Size': 123}]))

                builder.build.side_effect = build_archive
                with unittest.mock.patch.multiple(
                    images, Builder=unittest.mock.Mock(return_value=builder), docker=docker,
                    config_problems=lambda *_: [], migrations_config_problems=lambda *_: [],
                    source_revision=lambda *_: REVISION, source_state=lambda *_: (REVISION, True),
                    oci_labels=lambda *_: {p: {images.REVISION_LABEL: REVISION} for p in platforms},
                    oci_digests=lambda *_: (index, pairs), check_image=lambda *_: [],
                    check_migrations_image=lambda *_, **__: [],
                ), unittest.mock.patch('sys.stdout', new_callable=io.StringIO):
                    problems = images.build(root, rebuild=True, also=('migrations',))
                record = out / images.RECORD
                if source in ('manifest', 'config'):
                    self.assertEqual(problems, [])
                    self.assertTrue(record.is_file())
                else:
                    self.assertEqual(len(problems), (len(images.SERVICES) + 1) * len(platforms))
                    self.assertTrue(all('is not the indexed one' in problem for problem in problems), problems)
                    self.assertFalse(record.exists())


class OciLabels(unittest.TestCase):
    """The label is read from each platform config of the OCI index that would be published."""

    def archive(self, configs, index=True):
        import hashlib
        import io
        import tarfile
        blobs = {}

        def put(document):
            data = json.dumps(document).encode()
            digest = 'sha256:' + hashlib.sha256(data).hexdigest()
            blobs[digest] = data
            return digest
        manifests = []
        for platform, labels in configs:
            os_, arch = platform.split('/')
            config = put({'os': os_, 'architecture': arch, 'config': {'Labels': labels} if labels is not None else {}})
            manifests.append({'digest': put({'config': {'digest': config}}), 'platform': {'os': os_, 'architecture': arch}})
        top = put({'manifests': manifests}) if index else manifests[0]['digest']
        path = Path(tempfile.mkdtemp()) / 'image.tar'
        self.addCleanup(shutil.rmtree, path.parent)
        with tarfile.open(path, 'w') as tar:
            for name, data in [('index.json', json.dumps({'manifests': [{'digest': top}]}).encode())] + \
                    [(f'blobs/sha256/{d.removeprefix("sha256:")}', b) for d, b in blobs.items()]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return path

    def test_both_platforms_labelled(self):
        good = {images.REVISION_LABEL: REVISION}
        labels = images.oci_labels(self.archive([('linux/amd64', good), ('linux/arm64', good)]))
        self.assertEqual(labels, {'linux/amd64': good, 'linux/arm64': good})
        for platform, found in labels.items():
            self.assertEqual(images.revision_problems(found, REVISION), [], platform)

    def test_one_platform_without_the_label_is_found(self):
        labels = images.oci_labels(self.archive([('linux/amd64', {images.REVISION_LABEL: REVISION}),
                                                 ('linux/arm64', None)]))
        self.assertEqual(images.revision_problems(labels['linux/amd64'], REVISION), [])
        self.assertTrue(images.revision_problems(labels['linux/arm64'], REVISION))

    def test_a_single_platform_tar(self):
        labels = images.oci_labels(self.archive([('linux/amd64', {images.REVISION_LABEL: REVISION})], index=False))
        self.assertEqual(list(labels), ['linux/amd64'])


class Arguments(unittest.TestCase):
    def refused(self, *argv):
        with self.assertRaises(SystemExit) as raised, \
                unittest.mock.patch('sys.stderr', new_callable=io.StringIO):
            images.main(list(argv))
        self.assertEqual(raised.exception.code, 2)

    def test_revision_only_with_image(self):
        self.refused('--build', '--revision', REVISION)
        self.refused('--config', '--revision', REVISION)

    def test_revision_must_be_a_full_commit(self):
        self.refused('--image', 'x', '--service', 'auth', '--revision', REVISION[:12])


class Make(unittest.TestCase):
    def dry(self, target):
        return subprocess.run(['make', '-n', target], cwd=ROOT, capture_output=True, text=True, check=False)

    def test_validate_runs_the_recipe_check(self):
        result = self.dry('validate')
        if result.returncode and 'No rule' in result.stderr:
            self.fail(result.stderr)
        self.assertIn('service_images.py --config', result.stdout)

    def test_service_images_builds_and_checks(self):
        self.assertIn('service_images.py --build', self.dry('service-images').stdout)


if __name__ == '__main__':
    unittest.main()
