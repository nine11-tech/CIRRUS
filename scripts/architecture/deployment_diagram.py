"""Render offline S04-17 diagrams from a synthetic inventory and the Kafka catalogue."""
import argparse
import json
from pathlib import Path
import re
import textwrap
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / 'apps/web/architecture/S04-17-inventory.synthetic.json'
CATALOGUE = 'infrastructure/kafka/topics.json'
DLQ_SCHEMA = 'contracts/kafka/v1/delivery.failed.schema.json'

STATUS = {
    'configured': ('#e0f2ec', '#13634e', 'Configured in repository'),
    'planned': ('#e9edfc', '#38498c', 'Planned target'),
    'synthetic': ('#fff1d8', '#805116', 'Synthetic example'),
    'unavailable': ('#fae8ea', '#8b3944', 'Unavailable in this sample'),
}
SECTIONS = {
    'application': 'Authorized session, roster and human review',
    'data': 'Private storage and workload access',
    'provisioning': 'Provisioning and guest lifecycle',
    'operations': 'Build, security and operational limits',
}
CONSUMERS = {
    'attendance': 'attendance',
    'recognition': 'recognition',
    'notifications-dispatch': 'notifications',
    'notifications-delivery': 'notifications',
}
# Diagram IDs for the logical boundaries in the S01-17 Draw.io deployment
# view, the S01-16 single-host plan and ADR 0005. Heat defines the three Nova
# guests. The gateway's tenant placement describes its trust boundary.
REQUIRED_PLACEMENTS = {
    component: parent
    for parent, children in {
        None: ('external', 'host'),
        'external': ('teacher', 'administration', 'provisioning'),
        'provisioning': ('terraform', 'ci', 'docker', 'release'),
        'host': ('ha', 'devstack'),
        'devstack': ('openstack', 'tenant'),
        'openstack': ('keystone', 'nova', 'neutron', 'glance', 'swift', 'heat'),
        'swift': ('photos', 'references', 'models'),
        'tenant': ('gateway', 'tls', 'secrets', 'privacy', 'k3s'),
        'k3s': ('control', 'general', 'inference', 'autoscaling'),
        'general': ('web', 'auth', 'students', 'attendance', 'notifications', 'review',
                    'postgres', 'kafka', 'observability'),
        'postgres': ('postgres-volume',),
        'kafka': ('kafka-volume',),
        'inference': ('recognition', 'model-cache'),
    }.items()
    for component in children
}
REQUIRED_FLOWS = {
    # S01-17 functional view, HTTP v1 contracts and attendance rules.
    '01-browser': ('teacher', 'web'),
    '02-iam': ('gateway', 'auth'),
    '03-keystone': ('auth', 'keystone'),
    '04-roster-import': ('administration', 'gateway'),
    '04-students-import': ('gateway', 'students'),
    '05-roster-lookup': ('gateway', 'students'),
    '06-session': ('web', 'gateway'),
    '07-bind-roster': ('attendance', 'students'),
    '08-upload': ('gateway', 'attendance'),
    '09-job': ('gateway', 'recognition'),
    '10-result': ('attendance', 'recognition'),
    '11-review': ('attendance', 'review'),
    '12-confirm': ('review', 'attendance'),
    '13-export': ('attendance', 'web'),
    '14-status': ('gateway', 'notifications'),

    # Swift object contract, reference enrollment, PostgreSQL ownership and ADR 0005.
    '01-session-object': ('attendance', 'photos'),
    '02-worker-photo': ('recognition', 'photos'),
    '03-reference-enrollment': ('recognition', 'references'),
    '04-worker-reference': ('recognition', 'references'),
    '05-reference-index': ('recognition', 'students'),
    '06-model-fetch': ('models', 'model-cache'),
    '07-inference': ('model-cache', 'recognition'),
    '08-students-sql': ('students', 'postgres'),
    '09-recognition-sql': ('recognition', 'postgres'),
    '10-attendance-sql': ('attendance', 'postgres'),
    '11-notifications-sql': ('notifications', 'postgres'),
    '12-postgres-volume': ('postgres', 'postgres-volume'),
    '13-kafka-volume': ('kafka', 'kafka-volume'),
    '14-devstack-iam': ('swift', 'keystone'),

    # S01-17 deployment view, Terraform modules, Heat template and ADR 0005.
    '01-operator': ('provisioning', 'terraform'),
    '02-network': ('terraform', 'neutron'),
    '03-image': ('terraform', 'glance'),
    '04-swift': ('terraform', 'swift'),
    '05-heat': ('terraform', 'heat'),
    '06-nova': ('heat', 'nova'),
    '07-attach': ('nova', 'neutron'),
    '08-boot': ('nova', 'glance'),
    '09-control': ('nova', 'control'),
    '10-general': ('nova', 'general'),
    '11-inference': ('nova', 'inference'),
    '12-provisioning-iam': ('terraform', 'keystone'),
    '13-general-join': ('general', 'control'),
    '14-recognition-join': ('inference', 'control'),

    # Foundation CI, single-host operations plan and security requirements.
    '01-build': ('ci', 'docker'),
    '02-schedule': ('docker', 'k3s'),
    '03-deploy': ('release', 'k3s'),
    '04-telemetry-general': ('general', 'observability'),
    '05-telemetry-worker': ('recognition', 'observability'),
    '06-scale-signal': ('kafka', 'autoscaling'),
    '07-scale': ('autoscaling', 'recognition'),
    '08-ha': ('host', 'ha'),
    '09-tls': ('tls', 'gateway'),
    '10-secrets': ('secrets', 'k3s'),
    '11-privacy': ('privacy', 'review'),
}
# Producer assignments in contracts/README.md, independent of the topic catalogue.
KAFKA_PRODUCERS = {
    'photo.stored': 'attendance',
    'recognition.completed': 'recognition',
    'attendance.generated': 'attendance',
    'notification.requested': 'notifications',
}
ID = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
COMPONENT_FIELDS = {'id', 'parent', 'label', 'status', 'detail', 'sources'}
FLOW_FIELDS = {'id', 'section', 'source', 'target', 'label', 'status', 'sources'}
WIDTH = 1560
MARGIN = 36


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_object)


