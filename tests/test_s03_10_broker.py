"""Opt-in real Kafka replay into a test-only Attendance contract adapter."""
from copy import deepcopy
import os
import unittest

from scripts.kafka import broker_check, events
import test_s03_10_contracts as scenarios


@unittest.skipUnless(os.environ.get('CIRRUS_S03_10_KAFKA_TESTS') == '1',
                     'Real isolated broker opt-in: CIRRUS_S03_10_KAFKA_TESTS=1')
class KafkaReplayTests(unittest.TestCase):
    def test_real_delivery_replay_and_schema_rejection(self):
        import confluent_kafka as kafka
        import confluent_kafka.admin  # noqa: F401 -- registers the admin submodule on kafka

        scenario = scenarios.ReplayExportContractTests()
        scenario.setUp()
        flow = scenario.flow
        name, bootstrap = broker_check.start_broker()
        self.addCleanup(broker_check.stop_broker, name)
        admin = broker_check.wait_for_broker(kafka, bootstrap)
        broker_check.apply_topics(kafka, admin)
        topic = 'recognition.completed'
        key, value = events.encode(topic, scenario.event)
        invalid = deepcopy(scenario.event)
        del invalid['correlation_id']
        records = [(topic, key, value)] * 3 + [(topic, key, events.compact(invalid))]
        placed = broker_check.produce_all(kafka, bootstrap, records)
        positions = [(topic, partition, offset) for partition, offset in placed]
        self.assertEqual(len(set(positions)), 4)
        received = broker_check.read_back(kafka, bootstrap, positions)
        for position in positions[:3]:
            message = received[position]
            self.assertEqual((message.key(), message.value()), (key, value))
            accepted = events.check_record(topic, message.key(), message.value(),
                                            partition=position[1], offset=position[2])
            self.assertIsInstance(accepted, events.Accepted)
            flow.receive(accepted.event, scenario.result, scenario.job)
        self.assertEqual(len(flow.session.events), 1)
        saved = scenario.save()
        scenario.finalize(saved)
        before = deepcopy((flow.revision, flow.session.audit, flow.session.final_rows))
        # Re-read the same committed broker position after finalization.
        replay = broker_check.read_back(kafka, bootstrap, [positions[0]])[positions[0]]
        accepted = events.check_record(topic, replay.key(), replay.value(),
                                       partition=positions[0][1], offset=positions[0][2])
        self.assertIsInstance(accepted, events.Accepted)
        flow.receive(accepted.event, scenario.result, scenario.job)
        message = received[positions[3]]
        rejected = events.check_record(topic, message.key(), message.value(),
                                       partition=positions[3][1], offset=positions[3][2])
        self.assertIsInstance(rejected, events.Rejected)
        self.assertEqual(rejected.failure_code, 'schema_invalid')
        self.assertEqual((flow.revision, flow.session.audit, flow.session.final_rows), before)
        expected = (scenarios.checks.ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_text()
        self.assertEqual(flow.export(scenario.actor), expected)
