"""Durable at-least-once publisher. PostgreSQL holds an outbox row lock until ack."""
from scripts.kafka.events import encode
from services import kafka_tls
from .runtime_store import outbox_event


def dispatch_one(connect, publisher):
    """False if idle; confirmed delivery or a scheduled retry returns True.

    A process crash after broker ack but before DB commit can redeliver the exact
    event. Consumers must deduplicate event_id. Locks are released on disconnect.
    """
    with connect() as db:
        row = db.execute('SELECT * FROM attendance.finalization_outbox WHERE delivered_at IS NULL '
                          'AND available_at <= clock_timestamp() ORDER BY available_at,event_id '
                          'FOR UPDATE SKIP LOCKED LIMIT 1').fetchone()
        if row is None:
            return False
        key, value = encode('attendance.generated', outbox_event(db, row))
        try:
            confirmed = publisher.publish('attendance.generated', key, value)
        except Exception:
            confirmed = False  # Do not persist arbitrary broker exception text.
        if confirmed is True:
            db.execute('UPDATE attendance.finalization_outbox SET attempts=attempts+1,delivered_at=clock_timestamp() WHERE event_id=%s',
                       (row['event_id'],))
        else:
            db.execute('UPDATE attendance.finalization_outbox SET attempts=attempts+1, '
                       "available_at=clock_timestamp()+make_interval(secs=>LEAST(300, power(2, LEAST(attempts,8)))::int) "
                       'WHERE event_id=%s', (row['event_id'],))
    return True


class KafkaPublisher:
    def __init__(self, config):
        from confluent_kafka import Producer
        # CIRRUS_KAFKA_CA_FILE wins over the factory's config, so it cannot turn TLS back off.
        self.producer = Producer({**config, **kafka_tls.client_settings(), 'enable.idempotence': True, 'acks': 'all',
                                  'message.timeout.ms': 10000})

    def publish(self, topic, key, value):
        delivered = []
        self.producer.produce(topic, key=key, value=value,
                              on_delivery=lambda error, _message: delivered.append(error is None))
        pending = self.producer.flush(12)
        return pending == 0 and delivered == [True]