def valid_text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value == value.strip() and value.isprintable())


def local_source(value):
    if not valid_text(value, 240):
        return False
    path = Path(value)
    return (not path.is_absolute() and '..' not in path.parts
            and (ROOT / path).resolve().is_relative_to(ROOT) and (ROOT / path).is_file())


def records(items, name, fields, required):
    if not isinstance(items, list):
        raise ValueError(f'{name} must be an array')
    indexed = {}
    for record in items:
        if not isinstance(record, dict) or record.keys() != fields:
            raise ValueError(f'invalid {name} record fields: expected {", ".join(sorted(fields))}')
        key = record['id']
        if not valid_text(key, 64) or not ID.fullmatch(key):
            raise ValueError(f'invalid {name} id: {key!r}')
        if key in indexed:
            raise ValueError(f'duplicate {name} id: {key}')
        if not valid_text(record['label'], 100):
            raise ValueError(f'{key}: invalid label')
        if not isinstance(record['status'], str) or record['status'] not in STATUS:
            raise ValueError(f'{key}: unknown status')
        sources = record['sources']
        if not isinstance(sources, list) or not sources or not all(map(local_source, sources)):
            raise ValueError(f'{key}: expected existing repository-relative source files')
        indexed[key] = record
    missing = required.keys() - indexed.keys()
    if missing:
        raise ValueError(f'missing required {name}: {", ".join(sorted(missing))}')
    return dict(sorted(indexed.items()))


