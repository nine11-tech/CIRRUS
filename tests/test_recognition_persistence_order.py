"""Terminal HTTP data must be durable before Kafka output and source commit."""
import unittest
from scripts.kafka import events
from services.recognition.api import APIError
from services.recognition.worker import DeliveryNotConfirmed, RecognitionOutput, RecognitionWorker, process_message, DLQ_TOPIC
from test_recognition_worker import Adapter, Broker, Message, photo_event


class PersistenceOrderTests(unittest.TestCase):
    def test_broken_telemetry_preserves_persistence_and_broker_confirmation(self):
        class BrokenTelemetry:
            def __getattr__(self, name):
                raise RuntimeError('synthetic telemetry failure')

        for confirmed in (False, True):
            order = []
            class Store:
                def save(self, source, output):
                    order.append('persist')
            class Delivery:
                def publish(self, records):
                    order.append('publish')
                    return confirmed
                def commit(self, message):
                    order.append('commit')
            worker = RecognitionWorker(Adapter(), lambda _: RecognitionOutput('incomplete', []),
                                       result_store=Store(), telemetry=BrokenTelemetry(), decoder=lambda b: b)
            key, value = events.encode('photo.stored', photo_event())
            if confirmed:
                process_message(worker, Delivery(), Message(key, value))
            else:
                with self.assertRaises(DeliveryNotConfirmed):
                    process_message(worker, Delivery(), Message(key, value))
            self.assertEqual(order, ['persist', 'publish'] + (['commit'] if confirmed else []))

    def test_durable_503_stops_without_publish_or_commit(self):
        class Store:
            def save(self, source, output): raise APIError(503)
        key, value = events.encode('photo.stored', photo_event())
        broker = Broker()
        worker = RecognitionWorker(Adapter(), lambda _: RecognitionOutput('incomplete', []),
                                   result_store=Store(), decoder=lambda image: image)
        with self.assertRaises(APIError) as error:
            process_message(worker, broker, Message(key, value))
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(broker.published, [])
        self.assertEqual(broker.committed, [])

    def test_restart_conflict_goes_to_dlq_and_duplicate_commits_silently(self):
        class Store:
            def __init__(self):
                self.payload = None
                self.correlation = None
            def save(self, source, output):
                payload = source['payload']
                if self.payload is None:
                    self.payload = payload
                    self.correlation = source['correlation_id']
                    return True, {'correlation_id': self.correlation, 'outcome': output.outcome}
                if self.payload != payload:
                    raise APIError(409)
                return False, {'correlation_id': self.correlation, 'outcome': output.outcome}
        store = Store()
        def worker():
            return RecognitionWorker(Adapter(), lambda _: RecognitionOutput('incomplete', []),
                                     result_store=store, decoder=lambda b: b)
        first = photo_event()
        key, value = events.encode('photo.stored', first)
        process_message(worker(), Broker(), Message(key, value))
        duplicate = photo_event(correlation='different-correlation')
        key, value = events.encode('photo.stored', duplicate)
        broker = Broker()
        decision = process_message(worker(), broker, Message(key, value))
        self.assertEqual(decision.kind, 'completed')
        self.assertEqual(broker.published[0][0], 'recognition.completed')
        self.assertEqual(len(broker.committed), 1)
        conflict = photo_event()
        conflict['payload']['snapshot_id'] = 'different-snapshot'
        key, value = events.encode('photo.stored', conflict)
        broker = Broker()
        decision = process_message(worker(), broker, Message(key, value))
        self.assertEqual(decision.kind, 'conflict')
        self.assertEqual(broker.published[0][0], DLQ_TOPIC)
        self.assertEqual(len(broker.committed), 1)

    def test_persistence_failure_leaves_event_and_offset_uncommitted(self):
        order = []
        class Store:
            def save(self, source, output):
                order.append('persist')
                raise RuntimeError('database unavailable')
        class Broker:
            def publish(self, records):
                order.append('publish')
                return True
            def commit(self, message):
                order.append('commit')
        worker = RecognitionWorker(Adapter(), lambda _: RecognitionOutput('incomplete', []),
                                   result_store=Store(), decoder=lambda b: b)
        key, value = events.encode('photo.stored', photo_event())
        with self.assertRaises(RuntimeError):
            process_message(worker, Broker(), Message(key, value))
        self.assertEqual(order, ['persist'])

    def test_result_persistence_precedes_publish_and_commit(self):
        order = []
        class Store:
            def save(self, source, output):
                order.append('persist')
        class Broker:
            def publish(self, records):
                order.append('publish')
                self.event = __import__('json').loads(records[0][2])
                return True
            def commit(self, message):
                order.append('commit')
        worker = RecognitionWorker(Adapter(), lambda _: RecognitionOutput('incomplete', []),
                                   result_store=Store(), decoder=lambda b: b)
        key, value = events.encode('photo.stored', photo_event())
        process_message(worker, Broker(), Message(key, value))
        self.assertEqual(order, ['persist', 'publish', 'commit'])
