"""S03-24 (#61): write module-scopes.json and service-identities.json from the deployment's Keystone IDs.

    python3 -B scripts/kubernetes/service_scopes.py IDS_JSON OUT_DIR [--students-project ID]

IDS_JSON (given privately by the OpenStack owner; never in git) holds the Keystone IDs only:

    {"modules":  {"<module>": {"project_id": "<project>", "required_role": "<Keystone role>"}},
     "services": {"attendance":  {"user_id": "<Attendance service user>",  "project_id": "<project>"},
                  "recognition": {"user_id": "<Recognition service user>", "project_id": "<project>"}}}

Each service may also list "modules" (a subset of the modules on its project); by default it
gets every module on its project. The rights are not inputs; they are fixed here (RIGHTS), as
agreed on #61: Attendance reads rosters and recognition results (students.roster.read,
recognition.read), Recognition reads Attendance (attendance.read). Unknown or repeated fields
stop the run, as they stop the services.

OUT_DIR must be empty and outside any git repository. It gets, mode 0600:
  module-scopes.json       the Secret cirrus-module-scopes (CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE)
  service-identities.json  the Secret cirrus-service-identities (CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE)
Both are then read back with the services' own parsers (services.auth.keystone._module_scopes
and _service_identities), and the grants they return must be exactly the ones intended, so the
format cannot drift from the code. --students-project ID also applies Students' startup rule:
a module must belong to CIRRUS_STUDENTS_PROJECT_ID. The script prints IDs nowhere.
Exit 0 = written, 1 = refused (OUT_DIR is left empty), 2 = bad usage.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from services.auth import keystone  # noqa: E402

RIGHTS = {
    'attendance': ('students.roster.read', 'recognition.read'),
    'recognition': ('attendance.read',),
}
SCOPES, IDENTITIES = 'module-scopes.json', 'service-identities.json'


class Refused(ValueError):
    pass


def identifier(value, what):
    if not isinstance(value, str) or not keystone._ID.fullmatch(value):
        raise Refused(f'{what} must be a Keystone ID (letters, digits, ".", "_", "-"; at most 128)')
    return value


def build(ids):
    """(module scopes, service identities) as the services read them."""
    if type(ids) is not dict or set(ids) != {'modules', 'services'}:
        raise Refused('the IDs file must hold exactly "modules" and "services"')
    modules, services = ids['modules'], ids['services']
    if type(modules) is not dict or not modules:
        raise Refused('"modules" must map at least one module to its project and role')
    scopes = {}
    for module, entry in modules.items():
        identifier(module, 'a module name')
        if type(entry) is not dict or set(entry) != {'project_id', 'required_role'}:
            raise Refused(f'module {module}: must hold exactly project_id and required_role')
        scopes[module] = {'project_id': identifier(entry['project_id'], f'module {module} project_id'),
                          'required_role': identifier(entry['required_role'], f'module {module} required_role')}
    if type(services) is not dict or set(services) != set(RIGHTS):
        raise Refused(f'"services" must hold exactly {", ".join(sorted(RIGHTS))}')
    identities = {}
    for service in sorted(RIGHTS):
        entry = services[service]
        if type(entry) is not dict or not {'user_id', 'project_id'} <= set(entry) <= {'user_id', 'project_id', 'modules'}:
            raise Refused(f'service {service}: must hold user_id and project_id, and may hold modules')
        user = identifier(entry['user_id'], f'service {service} user_id')
        project = identifier(entry['project_id'], f'service {service} project_id')
        on_project = sorted(m for m, s in scopes.items() if s['project_id'] == project)
        chosen = entry.get('modules', on_project)
        if (type(chosen) is not list or not chosen or len(set(chosen)) != len(chosen)
                or any(m not in on_project for m in chosen)):
            raise Refused(f'service {service}: modules must be a non-empty list of distinct modules on its project')
        if user in identities:
            raise Refused('the Attendance and Recognition service users must be different Keystone users')
        identities[user] = {'project_id': project, 'modules': sorted(chosen), 'permissions': list(RIGHTS[service])}
    return scopes, identities


def outside_git(folder):
    """As kafka-cert.sh: only git's own "not a git repository" counts as outside."""
    try:
        result = subprocess.run(['git', 'rev-parse', '--is-inside-work-tree'], cwd=folder, capture_output=True,
                                text=True, env={**os.environ, 'LC_ALL': 'C', 'GIT_DISCOVERY_ACROSS_FILESYSTEM': '1'})
    except FileNotFoundError:
        if os.environ.get('CIRRUS_CERT_NO_GIT') == '1':
            return
        raise Refused(f'git is not installed, so {folder} cannot be shown to be outside a repository; '
                      'set CIRRUS_CERT_NO_GIT=1 on a machine with no clone') from None
    if result.returncode == 0:
        raise Refused(f'{folder} is inside a git repository; keep these files outside it')
    if 'not a git repository' not in result.stderr:
        raise Refused(f'git could not show that {folder} is outside a repository: {result.stderr.strip()}')