def validate_inventory(raw):
    if (not isinstance(raw, dict) or raw.keys() != {'version', 'kind', 'components', 'flows'}
            or type(raw['version']) is not int or raw['version'] != 1
            or raw['kind'] != 'synthetic'):
        raise ValueError('expected a version 1 synthetic deployment inventory')
    components = records(raw['components'], 'components', COMPONENT_FIELDS, REQUIRED_PLACEMENTS)
    flows = records(raw['flows'], 'flows', FLOW_FIELDS, REQUIRED_FLOWS)
    for key, component in components.items():
        if not valid_text(component['detail'], 240):
            raise ValueError(f'{key}: invalid component detail')
        parent = component['parent']
        if parent is not None and (not isinstance(parent, str) or parent not in components):
            raise ValueError(f'{key}: unknown parent {parent!r}')
    for key in components:
        ancestors = {key}
        parent = components[key]['parent']
        while parent is not None:
            if parent in ancestors:
                raise ValueError(f'{key}: cyclic component placement')
            ancestors.add(parent)
            parent = components[parent]['parent']
    for key, expected_parent in REQUIRED_PLACEMENTS.items():
        parent = components[key]['parent']
        if parent != expected_parent:
            raise ValueError(f'{key}: expected parent {expected_parent!r}, got {parent!r}')
    for key, flow in flows.items():
        if not isinstance(flow['section'], str) or flow['section'] not in SECTIONS:
            raise ValueError(f'{key}: unknown flow section')
        for endpoint in ('source', 'target'):
            node = flow[endpoint]
            if not isinstance(node, str) or node not in components:
                raise ValueError(f'{key}: unknown {endpoint} component {node!r}')
        if flow['source'] == flow['target']:
            raise ValueError(f'{key}: flow endpoints must be distinct')
    for key, (source, target) in REQUIRED_FLOWS.items():
        flow = flows[key]
        if (flow['source'], flow['target']) != (source, target):
            raise ValueError(f'{key}: expected endpoints {source} -> {target}, '
                             f'got {flow["source"]} -> {flow["target"]}')
    return components, flows


def kafka_routes(components):
    routes = read_json(ROOT / CATALOGUE)['topics']
    if not isinstance(routes, list):
        raise ValueError('expected Kafka topic routes')
    # As in scripts/kafka/events.py, the DLQ schema maps each required business
    # topic to its consumer group. The diagram only needs the route projection.
    rules = read_json(ROOT / DLQ_SCHEMA)['properties']['payload']['allOf']
    expected_groups = {rule['if']['properties']['source_topic']['const']:
                       rule['then']['properties']['consumer']['const'] for rule in rules}
    if expected_groups.keys() != KAFKA_PRODUCERS.keys():
        raise ValueError('Kafka producer mapping does not cover the v1 DLQ contract')
    names = set()
    topics = set()
    for route in routes:
        if not isinstance(route, dict):
            raise ValueError('Kafka topic routes must be objects')
        topic, dlq = route['name'], route['dlq']
        producer, group = route['producer'], route['consumer_group']
        for name in (topic, dlq):
            if not valid_text(name, 64) or name in names:
                raise ValueError(f'invalid or duplicate Kafka topic: {name!r}')
            names.add(name)
        if producer not in components or CONSUMERS.get(group) not in components:
            raise ValueError(f'{topic}: unknown Kafka producer or consumer {producer}/{group}')
        if topic not in expected_groups:
            raise ValueError(f'{topic}: unexpected Kafka route')
        expected_group = expected_groups[topic]
        expected_dlq = f'{topic}.{expected_group}.dlq'
        expected_producer = KAFKA_PRODUCERS[topic]
        if (producer, group, dlq) != (expected_producer, expected_group, expected_dlq):
            raise ValueError(f'{topic}: expected Kafka route {expected_producer} -> {expected_group}'
                             f' -> {expected_dlq}, got {producer} -> {group} -> {dlq}')
        topics.add(topic)
    missing = expected_groups.keys() - topics
    if missing:
        raise ValueError(f'missing mandatory Kafka routes: {", ".join(sorted(missing))}')
    return sorted(routes, key=lambda route: route['name'])


def element(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {key.replace('_', '-'): str(value) for key, value in attrs.items()})


def text(parent, x, y, value, size=17, fill='#19283b', **attrs):
    element(parent, 'text', x=x, y=y, font_size=size, fill=fill, **attrs).text = value


def wrapped(value, width, size):
    return textwrap.wrap(value, width=int(width / (size * 0.66)))


