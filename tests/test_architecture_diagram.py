"""S01-17: the functional diagram's Kafka table matches the S02-11 topic catalogue.

The "Kafka events and consumer failure paths" section of apps/web/architecture/functional.drawio
and its exported functional.svg each carry one row per business topic: producer, topic,
consumer group and consumer DLQ. infrastructure/kafka/topics.json is the source of truth.
Rows are found by content and geometry (the section title, the column headers and the row
boxes inside the section), not by cell IDs, so a redraw that keeps the table keeps passing.
"""
import json
from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DRAWIO = ROOT / 'apps/web/architecture/functional.drawio'
SVG = ROOT / 'apps/web/architecture/functional.svg'
CATALOGUE = ROOT / 'infrastructure/kafka/topics.json'

SECTION_TITLE = 'Kafka events and consumer failure paths'
HEADERS = ('PRODUCER', 'BUSINESS TOPIC', 'CONSUMER GROUP', 'CONSUMER DEAD-LETTER TOPIC')
SVG_NS = '{http://www.w3.org/2000/svg}'


def catalogue_rows(text):
    """(producer, topic, consumer_group, dlq) for every topic in the catalogue."""
    return {(t['producer'], t['name'], t['consumer_group'], t['dlq'])
            for t in json.loads(text)['topics']}


def as_row(cells, source):
    """Turn four cell labels into a catalogue tuple; the producer label is prose that starts
    with the producer's service name (for example "attendance after Swift write")."""
    if len(cells) != 4 or not all(cells):
        raise AssertionError(f'{source}: Kafka row has cells {cells!r}, expected 4 non-empty')
    producer_label, topic, group, dlq = cells
    return (producer_label.split()[0], topic, group, dlq)


def check_headers(headers, source):
    if tuple(headers) != HEADERS:
        raise AssertionError(f'{source}: Kafka table headers are {headers!r}, expected {HEADERS!r}')


def drawio_rows(text, source='functional.drawio'):
    cells = list(ET.fromstring(text).iter('mxCell'))
    children = {}
    for cell in cells:
        children.setdefault(cell.get('parent'), []).append(cell)

    def x_of(cell):
        geometry = cell.find('mxGeometry')
        return float(geometry.get('x', 0)) if geometry is not None else 0.0

    def is_text(cell):
        return cell.get('vertex') == '1' and (cell.get('style') or '').startswith('text;')

    titles = [c for c in cells if is_text(c) and c.get('value') == SECTION_TITLE]
    if len(titles) != 1:
        raise AssertionError(f'{source}: expected one "{SECTION_TITLE}" title, found {len(titles)}')
    section = titles[0].get('parent')
    direct = children.get(section, [])
    check_headers([c.get('value') for c in sorted(
        (c for c in direct if is_text(c) and c.get('value') in HEADERS), key=x_of)], source)
    rows = []
    for box in direct:
        texts = sorted((c for c in children.get(box.get('id'), []) if is_text(c)), key=x_of)
        if box.get('vertex') == '1' and texts:
            rows.append(as_row([(c.get('value') or '').strip() for c in texts], source))
    return rows


def svg_rows(text, source='functional.svg'):
    root = ET.fromstring(text)
    texts = []
    for node in root.iter(f'{SVG_NS}text'):
        if node.get('x') is None or node.get('y') is None:
            continue  # multi-line labels positioned by their <tspan>s; never table cells
        texts.append((float(node.get('x')), float(node.get('y')), ''.join(node.itertext()).strip()))
    rects = []
    for node in root.iter(f'{SVG_NS}rect'):
        x, y = float(node.get('x')), float(node.get('y'))
        rects.append((x, y, x + float(node.get('width')), y + float(node.get('height'))))

    def inside(point, box):
        return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]

    def area(box):
        return (box[2] - box[0]) * (box[3] - box[1])

    titles = [t for t in texts if t[2] == SECTION_TITLE]
    if len(titles) != 1:
        raise AssertionError(f'{source}: expected one "{SECTION_TITLE}" title, found {len(titles)}')
    holders = [r for r in rects if inside(titles[0], r)]
    if not holders:
        raise AssertionError(f'{source}: no box around the "{SECTION_TITLE}" section')
    section = min(holders, key=area)
    header_texts = sorted(t for t in texts if inside(t, section) and t[2] in HEADERS)
    check_headers([t[2] for t in header_texts], source)
    header_y = max(t[1] for t in header_texts)
    row_boxes = [r for r in rects if r != section and r[1] > header_y
                 and inside(r[:2], section) and inside(r[2:], section)]
    rows = []
    for box in sorted(row_boxes, key=lambda r: r[1]):
        cells = sorted(t for t in texts if inside(t, box))
        if cells:
            rows.append(as_row([t[2] for t in cells], source))
    return rows


