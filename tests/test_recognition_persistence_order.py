"""Terminal HTTP data must be durable before Kafka output and source commit."""
import unittest
from scripts.kafka import events
from services.recognition.worker import RecognitionOutput, RecognitionWorker, process_message
from test_recognition_worker import Adapter, Message, photo_event


class PersistenceOrderTests(unittest.TestCase):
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