def rect(parent, x, y, width, height, fill, stroke='none'):
    return element(parent, 'rect', x=x, y=y, width=width, height=height, rx=10,
                   fill=fill, stroke=stroke)


def arrow(parent, x1, x2, y, color='#526b85'):
    # Polygon arrowheads avoid SVG marker support differences in local PNG exporters.
    element(parent, 'line', x1=x1, x2=x2 - 9, y1=y, y2=y, stroke=color, stroke_width=2)
    element(parent, 'polygon', points=f'{x2},{y} {x2-10},{y-5} {x2-10},{y+5}', fill=color)


def diagram(title, subtitle):
    root = ET.Element('svg', {'xmlns': 'http://www.w3.org/2000/svg', 'width': str(WIDTH),
                              'font-family': 'DejaVu Sans, sans-serif', 'role': 'img'})
    element(root, 'title').text = title
    background = element(root, 'rect', width=WIDTH, fill='#f7f9fc')
    text(root, MARGIN, 38, 'CIRRUS  /  S04-17 PRELIMINARY', 16, '#345b76', font_weight=700)
    text(root, MARGIN, 89, title, 39, font_weight=700)
    text(root, MARGIN, 124, subtitle, 19)
    text(root, MARGIN, 159, 'SYNTHETIC SAMPLE  /  DEPLOYMENT UNVERIFIED', 16, '#805116', font_weight=700)
    for index, (color, ink, label) in enumerate(STATUS.values()):
        x = MARGIN + index * 369
        rect(root, x, 177, 345, 29, color)
        text(root, x + 10, 197, label, 15, ink)
    return root, background


def finish(root, background, height):
    root.set('height', str(height))
    root.set('viewBox', f'0 0 {WIDTH} {height}')
    background.set('height', str(height))
    ET.indent(root)
    return ET.tostring(root, encoding='utf-8', xml_declaration=True) + b'\n'


