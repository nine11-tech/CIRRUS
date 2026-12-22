"""Checkpoint-only bearer check for the real attendance uploader (S02-19 SAIO rehearsal).

`CIRRUS_ATTENDANCE_AUTH_FACTORY=tests.integration.checkpoint1_identity:build` gives
services/attendance a TokenValidator that accepts exactly one run-generated bearer, whose
SHA-256 the runner passes in CIRRUS_CHECKPOINT_BEARER_SHA256 (the uploader never receives the
bearer itself). The bearer maps to one synthetic teacher with attendance.upload on the run's
module only. It is not Keystone validation and must never back a real deployment: it
refuses to load outside the SAIO rehearsal (CIRRUS_SAIO_REHEARSAL=1) and unless the uploader
listens on loopback only, so even a misconfigured service never offers it to the network.
"""
from hashlib import sha256
import hmac
import json
import os
import re

from services.auth.policy import Identity

SUBJECT = 's0219-synthetic-teacher'
_HEX64 = re.compile(r'^[a-f0-9]{64}$')
_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
LOOPBACK = {'127.0.0.1', '::1'}


class CheckpointBearer:
    def __init__(self, digest, identity):
        self._digest, self._identity = digest, identity

    def validate(self, credential):
        if not isinstance(credential, str) or not credential:
            return None
        offered = sha256(credential.encode('utf-8')).hexdigest()
        return self._identity if hmac.compare_digest(offered, self._digest) else None


def build():
    if os.environ.get('CIRRUS_SAIO_REHEARSAL') != '1':
        raise ValueError('the checkpoint bearer check is only for the SAIO rehearsal')
    if os.environ.get('CIRRUS_ATTENDANCE_BIND_HOST') not in LOOPBACK:
        raise ValueError('the checkpoint bearer check needs the uploader on 127.0.0.1 or ::1 only')
    digest = os.environ.get('CIRRUS_CHECKPOINT_BEARER_SHA256', '')
    project_id = os.environ.get('CIRRUS_ATTENDANCE_PROJECT_ID', '')
    try:
        module_id = json.loads(os.environ.get('CIRRUS_CHECKPOINT_BINDING', ''))['module_id']
    except (ValueError, KeyError, TypeError):
        raise ValueError('CIRRUS_CHECKPOINT_BINDING must name the run module') from None
    if not _HEX64.fullmatch(digest) or not _ID.fullmatch(project_id) or not isinstance(module_id, str) \
            or not _ID.fullmatch(module_id):
        raise ValueError('the checkpoint bearer digest, project and module must be configured')
    identity = Identity(subject_id=SUBJECT, project_id=project_id, roles=frozenset({'teacher'}),
                        human=True, module_permissions={module_id: frozenset({'attendance.upload'})})
    return CheckpointBearer(digest, identity)
