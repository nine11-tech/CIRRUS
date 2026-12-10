"""S02-19 checkpoint runner: the root entry point. Checks every file before root executes it.

    sudo make checkpoint1 PYTHON=.venv/bin/python
    sudo .venv/bin/python -I -S -B tests/integration/checkpoint1_launch.py [--config FILE] [--record FILE]

The runner needs root (each service runs under its own UID), so nothing a less-privileged
account can change may run as root. The interpreter is started with -I -S: no PYTHONPATH, no
user site, no site-packages processing, so no .pth file, sitecustomize or usercustomize runs.
Before anything else, this launcher:

1. requires the checkout to belong to root or to the account that invoked sudo (SUDO_UID),
   and trusts files owned by those two accounts only;
2. checks the interpreter and this file;
3. installs an import guard that checks each module (source, cached bytecode, extension and
   the libraries shipped next to it) before it is executed: the file and every folder above it
   must belong to a trusted account and be writable by no one else (a sticky folder such as
   /tmp excepted);
4. adds the interpreter's own site-packages to the import path (without processing .pth
   files), then runs the runner, whose imports all pass through the guard.

The launcher uses only modules already built into or frozen in the interpreter until the guard
is in place. Its own file is checked too, though a file root has already started is only as
trustworthy as its folder: keep the checkout writable by its owner only.
"""
import os
import stat
import sys
from importlib.machinery import EXTENSION_SUFFIXES, PathFinder

GUARD_NAME = 'CheckpointImportGuard'


class Untrusted(ImportError):
    pass


def trusted_accounts():
    """{0} plus the account that invoked sudo. The checkout must belong to one of them."""
    accounts = {0}
    invoker = os.environ.get('SUDO_UID', '')
    if invoker.isdigit():
        accounts.add(int(invoker))
    return accounts


def _chain(path):
    path = os.path.abspath(path)
    while True:
        yield path
        parent = os.path.dirname(path)
        if parent == path:
            return
        path = parent


def untrusted(path, accounts):
    """Why root must not execute or load `path`, or None (see the module docstring)."""
    for start in dict.fromkeys((os.path.abspath(path), os.path.realpath(path))):
        for part in _chain(start):
            try:
                info = os.lstat(part)
            except OSError as error:
                return f'{part}: {type(error).__name__}'
            if info.st_uid not in accounts:
                return f'{part} belongs to UID {info.st_uid}'
            sticky = stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX
            if info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode) and not sticky:
                return f'{part} is writable by group or others'
    return None


def _tree(folder):
    for base, folders, files in os.walk(folder, followlinks=False):
        for name in folders + files:
            yield os.path.join(base, name)


class CheckpointImportGuard:
    """A meta path finder in front of the path finder: a module whose files are not trusted
    is refused before it executes."""

    def __init__(self, accounts):
        self.accounts, self.checked = accounts, {}

    def check(self, path):
        if path not in self.checked:
            self.checked[path] = untrusted(path, self.accounts)
        if self.checked[path]:
            raise Untrusted(f'root will not load {path}: {self.checked[path]}')

    def check_extension(self, origin):
        """An extension module and every file of its top-level package and the shared libraries
        shipped beside it (wheels put them in <package>.libs or <name>.libs)."""
        self.check(origin)
        for entry in sys.path:
            entry = os.path.abspath(entry or '.')
            if origin.startswith(entry + os.sep):
                top = origin[len(entry) + 1:].split(os.sep)[0]
                folders = [os.path.join(entry, top)] + [os.path.join(entry, name) for name in os.listdir(entry)
                                                         if name.endswith('.libs')]
                for folder in folders:
                    if os.path.isdir(folder):
                        for path in _tree(folder):
                            self.check(path)
                return

    def find_spec(self, name, path=None, target=None):
        spec = PathFinder.find_spec(name, path, target)
        if spec is None:
            return None
        if spec.origin and spec.has_location:
            if spec.origin.endswith(tuple(EXTENSION_SUFFIXES)):
                self.check_extension(spec.origin)
            else:
                self.check(spec.origin)
            if spec.cached and os.path.exists(spec.cached):
                self.check(spec.cached)
        for location in spec.submodule_search_locations or ():
            self.check(location)
        return spec

    def find_module(self, *args):   # pragma: no cover - the old protocol is not used
        return None


def install(accounts):
    guard = CheckpointImportGuard(accounts)
    sys.meta_path.insert(0, guard)
    return guard


def launch(argv=None):
    if os.geteuid() != 0:
        raise SystemExit('FAIL: the checkpoint runner needs root on Linux (sudo make checkpoint1)')
    if not (sys.flags.isolated and sys.flags.no_site):
        raise SystemExit('FAIL: start the root runner with -I -S (sudo make checkpoint1 does)')
    accounts = trusted_accounts()
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    owner = os.stat(root).st_uid
    if owner not in accounts:
        raise SystemExit(f'FAIL: the checkout belongs to UID {owner}, not root or the account that ran sudo')
    problems = [reason for reason in (untrusted(sys.executable, {0} | accounts), untrusted(__file__, accounts)) if reason]
    guard = install(accounts)
    for module in list(sys.modules.values()):   # anything loaded before the guard
        origin = getattr(module, '__file__', None)
        if isinstance(origin, str) and os.path.exists(origin) and untrusted(origin, accounts):
            problems.append(untrusted(origin, accounts))
    if problems:
        raise SystemExit('FAIL: root would run untrusted code: ' + '; '.join(problems))
    import sysconfig   # through the guard
    paths = sysconfig.get_paths()
    for key in ('purelib', 'platlib'):
        if paths[key] not in sys.path and os.path.isdir(paths[key]):
            sys.path.append(paths[key])
    sys.path.insert(0, here)
    try:
        import checkpoint1
    except Untrusted as error:
        raise SystemExit(f'FAIL: {error}')
    return checkpoint1.main(argv, guard=guard)


if __name__ == '__main__':
    sys.exit(launch())