def write_private(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(data, stream, indent=1, sort_keys=True)
        stream.write('\n')
    os.chmod(path, 0o600)


def read_back(out_dir, scopes, identities, students_project=None):
    """The services' parsers must read the files and return exactly these grants."""
    try:
        module_map = keystone._module_scopes(str(out_dir / SCOPES))
        service_map = keystone._service_identities(str(out_dir / IDENTITIES), module_map)
    except ValueError as error:
        raise Refused(f'the services refuse the written files: {error}') from None
    if {m: (v.project_id, v.required_role) for m, v in module_map.items()} != {
            m: (v['project_id'], v['required_role']) for m, v in scopes.items()}:
        raise Refused('the module scopes the service reads differ from the intended ones')
    if {u: (g.project_id, g.modules, g.permissions) for u, g in service_map.items()} != {
            u: (v['project_id'], frozenset(v['modules']), frozenset(v['permissions'])) for u, v in identities.items()}:
        raise Refused('the service grants the service reads differ from the intended ones')
    for grant in service_map.values():
        if not grant.permissions <= keystone.SERVICE_PERMISSIONS:
            raise Refused('a service right is not one the services accept')
    if students_project is not None and all(m.project_id != students_project for m in module_map.values()):
        raise Refused('no module belongs to the Students project; Students would refuse to start')


def run(ids_path, out_dir, students_project=None):
    out_dir = Path(os.path.realpath(out_dir))
    if not out_dir.is_dir() or any(out_dir.iterdir()):
        raise Refused(f'{out_dir} must be an empty folder')
    outside_git(out_dir)
    try:
        ids = keystone._json(Path(ids_path).read_bytes())
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise Refused(f'{ids_path}: not a readable JSON file (repeated fields are refused)') from None
    scopes, identities = build(ids)
    os.chmod(out_dir, 0o700)
    try:
        write_private(out_dir / SCOPES, scopes)
        write_private(out_dir / IDENTITIES, identities)
        read_back(out_dir, scopes, identities, students_project)
    except BaseException:
        for name in (SCOPES, IDENTITIES):
            (out_dir / name).unlink(missing_ok=True)
        raise
    return len(scopes), len(identities)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('ids', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--students-project', help='CIRRUS_STUDENTS_PROJECT_ID of the release')
    args = parser.parse_args(argv)
    try:
        modules, users = run(args.ids, args.out, args.students_project)
    except Refused as error:
        print(f'FAIL: {error}', file=sys.stderr)
        return 1
    print(f'wrote {args.out}/{SCOPES} ({modules} modules) and {args.out}/{IDENTITIES} ({users} service users); '
          'the services\' parsers read both back unchanged')
    return 0


if __name__ == '__main__':
    sys.exit(main())