class KafkaDiagramDrift(unittest.TestCase):
    def assert_matches(self, rows, expected, source):
        self.assertEqual(len(rows), len(set(rows)), f'{source}: duplicate Kafka rows {rows!r}')
        missing = sorted(expected - set(rows))
        extra = sorted(set(rows) - expected)
        self.assertFalse(missing or extra,
                         f'{source} drifted from infrastructure/kafka/topics.json:\n'
                         f'  missing from diagram: {missing}\n  not in catalogue: {extra}')

    def setUp(self):
        self.catalogue = CATALOGUE.read_text(encoding='utf-8')
        self.drawio = DRAWIO.read_text(encoding='utf-8')
        self.svg = SVG.read_text(encoding='utf-8')
        self.expected = catalogue_rows(self.catalogue)

    def test_catalogue_is_not_empty(self):
        self.assertGreaterEqual(len(self.expected), 1)

    def test_drawio_table_matches_catalogue(self):
        self.assert_matches(drawio_rows(self.drawio), self.expected, 'functional.drawio')

    def test_svg_table_matches_catalogue(self):
        self.assert_matches(svg_rows(self.svg), self.expected, 'functional.svg')

    # The checks above must notice drift. These cases prove it on mutated in-memory copies,
    # picking their targets from the catalogue so a consistent rename does not break them.
    def assert_drift_detected(self, catalogue=None, drawio=None, svg=None):
        expected = catalogue_rows(catalogue or self.catalogue)
        with self.assertRaises(AssertionError):
            self.assert_matches(drawio_rows(drawio or self.drawio), expected, 'mutated copy')
            self.assert_matches(svg_rows(svg or self.svg), expected, 'mutated copy')

    def mutate(self, text, old, new):
        self.assertIn(old, text)
        return text.replace(old, new)

    def test_detects_renamed_topic_group_or_dlq(self):
        _, topic, group, dlq = sorted(self.expected)[-1]
        for value in (topic, group, dlq):
            renamed = value + '-renamed'
            with self.subTest(value=value, file='topics.json'):
                self.assert_drift_detected(
                    catalogue=self.mutate(self.catalogue, f'"{value}"', f'"{renamed}"'))
            with self.subTest(value=value, file='functional.drawio'):
                self.assert_drift_detected(
                    drawio=self.mutate(self.drawio, f'value="{value}"', f'value="{renamed}"'))
            with self.subTest(value=value, file='functional.svg'):
                self.assert_drift_detected(svg=self.mutate(self.svg, f'>{value}<', f'>{renamed}<'))

    def test_detects_wrong_producer(self):
        producers = sorted({row[0] for row in self.expected})
        self.assertGreater(len(producers), 1)
        row = next(r for r in drawio_rows(self.drawio) if r[0] == producers[0])
        rows = [(producers[1],) + row[1:] if r == row else r for r in drawio_rows(self.drawio)]
        with self.assertRaises(AssertionError):
            self.assert_matches(rows, self.expected, 'mutated copy')

    def test_detects_removed_row(self):
        topic = sorted(self.expected)[-1][1]
        # drawio: detach the row's cells from their row box.
        box = next(c.get('parent') for c in ET.fromstring(self.drawio).iter('mxCell')
                   if c.get('value') == topic)
        self.assert_drift_detected(drawio=self.mutate(self.drawio, f'parent="{box}"', 'parent="detached"'))
        # svg: drop the row's text cells, leaving an empty row box.
        y = ET.fromstring(self.svg).find(f".//{SVG_NS}text[.='{topic}']").get('y')
        lines = self.svg.splitlines(keepends=True)
        kept = [line for line in lines if not ('<text' in line and f'y="{y}"' in line)]
        self.assertEqual(len(lines) - len(kept), 4)
        self.assert_drift_detected(svg=''.join(kept))


if __name__ == '__main__':
    unittest.main()
