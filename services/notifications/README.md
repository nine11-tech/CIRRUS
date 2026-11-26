# services/notifications
SCAFFOLDED — Event-driven notifications.
No runnable implementation or passing deployment is implied.

S01-08 [OpenAPI v1](../../contracts/http/v1/notifications.openapi.json) describes
notification requests and status. See [event/DLQ ownership and pending team decisions](../../contracts/README.md).
Dispatch and delivery are consumer groups within this service, not additional services.
