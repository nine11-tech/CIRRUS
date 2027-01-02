"""S03-24: the burst collector against a fake cluster (no kubectl, no Kafka)."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest

from scripts.checks import burst_evidence
from scripts.kubernetes import burst_collect as collector

SESSION = 'burst-session-1'
T0 = datetime(2030, 1, 3, 19, 0, 0, tzinfo=timezone.utc).timestamp()
TABLE = '''
Consumer group 'recognition' has no active members.

GROUP           TOPIC           PARTITION  CURRENT-OFFSET  LOG-END-OFFSET  LAG             CONSUMER-ID     HOST            CLIENT-ID
recognition     photo.stored    0          {0}             {1}             {2}             -               -               -
recognition     photo.stored    1          4               4               0               -               -               -
recognition     photo.stored    2          4               4               0               -               -               -
recognition     photo.stored    3          4               4               0               -               -               -
recognition     photo.stored    4          4               4               0               -               -               -
recognition     photo.stored    5          4               4               0               -               -               -
'''


def table(lag):
    return TABLE.format(4, 4 + lag, lag)


def event(event_id, payload):
    return {'event_id': event_id, 'event_type': 'x', 'payload': payload}


def line(ms, body):
    return f'CreateTime:{ms}\t{json.dumps(body)}'


class FakeCluster:
    """Lag and Ready replicas follow a script; topics hold a burst of `photos` photos."""

    def __init__(self, lags, ready, photos=36, drop=(), dlq=(), finalized=False, other_session=True, stray=(),
                 unpublished=(), outcome='completed'):
        self.outcome = outcome    # what the worker publishes: 'incomplete' for faceless photos
        self.lags, self.readies, self.calls = list(lags), list(ready), 0
        self.photos, self.drop, self.dlq, self.finalized, self.other = photos, set(drop), set(dlq), finalized, other_session
        self.unpublished = set(unpublished)   # acknowledged by Attendance, never published by its outbox
        self.stray = stray    # ms after started_at of DLQ records that name no photo.stored event

    def lag(self, partitions):
        self.calls += 1
        return self.lags.pop(0) if len(self.lags) > 1 else self.lags[0]

    def ready(self):
        return self.readies.pop(0) if len(self.readies) > 1 else self.readies[0]

    def scaler(self):
        return burst_evidence.reviewed_scaler()

    def records(self, topic):
        base = int((T0 + 30) * 1000)
        ids = [f'burst-photo-{i:02d}' for i in range(1, self.photos + 1)]
        if topic == 'photo.stored':
            rows = [(base + i * 1000, event(f'ev-{p}', {'session_id': SESSION, 'photo_id': p}))
                    for i, p in enumerate(ids) if p not in self.unpublished]
            if self.other:
                rows.append((base - 99_000, event('ev-old', {'session_id': 'earlier', 'photo_id': 'old-1'})))
            return rows
        if topic == 'recognition.completed':
            return [(base + 10_000 + i * 3000, event(f'rc-{p}', {'session_id': SESSION, 'outcome': self.outcome,
                                                                  'job_id': collector.stable_id('job', p)}))
                    for i, p in enumerate(ids) if p not in self.drop and p not in self.dlq]
        if topic == 'photo.stored.recognition.dlq':
            return ([(base + 20_000, event(f'dl-{p}', {'source_event_id': f'ev-{p}'})) for p in sorted(self.dlq)]
                    + [(base + ms, event(f'dl-stray-{ms}', {'source_event_id': 'not-a-burst-event'}))
                       for ms in self.stray])
        if topic == 'attendance.generated':
            return [(base + 60_000, event('ag-1', {'session_id': SESSION}))] if self.finalized else []
        raise AssertionError(topic)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


# The uploader's record of the 201 responses: one per photo, a second apart from started_at.
UPLOADS = [{'photo_id': f'burst-photo-{i:02d}', 'session_id': SESSION,
            'at': datetime.fromtimestamp(T0 + 30 + i - 1, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
           for i in range(1, 37)]
def complete(rows, **body):
    """An uploads file as a finished uploader run writes it: marked complete after its last 201."""
    return {'uploads': rows, 'complete': True, 'completed_at': COMPLETED_AT, **body}


COMPLETED_AT = datetime.fromtimestamp(T0 + 30 + 36, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
LAGS = [0, 0, 0, 14, 30, 33, 27, 18, 9, 3, 0, 0, 0, 0]
READY = [1, 1, 1, 1, 1, 3, 3, 3, 3, 3, 3, 3, 3, 3]


class BurstCollectTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='cirrus-burst-collect-')
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.export = self.folder / 'export.csv'
        self.export.write_bytes(burst_evidence.GOLDEN.read_bytes())
        self.uploads = self.folder / 'uploads.json'
        self.write_uploads(UPLOADS)

    def write_uploads(self, rows):
        self.uploads.write_text(json.dumps(complete(rows)), encoding='utf-8')

    def argv(self, **extra):
        args = {'--sessions': SESSION, '--photos': '36', '--rate': '60', '--timeout': '600',
                '--commit': 'e' * 40, '--host-id': 'designated-host-1', '--export': str(self.export),
                '--uploads': str(self.uploads), '--out': str(self.folder / 'capture.json'), '--baseline': '3'}
        args.update(extra)
        return [part for pair in args.items() for part in pair]

    def collect(self, cluster, **extra):
        clock = Clock()
        with redirect_stdout(io.StringIO()):
            code = collector.main(self.argv(**extra), cluster=cluster, clock=clock, sleep=clock.sleep)
        return code, json.loads((self.folder / 'capture.json').read_text()) if code != 2 else None

    def test_job_ids_match_the_recognition_worker(self):
        from services.recognition.worker import _stable_id
        for photo in ('burst-photo-01', 'p-ü'):
            self.assertEqual(collector.stable_id('job', photo), _stable_id('job', photo))

    def test_a_clean_burst_is_collected_and_passes(self):
        code, capture = self.collect(FakeCluster(LAGS, READY), **{'--record': str(self.folder / 'r.json')})
        self.assertEqual(code, 0)
        self.assertEqual(capture['origin'], 'designated-host')
        self.assertEqual(len(capture['accepted']), 36)
        self.assertEqual(capture['plan']['started_at'], '2030-01-03T19:00:30Z')
        self.assertEqual([s['lag'] for s in capture['samples']][:3], [0, 0, 0])
        self.assertEqual(capture['samples'][-4:], [{'at': s['at'], 'lag': 0, 'ready_replicas': 3}
                                                   for s in capture['samples'][-4:]])
        self.assertNotIn('old-1', {a['photo_id'] for a in capture['accepted']})
        self.assertEqual(json.loads((self.folder / 'r.json').read_text())['completed_jobs'], 36)

    def test_a_faceless_burst_passes_only_when_the_plan_expects_incomplete(self):
        record = self.folder / 'r.json'
        code, capture = self.collect(FakeCluster(LAGS, READY, outcome='incomplete'),
                                     **{'--expected-outcome': 'incomplete', '--record': str(record)})
        self.assertEqual(code, 0)
        self.assertEqual(capture['plan']['expected_outcome'], 'incomplete')
        self.assertEqual({o['outcome'] for o in capture['outcomes']}, {'incomplete'})
        self.assertEqual(json.loads(record.read_text())['completed_jobs'], 36)

    def test_a_faceless_burst_fails_the_default_plan(self):
        # The #61 rehearsal: faceless photos, collected without --expected-outcome.
        code, capture = self.collect(FakeCluster(LAGS, READY, outcome='incomplete'))
        self.assertEqual(code, 1)
        self.assertEqual(capture['plan']['expected_outcome'], 'completed')
        self.assertIn('36 photo(s) ended "incomplete"; the plan expects "completed" for every photo, '
                      'e.g. burst-photo-01', burst_evidence.check(capture)[0])

    def test_a_dead_lettered_photo_fails_a_faceless_plan(self):
        code, _ = self.collect(FakeCluster(LAGS, READY, outcome='incomplete', dlq={'burst-photo-09'}),
                               **{'--expected-outcome': 'incomplete'})
        self.assertEqual(code, 1)

    def test_the_expected_outcome_is_limited_to_terminal_processed_outcomes(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit), \
                redirect_stderr(io.StringIO()):
            collector.parse_args(self.argv(**{'--expected-outcome': 'failed'}))

    def test_a_rehearsal_is_marked_as_a_fixture(self):
        code, capture = self.collect(FakeCluster(LAGS, READY), **{'--origin': 'fixture'})
        self.assertEqual((code, capture['origin']), (0, 'fixture'))

    def test_ready_replicas_and_the_scaler_come_from_kubectl(self):
        manifest = (burst_evidence.MANIFEST).read_text()
        answers = {'deployment': ['{"status": {"readyReplicas": 2}}', '{"status": {}}'], 'scaledobject': [manifest]}
        cluster = collector.Cluster(run=lambda argv: answers[argv[4]].pop(0))
        self.assertEqual((cluster.ready(), cluster.ready()), (2, 0))
        self.assertEqual(cluster.scaler(), burst_evidence.reviewed_scaler())
        with self.assertRaisesRegex(collector.ClusterError, 'did not return JSON'):
            collector.Cluster(run=lambda argv: 'Error').ready()

    def test_a_lost_photo_fails_the_check(self):
        code, capture = self.collect(FakeCluster(LAGS, READY, drop={'burst-photo-05'}))
        self.assertEqual(code, 1)
        self.assertEqual(len(capture['outcomes']), 35)

    def test_a_dead_lettered_photo_is_mapped_back_and_fails(self):
        code, capture = self.collect(FakeCluster(LAGS, READY, dlq={'burst-photo-09'}))
        self.assertEqual(code, 1)
        self.assertIn({'photo_id': 'burst-photo-09', 'outcome': 'dlq', 'at': '2030-01-03T19:00:50Z'},
                      capture['outcomes'])

    # LAGS settles at the 14th sample, at 19:03:15Z: 165 s after started_at.
    def test_an_unrelated_dlq_record_after_the_last_sample_is_ignored(self):
        code, capture = self.collect(FakeCluster(LAGS, READY, stray=[166_000, 900_000]))
        self.assertEqual(capture['samples'][-1]['at'], '2030-01-03T19:03:15Z')
        self.assertEqual(code, 0)
        self.assertEqual([o for o in capture['outcomes'] if o['outcome'] == 'dlq'], [])

    def test_an_unknown_dlq_record_inside_the_window_fails(self):
        for ms in (100_000, 165_400):    # mid-burst, and within the last sample's second
            with self.subTest(ms=ms):
                code, capture = self.collect(FakeCluster(LAGS, READY, stray=[ms]))
                self.assertEqual(code, 1)
                self.assertEqual([o['photo_id'] for o in capture['outcomes'] if o['outcome'] == 'dlq'],
                                 [f'unknown-dlq-{int((T0 + 30) * 1000) + ms}'])

    def test_an_acknowledged_upload_that_never_reaches_kafka_fails(self):
        code, capture = self.collect(FakeCluster(LAGS, READY, unpublished={'burst-photo-07'}))
        self.assertEqual(code, 1)
        self.assertEqual(len(capture['accepted']), 36)       # from the uploader, not from Kafka
        self.assertNotIn('burst-photo-07', {p['photo_id'] for p in capture['published']})
        problems = burst_evidence.check(capture)[0]
        self.assertIn('1 acknowledged upload(s) never reached photo.stored, e.g. burst-photo-07', problems)

    def test_a_published_photo_without_an_acknowledged_upload_fails(self):
        self.write_uploads(UPLOADS[:-1])
        code, capture = self.collect(FakeCluster(LAGS, READY), **{'--photos': '35'})
        self.assertEqual(code, 1)
        self.assertIn('1 photo.stored record(s) have no acknowledged upload, e.g. burst-photo-36',
                      burst_evidence.check(capture)[0])

    def test_an_unusable_uploads_file_exits_2(self):
        late = datetime.fromtimestamp(T0 + 999, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        bad = [(complete([dict(UPLOADS[0], session_id='another-session')]), 'not a burst session'),
               (complete([dict(UPLOADS[0], at='19:00')]), 'UTC time'),
               (complete([{'photo_id': 'p'}]), 'missing session_id, at'),
               ({'rows': [], 'complete': True, 'completed_at': COMPLETED_AT}, 'uploads must be list'),
               # The uploader stopped early (or is still sending): no completion signal.
               ({'uploads': UPLOADS}, 'not marked complete'),
               ({'uploads': UPLOADS, 'complete': False}, 'not marked complete'),
               (complete(UPLOADS, completed_at='19:00'), 'completed_at must be a UTC time'),
               (complete(UPLOADS + [dict(UPLOADS[0], photo_id='late', at=late)]),
                'acknowledged after the run was marked complete')]
        for body, message in bad:
            with self.subTest(message=message):
                self.uploads.write_text(json.dumps(body), encoding='utf-8')
                out = io.StringIO()
                with redirect_stdout(out):
                    clock = Clock()     # advances, so a file never marked complete ends at the deadline
                    code = collector.main(self.argv(), cluster=FakeCluster(LAGS, READY), clock=clock,
                                          sleep=clock.sleep)
                self.assertEqual(code, 2)
                self.assertIn(message, out.getvalue())

    def test_a_finalized_burst_session_fails(self):
        code, capture = self.collect(FakeCluster(LAGS, READY, finalized=True))
        self.assertEqual((code, capture['finalized_sessions']), (1, [SESSION]))

    def test_a_queue_that_never_drains_stops_at_the_deadline(self):
        cluster = FakeCluster([0, 0, 0, 20], [1, 1, 1, 3])
        code, capture = self.collect(cluster, **{'--timeout': '60'})
        self.assertEqual(code, 1)
        self.assertEqual(capture['samples'][-1]['lag'], 20)
        # Deadline: 3 baseline + 60 s timeout + (settle 4 + 1) intervals = 180 s; one more sample past it.
        self.assertEqual(len(capture['samples']), 180 // 15 + 2)

    def test_an_unreadable_cluster_exits_2(self):
        class Broken(FakeCluster):
            def lag(self, partitions):
                raise collector.ClusterError('no broker')
        clock = Clock()
        with redirect_stdout(io.StringIO()) as out:
            code = collector.main(self.argv(), cluster=Broken(LAGS, READY), clock=clock, sleep=clock.sleep)
        self.assertEqual(code, 2)
        self.assertIn('FAIL could not collect the burst: no broker', out.getvalue())
        self.assertFalse((self.folder / 'capture.json').exists())

    def test_sampling_waits_for_the_rise_before_settling(self):
        # Idle samples after the start do not end the burst: it ends only after lag rose and settled.
        clock, said = Clock(), []
        lags = [0, 0, 0, 0, 0, 0, 0, 5, 0, 0, 0, 0]
        cluster = FakeCluster(lags, [1])
        samples, started = collector.sample_burst(cluster, 6, 15, 2, 4, 3600, 10, clock, clock.sleep, said.append,
                                                  completed=lambda: True)
        self.assertEqual([s['lag'] for s in samples], lags)
        self.assertEqual(started, datetime(2030, 1, 3, 19, 0, 15, tzinfo=timezone.utc))
        self.assertTrue(any(m.startswith('START UPLOADS now: started_at=2030-01-03T19:00:15Z') for m in said))

    def test_a_dip_to_zero_while_the_uploader_is_still_sending_does_not_end_sampling(self):
        # Lag rises, drains to 0 for five samples (more than --settle) while uploads continue, then
        # rises again. Sampling must go on until the uploader marks its run complete and the final
        # drain after that is observed.
        clock, said = Clock(), []
        lags = [0, 0, 6, 0, 0, 0, 0, 0, 14, 3, 0, 0, 0, 0]
        cluster = FakeCluster(lags, [1])
        finished = T0 + 8 * 15        # the uploader writes "complete" just before sample 8
        samples, _ = collector.sample_burst(cluster, 6, 15, 2, 4, 3600, 10, clock, clock.sleep, said.append,
                                            completed=lambda: clock() >= finished, timeout=600)
        self.assertEqual([s['lag'] for s in samples], lags)
        self.assertEqual(samples[-1]['at'], '2030-01-03T19:03:15Z')
        self.assertIn('uploader marked its run complete; waiting for the final drain', said)
        self.assertTrue(any(m.endswith('latest uploader --deadline 2030-01-03T19:10:15Z') for m in said))

    def test_without_a_completion_signal_sampling_runs_to_the_deadline(self):
        clock, said = Clock(), []
        cluster = FakeCluster([0, 0, 6, 0], [1])
        samples, _ = collector.sample_burst(cluster, 6, 15, 2, 4, 300, 10, clock, clock.sleep, said.append,
                                            completed=lambda: False)
        self.assertEqual(len(samples), 300 // 15 + 2)
        self.assertEqual(said[-1], 'deadline reached before the queue settled')


class ParseTests(unittest.TestCase):
    def test_lag_is_summed_over_every_partition(self):
        self.assertEqual(collector.parse_lag(table(7), 'photo.stored', 6), 7)

    def test_a_partition_without_a_committed_offset_counts_its_whole_log(self):
        text = TABLE.format('-', 9, '-')
        self.assertEqual(collector.parse_lag(text, 'photo.stored', 6), 9)

    def test_a_missing_partition_fails_closed(self):
        text = '\n'.join(row for row in table(0).splitlines() if 'photo.stored    5' not in row)
        with self.assertRaisesRegex(collector.ClusterError, r'partition\(s\) \[5\]'):
            collector.parse_lag(text, 'photo.stored', 6)

    def test_no_table_fails_closed(self):
        with self.assertRaisesRegex(collector.ClusterError, 'printed no table'):
            collector.parse_lag("Consumer group 'recognition' does not exist.", 'photo.stored', 6)

    def test_an_unreadable_row_fails_closed(self):
        with self.assertRaisesRegex(collector.ClusterError, 'unreadable consumer-group row'):
            collector.parse_lag(TABLE.format(4, 'x', 1), 'photo.stored', 6)

    def test_records_need_a_create_time(self):
        good = collector.parse_records(line(5, {'a': 1}) + '\n\n', 't')
        self.assertEqual(good, [(5, {'a': 1})])
        for bad in ('{"a": 1}', 'LogAppendTime:5\t{}'):
            with self.subTest(bad=bad), self.assertRaisesRegex(collector.ClusterError, 'expected "CreateTime'):
                collector.parse_records(bad, 't')
        with self.assertRaisesRegex(collector.ClusterError, 'unreadable record'):
            collector.parse_records('CreateTime:5\t{', 't')


class ReconcileTests(unittest.TestCase):
    START = datetime(2030, 1, 3, 19, 0, 30, tzinfo=timezone.utc)
    END = datetime(2030, 1, 3, 19, 10, 0, tzinfo=timezone.utc)

    def test_outcomes_are_mapped_and_unknowns_are_kept(self):
        sessions = {SESSION}
        stored = [(1000, event('e1', {'session_id': SESSION, 'photo_id': 'p1'})),
                  (2000, event('e1b', {'session_id': SESSION, 'photo_id': 'p1'})),
                  (3000, event('e2', {'session_id': SESSION, 'photo_id': 'p2'})),
                  (4000, event('e9', {'session_id': 'other', 'photo_id': 'p9'}))]
        results = [(5000, event('r1', {'session_id': SESSION, 'job_id': collector.stable_id('job', 'p1'),
                                        'outcome': 'completed'})),
                   (6000, event('r2', {'session_id': SESSION, 'job_id': collector.stable_id('job', 'p2'),
                                        'outcome': 'incomplete'})),
                   (7000, event('r3', {'session_id': SESSION, 'job_id': 'f' * 32, 'outcome': 'completed'})),
                   (7500, event('r9', {'session_id': 'other', 'job_id': 'x', 'outcome': 'completed'}))]
        late = int(self.START.timestamp() * 1000) + 1000
        after = int(self.END.timestamp() * 1000) + 1000
        dlq = [(8000, event('d1', {'source_event_id': 'e9'})),            # another session: ignored
               (late, event('d2', {'source_event_id': 'gone'})),          # unknown, inside the window
               (9000, event('d3', {'source_event_id': 'older'})),         # unknown, before the burst
               (after, event('d4', {'source_event_id': 'later'})),        # unknown, after the window
               (after, event('d5', {'source_event_id': 'e2'}))]           # a burst photo, late: kept
        accepted, outcomes, finalized, repeats = collector.reconcile(
            sessions, stored, results, dlq, [], self.START, self.END)
        self.assertEqual([a['photo_id'] for a in accepted], ['p1', 'p2'])
        self.assertEqual(repeats, 1)
        self.assertEqual([(o['photo_id'], o['outcome']) for o in outcomes],
                         [('p1', 'completed'), ('p2', 'incomplete'), ('unknown-job-' + 'f' * 16, 'completed'),
                          (f'unknown-dlq-{late}', 'dlq'), ('p2', 'dlq')])
        self.assertEqual(finalized, [])

    def test_kafka_tools_use_the_non_deprecated_tls_flags(self):
        # Kafka 4.3.2 prints a deprecation warning on stdout for --consumer.config, found by the k3s
        # rehearsal over TLS; both tools take --command-config.
        for tool in ('kafka-consumer-groups.sh', 'kafka-console-consumer.sh'):
            command = next(row for row in collector.TOOL.splitlines() if tool in row)
            self.assertIn('${p:+--command-config "$p"}', command)
        self.assertNotIn('--consumer.config', collector.TOOL)
        self.assertNotIn('--property', collector.TOOL)
        self.assertIn("'--formatter-property', 'print.timestamp=true'", Path(collector.__file__).read_text())

    def test_kafka_tools_get_arguments_as_parameters_not_script_text(self):
        seen = []
        cluster = collector.Cluster('ns', 'pod-0', 'b:9092', '/ca.pem', kubectl='kc', run=lambda argv: seen.append(argv) or '')
        cluster.kafka('consume', '--topic', "t'; rm -rf /")
        argv = seen[0]
        self.assertEqual(argv[:9], ['kc', '-n', 'ns', 'exec', 'pod-0', '-c', 'kafka', '--', 'sh'])
        self.assertEqual(argv[9:11], ['-c', collector.TOOL])
        self.assertEqual(argv[11:], ['sh', 'consume', 'b:9092', '/ca.pem', '--topic', "t'; rm -rf /"])


if __name__ == '__main__':
    unittest.main()
