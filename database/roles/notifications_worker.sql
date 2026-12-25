-- The Notifications consumers (python -m services.notifications.notifications --from-environment):
-- handlers.py and store.py, the only SQL the service runs. Proven by
-- tests/test_postgresql_notifications.py, which runs the handlers and the runner's store calls
-- as this role. Named notifications_worker, not notifications: a role must not share a schema
-- name (roles.py).
--
-- Not included: counts() (tests and the broker check only) and request_status()'s future HTTP
-- API, which reads the same requests columns. Nothing deletes, and quarantine is write-only.
GRANT USAGE ON SCHEMA notifications TO notifications_worker;
GRANT SELECT, INSERT ON notifications.receipts, notifications.requests, notifications.inbox,
    notifications.outbox, notifications.dead_letters TO notifications_worker;
GRANT INSERT ON notifications.quarantine TO notifications_worker;
-- Only the columns the service changes: delivery marks a request sent, the runner marks an
-- outbox row published and a dead letter sent.
GRANT UPDATE (status) ON notifications.requests TO notifications_worker;
GRANT UPDATE (published_at) ON notifications.outbox TO notifications_worker;
GRANT UPDATE (sent_at) ON notifications.dead_letters TO notifications_worker;