def component_card(parent, component, children, x, y, width):
    color, ink, _ = STATUS[component['status']]
    group = element(parent, 'g', id=component['id'], data_status=component['status'])
    element(group, 'title').text = 'Sources: ' + ', '.join(sorted(component['sources']))
    frame = rect(group, x, y, width, 0, color, ink)
    text(group, x + width - 17, y + 27, component['status'].upper(), 12, ink,
         font_weight=700, text_anchor='end')
    heading = wrapped(component['label'], width - 147, 20)
    detail = wrapped(component['detail'], width - 36, 15)
    cursor = y + 29
    for line in heading:
        text(group, x + 18, cursor, line, 20, ink, font_weight=700)
        cursor += 24
    for line in detail:
        text(group, x + 18, cursor, line, 15)
        cursor += 19

    nested = children.get(component['id'], [])
    leaves = [item for item in nested if item['id'] not in children]
    boundaries = [item for item in nested if item['id'] in children]
    if nested:
        cursor += 8
    inner = width - 36
    columns = max(1, min(3, inner // 370))
    card_width = (inner - (columns - 1) * 12) // columns
    for start in range(0, len(leaves), columns):
        row = leaves[start:start + columns]
        cursor = max(component_card(group, item, children,
                                    x + 18 + index * (card_width + 12), cursor, card_width)
                     for index, item in enumerate(row)) + 9
    for item in boundaries:
        cursor = component_card(group, item, children, x + 18, cursor, inner) + 9
    end = cursor + 4
    frame.set('height', str(end - y))
    return end


def deployment_svg(components):
    root, background = diagram('Deployment topology',
                               'Trust boundaries, service ownership and workload placement')
    children = {}
    for component in components.values():
        children.setdefault(component['parent'], []).append(component)
    y = 230
    for component in children[None]:
        y = component_card(root, component, children, MARGIN, y, WIDTH - 2 * MARGIN) + 14
    return finish(root, background, y + 18)


def flow_row(parent, flow, components, y):
    color, ink, _ = STATUS[flow['status']]
    group = element(parent, 'g', id=f'flow-{flow["id"]}', data_status=flow['status'],
                    data_source=flow['source'], data_target=flow['target'])
    element(group, 'title').text = 'Sources: ' + ', '.join(sorted(flow['sources']))
    left = MARGIN
    right = WIDTH - MARGIN - 310
    frame = rect(group, left, y, WIDTH - 2 * MARGIN, 48, '#ffffff', '#dce4ed')
    label = wrapped(flow['label'], right - left - 488, 17)
    start = wrapped(components[flow['source']]['label'], 280, 17)
    end = wrapped(components[flow['target']]['label'], 280, 17)
    height = max(48, 20 + 20 * max(len(start), len(end), len(label)))
    frame.set('height', str(height))
    rect(group, left + 3, y + 3, 306, height - 6, color)
    rect(group, right + 1, y + 3, 306, height - 6, color)
    for x, lines, fill, weight in ((left + 15, start, ink, 700),
                                   (left + 329, label, '#19283b', 400),
                                   (right + 14, end, ink, 700)):
        baseline = y + (height - 20 * len(lines)) // 2 + 16
        for index, line in enumerate(lines):
            text(group, x, baseline + 20 * index, line, 17, fill, font_weight=weight)
    text(group, right - 50, y + height // 2 + 4, flow['status'].upper(), 11, ink,
         font_weight=700, text_anchor='end')
    arrow(group, right - 36, right - 4, y + height // 2, ink)
    return y + height + 5


def kafka_panel(root, routes, y):
    text(root, MARGIN, y, 'Kafka routes and dead-letter topics', 23, font_weight=700)
    text(root, MARGIN, y + 27,
         'Configured catalogue · v1 correlations, references and limited metadata · no images, embeddings or credentials', 17)
    text(root, MARGIN, y + 50,
         'Consumers send a minimized delivery.failed envelope to their DLQ on invalid input or exhausted retry.', 17)
    text(root, MARGIN, y + 73,
         'Confirmed Swift write precedes photo.stored. Human finalization precedes attendance.generated.', 17)
    columns = (('Producer', 210), ('Business topic', 290), ('Consumer group', 321), ('Consumer DLQ', 550))
    x = MARGIN
    for heading, width in columns:
        text(root, x + 12, y + 107, heading, 15, '#345b76', font_weight=700)
        x += width + 34
    y += 117
    for route in routes:
        group = element(root, 'g', id=f'kafka-{route["name"]}', data_status='configured',
                        data_consumer_service=CONSUMERS[route['consumer_group']])
        element(group, 'title').text = (
            f'{CATALOGUE}, contracts/kafka/v1/{route["name"]}.schema.json, {DLQ_SCHEMA}'
        )
        x = MARGIN
        values = (route['producer'], route['name'], route['consumer_group'], route['dlq'])
        for index, (value, (_, width)) in enumerate(zip(values, columns, strict=True)):
            rect(group, x, y, width, 39, '#e0f2ec')
            text(group, x + 12, y + 25, value, 16, '#13634e', font_weight=700)
            if index < len(columns) - 1:
                arrow(group, x + width + 3, x + width + 31, y + 19)
            x += width + 34
        y += 46
    return y


def connections_svg(components, flows, routes):
    root, background = diagram('Communication and security flows',
                               'Directed requests, event delivery, provisioning and operational dependencies')
    y = 254
    for section, title in SECTIONS.items():
        text(root, MARGIN, y, title, 23, font_weight=700)
        y += 16
        for flow in flows.values():
            if flow['section'] == section:
                y = flow_row(root, flow, components, y)
        y += 42
    y = kafka_panel(root, routes, y)
    return finish(root, background, y + 30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, default=SAMPLE)
    parser.add_argument('--output-dir', type=Path, default=ROOT / '.local/S04-17')
    args = parser.parse_args()
    try:
        components, flows = validate_inventory(read_json(args.inventory))
        routes = kafka_routes(components)
        diagrams = {'deployment.svg': deployment_svg(components),
                    'connections.svg': connections_svg(components, flows, routes)}
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for name, content in diagrams.items():
            (args.output_dir / name).write_bytes(content)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f'deployment diagram: {error}\n')


if __name__ == '__main__':
    main()
