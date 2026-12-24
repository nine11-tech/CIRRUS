"""S03-13 recognition autoscaling on Kafka lag, offline (no cluster, no broker).

The ScaledObject's own values drive a model of the KEDA kafka scaler and the HPA controller,
so a change to the manifest, the topic catalogue or the guest budget is replayed here.
`make autoscaling-check` adds the kubeconform schema check; the live k3s check is optional.
"""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    'recognition_autoscaling', ROOT / 'scripts/checks/recognition_autoscaling.py')
autoscaling = importlib.util.module_from_spec(spec)
spec.loader.exec_module(autoscaling)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = load(autoscaling.MANIFEST)
        self.topics = load(autoscaling.TOPICS)
        self.plan = load(autoscaling.PLAN)

    def errors(self, manifest=None, topics=None, plan=None):
        return autoscaling.validate(manifest or self.manifest, topics or self.topics, plan or self.plan)

    def meta(self, manifest):
        return manifest['spec']['triggers'][0]['metadata']

    def test_repository_manifest_is_consistent(self):
        self.assertEqual(self.errors(), [])

    def test_min_and_max_are_explicit(self):
        for key in autoscaling.REQUIRED_EXPLICIT:
            manifest = deepcopy(self.manifest)
            del manifest['spec'][key]
            with self.subTest(key=key):
                self.assertIn(f'spec.{key} must be set explicitly', self.errors(manifest))

    def test_trigger_follows_the_topic_catalogue(self):
        spec = autoscaling.spec_from(self.manifest, self.topics)
        entry = autoscaling.topic_entry(self.topics)
        self.assertEqual(self.meta(self.manifest)['consumerGroup'], entry['consumer_group'])
        self.assertEqual(spec.partitions, entry['partitions'])
        manifest = deepcopy(self.manifest)
        self.meta(manifest)['consumerGroup'] = 'attendance'
        self.assertTrue(any('consumerGroup must be "recognition"' in e for e in self.errors(manifest)))

    def test_cap_never_exceeds_partitions(self):
        topics = deepcopy(self.topics)
        autoscaling.topic_entry(topics)['partitions'] = 2
        self.assertTrue(any('exceeds the 2 partitions' in e for e in self.errors(topics=topics)))

    def test_cap_fits_the_recognition_guest_budget(self):
        self.assertEqual(autoscaling.budget_cap(self.manifest, self.plan), 3)
        plan = deepcopy(self.plan)
        autoscaling.guest(plan)['vcpus'] = 2
        self.assertTrue(any('guest budget fits' in e for e in self.errors(plan=plan)))
        manifest = deepcopy(self.manifest)
        manifest['metadata']['annotations']['autoscaling.cirrus/pod-memory-mib'] = '2048'
        self.assertTrue(any('guest budget fits' in e for e in self.errors(manifest)))

    def test_unknown_or_unsafe_trigger_settings_are_rejected(self):
        for key, value, message in (
                ('lagTreshold', '10', 'unknown metadata key "lagTreshold"'),
                ('allowIdleConsumers', 'true', 'allowIdleConsumers must be "false"'),
                ('bootstrapServers', 'kafka:9092', 'bootstrapServersFromEnv'),
                ('lagThreshold', 10, 'must be a string')):
            manifest = deepcopy(self.manifest)
            self.meta(manifest)[key] = value
            with self.subTest(key=key):
                self.assertTrue(any(message in e for e in self.errors(manifest)), self.errors(manifest))

    def test_lag_is_read_over_verified_tls(self):
        for change, message in (
                (lambda m: self.meta(m).pop('tls'), 'tls must be "enable"'),
                (lambda m: self.meta(m).__setitem__('tls', 'disable'), 'tls must be "enable"'),
                (lambda m: self.meta(m).__setitem__('unsafeSsl', 'true'), 'unsafeSsl'),
                (lambda m: m['spec']['triggers'][0].pop('authenticationRef'), 'authenticationRef'),
                (lambda m: m['spec']['triggers'][0].__setitem__('authenticationRef', {'name': 'other'}),
                 'authenticationRef')):
            manifest = deepcopy(self.manifest)
            change(manifest)
            with self.subTest(message=message):
                self.assertTrue(any(message in e for e in self.errors(manifest)), self.errors(manifest))

    def test_trigger_authentication_gives_only_the_kafka_ca(self):
        auth = load(autoscaling.TRIGGER_AUTH)
        self.assertEqual(autoscaling.trigger_auth_problems(auth), [])
        for change, message in (
                (lambda a: a.__setitem__('kind', 'ClusterTriggerAuthentication'), 'must be a keda.sh/v1alpha1'),
                (lambda a: a['metadata'].__setitem__('name', 'other'), 'must be named'),
                (lambda a: a['spec'].__setitem__('secretTargetRef', [{'parameter': 'key', 'name': 'x', 'key': 'y'}]),
                 'only configMapTargetRef'),
                (lambda a: a['spec']['configMapTargetRef'][0].__setitem__('name', 'other-ca'), 'exactly'),
                (lambda a: a['spec']['configMapTargetRef'].append({'parameter': 'cert', 'name': 'x', 'key': 'y'}),
                 'exactly')):
            changed = deepcopy(auth)
            change(changed)
            with self.subTest(message=message):
                errors = autoscaling.validate(self.manifest, auth=changed)
                self.assertTrue(any(message in e for e in errors), errors)

    def test_trigger_keys_come_from_the_pinned_keda_release(self):
        keys = autoscaling.kafka_keys()
        self.assertLessEqual(set(self.meta(self.manifest)), keys)
        self.assertIn('bootstrapServersFromEnv', keys)
        self.assertFalse({k for k in keys if 'password' in k.lower() or 'token' in k.lower()})

    def test_scale_to_zero_is_rejected(self):
        manifest = deepcopy(self.manifest)
        manifest['spec']['minReplicaCount'] = 0
        self.assertTrue(any('minReplicaCount' in e for e in self.errors(manifest)))


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.spec = autoscaling.spec_from(load(autoscaling.MANIFEST), load(autoscaling.TOPICS))
        self.burst = load(autoscaling.SAMPLES)

    def replicas(self, lags, spec=None):
        return [row[3] for row in autoscaling.replay(spec or self.spec, lags)]

    def test_recorded_burst_meets_the_acceptance_properties(self):
        rows = autoscaling.replay(self.spec, self.burst['lag'], self.burst['interval_seconds'])
        self.assertEqual(autoscaling.replay_problems(self.spec, rows), [])

    def test_scales_up_above_the_threshold_only(self):
        threshold = self.spec.threshold
        self.assertEqual(set(self.replicas([threshold] * 20)), {self.spec.minimum})
        self.assertEqual(self.replicas([0, threshold + 2])[-1], 2)
        self.assertEqual(self.replicas([0, threshold * 2 + 5])[-1], 3)

    def test_scale_up_is_immediate_but_rate_limited(self):
        self.assertEqual(self.replicas([0, 25])[-1], 3)
        spec = autoscaling.Spec(1, 6, 10, 6, False, self.spec.up, self.spec.down)
        self.assertEqual(self.replicas([0, 60, 60, 60], spec), [1, 3, 5, 6])

    def test_cap_holds_for_any_lag(self):
        for lag in (31, 60, 61, 1_000, 10**9):
            with self.subTest(lag=lag):
                self.assertEqual(max(self.replicas([0, lag, lag, lag])), self.spec.maximum)

    def test_partitions_cap_without_idle_consumers(self):
        spec = autoscaling.Spec(1, 50, 10, 6, False, self.spec.up, self.spec.down)
        self.assertEqual(autoscaling.kafka_metric(spec, 10_000), 60)
        self.assertEqual(max(self.replicas([5_000] * 10, spec)), 6)
        idle = autoscaling.Spec(1, 50, 10, 6, True, self.spec.up, self.spec.down)
        self.assertGreater(max(self.replicas([5_000] * 10, idle)), 6)

    def test_scale_down_waits_for_the_stabilization_window(self):
        lags = [0, 120] + [0] * 40
        rows = self.replicas(lags)
        window_syncs = self.spec.down.window // autoscaling.HPA_SYNC_SECONDS
        self.assertEqual(rows[1:1 + window_syncs], [3] * window_syncs)
        self.assertEqual(rows[-1], self.spec.minimum)
        first_min = rows.index(self.spec.minimum, 2)
        period = self.spec.down.policies[0].period
        self.assertEqual(first_min * 15 - 15, self.spec.down.window + period)

    def test_short_dip_does_not_flap(self):
        lags = [0, 40, 40, 0, 0, 40, 40, 0, 40]
        self.assertEqual(self.replicas(lags)[1:], [3] * 8)

    def test_a_burst_that_never_drains_fails(self):
        rows = autoscaling.replay(self.spec, [0, 0, 60, 60, 60])
        self.assertIn('the queue never drains to zero lag after the burst',
                      autoscaling.replay_problems(self.spec, rows))

    def test_scale_down_without_stabilization_is_rejected(self):
        manifest = load(autoscaling.MANIFEST)
        behavior = manifest['spec']['advanced']['horizontalPodAutoscalerConfig']['behavior']
        behavior['scaleDown']['stabilizationWindowSeconds'] = 0
        self.assertTrue(any('stabilization window' in e for e in autoscaling.validate(manifest)))

    def test_too_small_burst_is_not_accepted_as_proof(self):
        rows = autoscaling.replay(self.spec, [0, 5, 9, 0, 0])
        self.assertIn('the samples never exceed the lag threshold; not a burst',
                      autoscaling.replay_problems(self.spec, rows))


if __name__ == '__main__':
    unittest.main()
