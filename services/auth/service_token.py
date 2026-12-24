"""Bearer for this service's own calls to other CIRRUS services.

Pass the provider wherever a bearer source is expected: `RestClient(origin, provider)` in
Attendance, `AttendanceBindings(..., bearer_source=provider)` in Recognition.
"""
import os

from .keystone import _ID, KeystoneClient, RenewableToken, _credential


class ServiceTokenProvider(KeystoneClient):
    """Return a current token of one service user; raise IdentityUnavailable otherwise.

    The user holds exactly the role `worker` on the CIRRUS project. There is no fallback,
    and neither the token nor the credential is logged or written anywhere.
    """

    def __init__(self, credential, *, cafile, project_id, opener=None, clock=None):
        super().__init__(credential, cafile=cafile, opener=opener, clock=clock)
        if not isinstance(project_id, str) or not _ID.fullmatch(project_id):
            raise ValueError("invalid Keystone project")
        self._tokens = RenewableToken(lambda: self.issue(project_id, "worker"), lambda: self.clock())

    def __call__(self):
        return self._tokens()


def service_token_provider(project_id):
    """Factory: this service's own credential file, never the validation or Swift credential."""
    return ServiceTokenProvider(_credential(os.environ.get("CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE")),
                                cafile=os.environ.get("CIRRUS_KEYSTONE_CA_FILE"), project_id=project_id)
