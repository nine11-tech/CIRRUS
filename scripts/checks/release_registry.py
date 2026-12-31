"""Release-safety rule: every pinned CIRRUS release image comes from ghcr.io/nine11-tech.

Standard library only (Python 3.12+). Used by scripts/checks/pins.py (versions.toml) and by
scripts/checks/k8s_render.py --release (so also by release_values.py, which renders through it).

A reference is a CIRRUS release image when any part of it between "/", ":" or "@", ignoring
case, is cirrus-<one of RELEASE_IMAGES>. Such a reference must be exactly

    ghcr.io/nine11-tech/cirrus-<name>[:<tag>]@sha256:<64 lowercase hex>

so another host, localhost, no host, docker.io, another organization, upper case, a trailing
"/" and lookalike hosts such as ghcr.io.evil are refused. Placeholders ("tbd" entries) and
third-party images are not this rule's concern; the callers keep their own rules for them.

Local rehearsal opt-in: the dry run of scripts/build/publish_service_images.py
--local-registry pins to a loopback registry. Set CIRRUS_LOCAL_RELEASE_REGISTRY to that exact
registry, for example localhost/nine11-tech, and the release images may also come from it.
Only a loopback host (localhost, 127.0.0.1, [::1]) is accepted; any other value is itself an
error. It is never set by default and never belongs in a committed file or a real release.
"""
import os
import re

RELEASE_REGISTRY = 'ghcr.io/nine11-tech'
RELEASE_IMAGES = ('auth', 'students', 'recognition', 'attendance', 'notifications', 'migrations',
                  'teacher-web')
OPT_IN = 'CIRRUS_LOCAL_RELEASE_REGISTRY'
NAMES = '|'.join(re.escape(name) for name in RELEASE_IMAGES)
RELEASE_PART = re.compile(rf'cirrus-(?:{NAMES})', re.I)
TAIL = r'/cirrus-(?P<name>' + NAMES + r')(?::[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?@sha256:[0-9a-f]{64}'
LOCAL_REGISTRY = re.compile(r'(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?'
                            r'(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+')


def is_release_image(ref):
    """True when any part of the reference between "/", ":", "@" or white space is
    cirrus-<release image>, any case (so "user@host/.../cirrus-auth@..." counts too)."""
    return any(RELEASE_PART.fullmatch(part) for part in re.split(r'[/:@\s]', str(ref)))


def local_registry(environ=None):
    """(registry or None, problems) from the opt-in variable; unset or empty means no opt-in."""
    value = (os.environ if environ is None else environ).get(OPT_IN, '')
    if not value:
        return None, []
    if not LOCAL_REGISTRY.fullmatch(value):
        return None, [f'{OPT_IN}="{value}" must be a loopback registry host[:port]/namespace '
                      '(localhost, 127.0.0.1 or [::1]); it is for a local dry run only']
    return value, []


def problems(ref, expected=None, environ=None):
    """Problems with one reference; [] when it is not a CIRRUS release image (and no name is
    expected). expected: the release image it must be (auth, ..., teacher-web), if known."""
    ref = str(ref)
    if expected is None and not is_release_image(ref):
        return []
    local, found = local_registry(environ)
    if found:
        return found
    allowed = [RELEASE_REGISTRY] + ([local] if local else [])
    for registry in allowed:
        match = re.fullmatch(re.escape(registry) + TAIL, ref)
        if match and (expected is None or match['name'] == expected):
            return []
    where = ' or '.join(f'{r}/cirrus-{expected or "<name>"}' for r in allowed)
    return [f'release image "{ref}" must be {where}[:tag]@sha256:<64 hex>']
