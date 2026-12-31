"""S03-15 in-app notification content for a finalized attendance session.

Content is a pure function of an allowlist of fields that the S01-08 terminal event
`attendance.generated` carries and that dispatch stores on the request:

    module_id, session_id, finalized_at

Nothing else can reach the text: `render` reads only these keys, whatever else the
mapping holds, so unknown 1.x metadata, recognition results and biometric data have no
path into a notification. The same fields always give the same bytes, so a redelivery,
restart or replay shows the teacher exactly the same notification.

Identifier trust boundary: `module_id`, `session_id`, `finalization_id` and `recipient_id`
are opaque identifiers issued by CIRRUS services under the S01-08 contract. The consumer
check refuses any event whose IDs break the contract `Id` pattern, before anything is
stored. A contract-valid ID is trusted as given: it is stored, returned in the structured
inbox item and forwarded in `notification.requested` unchanged, because those IDs are what
the contracts carry. Keeping personal or biometric data out of an ID is the issuing
service's duty; this service cannot detect it (an encoded value matches the pattern too).

Display hygiene, not a privacy control: an ID that mentions a biometric, recognition,
storage or credential term is left out of the human-readable text, which falls back to a
generic sentence with no identifier. It changes nothing else. A timestamp that is not the
contract's UTC format is dropped from the text the same way. This never fails a delivery.
"""
import re

FIELDS = ('module_id', 'session_id', 'finalized_at')
TITLE = 'Attendance finalized'

# common/v1.json $defs Id and Timestamp (S01-08).
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
TIMESTAMP = re.compile(r'([0-9]{4}-[0-9]{2}-[0-9]{2})T([0-9]{2}:[0-9]{2}):[0-9]{2}(?:\.[0-9]{1,6})?Z')

# Terms that must never appear in notification text, matched case-insensitively inside
# an identifier. The biometric and credential words of the consumer privacy profile
# (contracts/kafka/consumer-v1.policy.schema.json), plus the recognition and storage
# details that profile does not name: crops, landmarks, similarity, distance, object
# references, ETags and Swift. URLs need no entry: an ID cannot hold ':' or '/'. Broad
# substrings ("model" in "modeling") only cost the identifiers, never the notification.
SENSITIVE = re.compile(
    'photo|image|picture|face|embedding|biometric|vector|feature|landmark|crop|similarit|score'
    '|confidence|distance|detection|candidate|inference|model|weight|etag|object|swift|signed'
    '|token|secret|password|passwd|credential|cookie|authorization|base64|binary'
    '|student|roster|email')


def _safe_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None \
        and SENSITIVE.search(value.lower()) is None


def render(source):
    """{'title', 'body'} for a finalized session, from the FIELDS of `source` only."""
    module_id, session_id, finalized_at = (source[field] for field in FIELDS)
    if not (_safe_id(module_id) and _safe_id(session_id)):
        return {'title': TITLE, 'body': 'Attendance for one of your sessions was finalized.'}
    body = f'Attendance for session {session_id} (module {module_id}) was finalized'
    when = TIMESTAMP.fullmatch(finalized_at) if isinstance(finalized_at, str) else None
    if when:
        body += f' on {when.group(1)} at {when.group(2)} UTC'
    return {'title': TITLE, 'body': body + '.'}
