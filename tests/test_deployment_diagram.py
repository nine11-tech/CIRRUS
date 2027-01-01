"""Regression checks for the S04-17 synthetic deployment diagram."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts.architecture import deployment_diagram as diagram

NS = {'svg': 'http://www.w3.org/2000/svg'}


class DeploymentDiagramTests(unittest.TestCase):
    def setUp(self):
        self.inventory = diagram.read_json(diagram.SAMPLE)

    def render(self, inventory):
        components, flows = diagram.validate_inventory(inventory)
        return (diagram.deployment_svg(components),
                diagram.connections_svg(components, flows, diagram.kafka_routes(components)))

    def test_missing_component_and_connection_are_rejected(self):
        for collection, identifier in (('components', 'keystone'), ('flows', '12-confirm')):
            with self.subTest(collection=collection):
                broken = deepcopy(self.inventory)
                broken[collection] = [item for item in broken[collection] if item['id'] != identifier]
                with self.assertRaisesRegex(ValueError, f'missing required {collection}: {identifier}'):
                    diagram.validate_inventory(broken)

    def test_invalid_inventory_records_are_rejected(self):
        cases = (
            ('version', True, 'version 1 synthetic'),
            ('kind', 'observed', 'version 1 synthetic'),
            ('components', {}, 'components must be an array'),
            ('flows', [{}], 'invalid flows record fields'),
            ('components', self.inventory['components'] * 2, 'duplicate components id'),
        )
        for field, value, message in cases:
            with self.subTest(field=field, message=message):
                with self.assertRaisesRegex(ValueError, message):
                    diagram.validate_inventory({**self.inventory, field: value})
        for update, message in (({'status': []}, 'unknown status'),
                                ({'sources': ['../outside']}, 'repository-relative'),
                                ({'sources': ['docs/missing-source.md']}, 'repository-relative'),
                                ({'detail': 'line one\nline two'}, 'invalid component detail')):
            with self.subTest(update=update):
                broken = deepcopy(self.inventory)
                broken['components'][0].update(update)
                with self.assertRaisesRegex(ValueError, message):
                    diagram.validate_inventory(broken)

    def test_unknown_references_and_cycles_are_rejected(self):
        cases = (
            ('components', {'parent': 'missing'}, 'unknown parent'),
            ('components', {'parent': 'teacher'}, 'cyclic component placement'),
            ('flows', {'source': 'missing'}, 'unknown source component'),
            ('flows', {'target': 'missing'}, 'unknown target component'),
            ('flows', {'section': 'missing'}, 'unknown flow section'),
            ('flows', {'target': self.inventory['flows'][0]['source']}, 'flow endpoints must be distinct'),
        )
        for collection, update, message in cases:
            with self.subTest(update=update):
                broken = deepcopy(self.inventory)
                broken[collection][0].update(update)
                with self.assertRaisesRegex(ValueError, message):
                    diagram.validate_inventory(broken)

    def test_upload_requires_the_gateway_and_attendance_endpoints(self):
        upload = next(flow for flow in self.inventory['flows'] if flow['id'] == '08-upload')
        upload.update(source='glance', target='heat')
        with self.assertRaisesRegex(ValueError, '08-upload: expected endpoints gateway -> attendance, '
                                                'got glance -> heat'):
            diagram.validate_inventory(self.inventory)

    def test_recognition_requires_the_dedicated_worker_inside_the_cloud(self):
        recognition = next(node for node in self.inventory['components'] if node['id'] == 'recognition')
        recognition['parent'] = 'external'
        with self.assertRaisesRegex(ValueError, "recognition: expected parent 'inference', got 'external'"):
            diagram.validate_inventory(self.inventory)
        recognition['parent'] = 'inference'
        tenant = next(node for node in self.inventory['components'] if node['id'] == 'tenant')
        tenant['parent'] = 'external'
        with self.assertRaisesRegex(ValueError, "tenant: expected parent 'devstack', got 'external'"):
            diagram.validate_inventory(self.inventory)

    def test_invalid_cli_input_writes_no_diagrams(self):
        with TemporaryDirectory() as directory:
            inventory = Path(directory) / 'invalid.json'
            output = Path(directory) / 'out'
            inventory.write_text('{"version": 1, "version": 2}', encoding='utf-8')
            result = subprocess.run(
                [sys.executable, diagram.__file__, '--inventory', str(inventory),
                 '--output-dir', str(output)], capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn('duplicate JSON key: version', result.stderr)
            self.assertFalse(output.exists())

    def test_generation_is_byte_identical_when_records_are_reordered(self):
        expected = self.render(self.inventory)
        reordered = deepcopy(self.inventory)
        for items in (reordered['components'], reordered['flows']):
            items.reverse()
            for item in items:
                item['sources'].reverse()
        self.assertEqual(self.render(reordered), expected)
        self.assertEqual(self.render(self.inventory), expected)

    def test_artifacts_preserve_component_placement_and_flow_traceability(self):
        deployment, connections = map(ET.fromstring, self.render(self.inventory))
        components = {group.attrib['id']: group for group in deployment.findall('.//svg:g', NS)}
        flows = {group.attrib['id']: group for group in connections.findall('.//svg:g', NS)}
        self.assertEqual(components.keys(), {record['id'] for record in self.inventory['components']})
        self.assertEqual({node.get('data-status') for node in components.values()}, set(diagram.STATUS))
        for parent, children in {
            'openstack': {'keystone', 'nova', 'neutron', 'glance', 'swift', 'heat'},
            'swift': {'photos', 'references', 'models'},
            'k3s': {'control', 'general', 'inference'},
            'general': {'web', 'auth', 'students', 'attendance', 'notifications', 'postgres', 'kafka'},
            'inference': {'recognition', 'model-cache'},
            'postgres': {'postgres-volume'},
            'kafka': {'kafka-volume'},
        }.items():
            nested_ids = {node.get('id') for node in components[parent].findall('svg:g', NS)}
            self.assertTrue(children <= nested_ids, (parent, children - nested_ids))
        for expected in self.inventory['flows']:
            with self.subTest(flow=expected['id']):
                actual = flows[f'flow-{expected["id"]}']
                self.assertEqual(actual.get('data-source'), expected['source'])
                self.assertEqual(actual.get('data-target'), expected['target'])
                self.assertEqual(actual.get('data-status'), expected['status'])
                self.assertIsNotNone(actual.find('svg:polygon', NS))
                for source in expected['sources']:
                    self.assertIn(source, actual.findtext('svg:title', namespaces=NS))
        self.assertEqual(flows['flow-12-confirm'].get('data-source'), 'review')
        self.assertEqual(flows['flow-13-export'].get('data-source'), 'attendance')

    def test_kafka_arrows_match_catalogue_and_share_notifications_service(self):
        _, connections = map(ET.fromstring, self.render(self.inventory))
        groups = {node.get('id'): node for node in connections.findall('svg:g', NS)
                  if node.get('id', '').startswith('kafka-')}
        catalogue = json.loads((diagram.ROOT / diagram.CATALOGUE).read_text(encoding='utf-8'))['topics']
        self.assertEqual(groups.keys(), {f'kafka-{row["name"]}' for row in catalogue})
        for topic in catalogue:
            group = groups[f'kafka-{topic["name"]}']
            self.assertEqual([node.text for node in group.findall('svg:text', NS)],
                             [topic[key] for key in ('producer', 'name', 'consumer_group', 'dlq')])
            self.assertEqual(len(group.findall('svg:polygon', NS)), 3)
            if topic['consumer_group'].startswith('notifications'):
                self.assertEqual(group.get('data-consumer-service'), 'notifications')

    def validate_kafka_catalogue(self, catalogue):
        components, _ = diagram.validate_inventory(self.inventory)
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'topics.json'
            path.write_text(json.dumps(catalogue), encoding='utf-8')
            with patch.object(diagram, 'CATALOGUE', path):
                return diagram.kafka_routes(components)

    def test_kafka_routes_ignore_catalogue_order_and_reject_non_objects(self):
        catalogue = diagram.read_json(diagram.ROOT / diagram.CATALOGUE)
        reordered = {**catalogue, 'topics': catalogue['topics'][::-1]}
        self.assertEqual(self.validate_kafka_catalogue(reordered), self.validate_kafka_catalogue(catalogue))
        with self.assertRaisesRegex(ValueError, 'Kafka topic routes must be objects'):
            self.validate_kafka_catalogue({**catalogue, 'topics': ['photo.stored']})

    def test_missing_mandatory_kafka_routes_are_rejected(self):
        catalogue = diagram.read_json(diagram.ROOT / diagram.CATALOGUE)
        for topic in catalogue['topics']:
            with self.subTest(topic=topic['name']):
                incomplete = {**catalogue, 'topics': [row for row in catalogue['topics'] if row != topic]}
                with self.assertRaisesRegex(ValueError, f'missing mandatory Kafka routes: {topic["name"]}'):
                    self.validate_kafka_catalogue(incomplete)
        with self.assertRaisesRegex(ValueError, 'missing mandatory Kafka routes:'):
            self.validate_kafka_catalogue({**catalogue, 'topics': []})

    def test_misrouted_kafka_topics_are_rejected(self):
        for field, replacement in (('producer', 'auth'), ('consumer_group', 'attendance'),
                                   ('dlq', 'recognition.wrong.dlq')):
            with self.subTest(field=field):
                catalogue = diagram.read_json(diagram.ROOT / diagram.CATALOGUE)
                catalogue['topics'][0][field] = replacement
                with self.assertRaisesRegex(ValueError, 'photo.stored: expected Kafka route'):
                    self.validate_kafka_catalogue(catalogue)

    def test_unknown_kafka_consumer_is_rejected(self):
        catalogue = diagram.read_json(diagram.ROOT / diagram.CATALOGUE)
        catalogue['topics'][0]['consumer_group'] = 'unknown'
        with self.assertRaisesRegex(ValueError, 'unknown Kafka producer or consumer'):
            self.validate_kafka_catalogue(catalogue)
