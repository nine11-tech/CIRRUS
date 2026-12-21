# Synthetic reference enrollment

S02-10 uses `services/recognition/enrollment.py` to exercise consent and cleanup
through local adapters. `Grant` represents verified project, module and action
claims supplied by the Keystone authorization boundary. The caller supplies a
trusted `Consent` record bound to the same project, module and student.

Enrollment requires explicit permission, a consent identifier and an aware
recorded timestamp. Metadata moves from `pending` to `active` only after both
synthetic descriptors are stored. A partial enrollment can be deleted. Duplicate
reference identifiers are rejected throughout the lifecycle.

Deletion moves metadata to `deleting` before removing the embedding and photo.
Reads reject pending, deleting and deleted references. A failed delete retains
scope and can be retried. Completed deletion retains a scoped metadata tombstone
containing the consent reference and student binding. The tombstone prevents
accidental resurrection under the same identifier. Concurrent operations within
one adapter instance serialize under a lock.

Run `python3 -m unittest discover -s tests -p test_enrollment.py -v`.
The tests use synthetic identifiers and descriptors in memory. Production
integration must supply durable storage, trusted consent retrieval, authorization
checks on every operation and an approved metadata retention policy. Institutional
approval and a production consent revocation endpoint remain deployment decisions.
