import importlib.util
import json
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    'privacy_adapter', ROOT / 'services/recognition/experiments/privacy_adapter.py')
adapter = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = adapter
spec.loader.exec_module(adapter)
NOW = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
CONTEXT = adapter.Context('synthetic-project', frozenset({'teacher'}),
                          frozenset({'synthetic-module'}), verified=True)
REQUEST = adapter.Request('synthetic-project', 'synthetic-module', 'synthetic-subject', 'synthetic-run')


class PrivacyTests(unittest.TestCase):
    def test_interrupted_deletion_keeps_scope_until_cleanup_finishes(self):
        class FailOnce(dict):
            def __init__(self, values, after_removal):
                super().__init__(values)
                self.after_removal = after_removal
                self.failed = False

            def pop(self, key, default=None):
                if self.failed:
                    return super().pop(key, default)
                self.failed = True
                if self.after_removal:
                    super().pop(key, default)
                raise OSError('synthetic interrupted storage operation')

        for stage in ('references', 'derived', 'objects'):
            for after_removal in (False, True):
                with self.subTest(stage=stage, after_removal=after_removal):
                    store = adapter.PrivacyAdapter()
                    key = store.upload(CONTEXT, REQUEST, NOW)
                    setattr(store, stage, FailOnce(getattr(store, stage), after_removal))
                    with self.assertRaises(OSError):
                        store.delete(CONTEXT, REQUEST, key)
                    self.assertEqual(store.audit[-1]['outcome'], 'storage_failure')
                    before = (dict(store.objects), dict(store.references), dict(store.derived))
                    residuals = key in store.references or key in store.derived
                    if residuals:
                        self.assertIn(key, store.objects)
                    # A failure after the final removal has already completed cleanup.
                    if key in store.objects:
                        admin = replace(CONTEXT, roles=frozenset({'privacy_admin'}))
                        attackers = (
                            (CONTEXT, replace(REQUEST, subject='other-subject')),
                            (admin, replace(REQUEST, module='other-module')),
                            (replace(admin, project='other-project'),
                             replace(REQUEST, project='other-project')),
                        )
                        for context, request in attackers:
                            with self.assertRaisesRegex(adapter.Denied, 'object_scope'):
                                store.delete(context, request, key)
                            self.assertEqual((store.objects, store.references, store.derived), before)
                    store.delete(CONTEXT, REQUEST, key)
                    self.assertEqual((store.objects, store.references, store.derived), ({}, {}, {}))
                    store.delete(CONTEXT, REQUEST, key)

    def test_orphaned_residuals_without_ownership_fail_closed(self):
        store = adapter.PrivacyAdapter()
        key = store.upload(CONTEXT, REQUEST, NOW)
        store.objects.pop(key)  # Reproduce the previous implementation's interrupted state.
        before = (store.references.copy(), store.derived.copy())
        for request in (REQUEST, replace(REQUEST, subject='other-subject')):
            with self.assertRaisesRegex(adapter.Denied, 'ownership_missing'):
                store.delete(CONTEXT, request, key)
            self.assertEqual((store.references, store.derived), before)

    def test_authorization_and_deletion_scenarios(self):
        scenarios = json.loads((ROOT / 'tests/fixtures/privacy/scenarios.json').read_text())
        for scenario in scenarios:
            with self.subTest(scenario=scenario['name']):
                store = adapter.PrivacyAdapter()
                key = store.upload(CONTEXT, REQUEST, NOW)
                before = (store.objects.copy(), store.references.copy(), store.derived.copy())
                context = replace(CONTEXT, **{
                    k: frozenset(scenario[k]) if k in ('roles', 'modules') else scenario[k]
                    for k in ('project', 'roles', 'modules', 'verified') if k in scenario})
                request = replace(REQUEST, **{k: scenario[k] for k in (
                    'module', 'subject', 'source', 'consent_recorded') if k in scenario})

                def act():
                    if scenario['action'] == 'upload':
                        return store.upload(context, request, NOW)
                    return store.delete(context, request, key)

                if scenario['expected'] == 'accepted':
                    result = act()
                    if scenario['action'] == 'delete':
                        self.assertEqual((store.objects, store.references, store.derived), ({}, {}, {}))
                        store.delete(context, request, key)  # Idempotent replay.
                    else:
                        self.assertEqual(store.objects[result].expires_at, NOW + timedelta(hours=24))
                else:
                    with self.assertRaisesRegex(adapter.Denied, '^' + scenario['expected'] + '$'):
                        act()
                    self.assertEqual((store.objects, store.references, store.derived), before)
                self.assertEqual(store.audit[-1], {'action': scenario['action'], 'outcome': scenario['expected']})

    def test_missing_scope_and_naive_clock_are_rejected(self):
        store = adapter.PrivacyAdapter()
        for request in (replace(REQUEST, subject=''), replace(REQUEST, correlation='')):
            with self.assertRaisesRegex(adapter.Denied, 'missing_scope'):
                store.upload(CONTEXT, request, NOW)
        with self.assertRaisesRegex(adapter.Denied, 'timezone_required'):
            store.upload(CONTEXT, REQUEST, NOW.replace(tzinfo=None))
        self.assertEqual(store.objects, {})

    def test_context_is_unverified_by_default(self):
        context = adapter.Context(CONTEXT.project, CONTEXT.roles, CONTEXT.modules)
        with self.assertRaisesRegex(adapter.Denied, 'unverified_context'):
            adapter.PrivacyAdapter().upload(context, REQUEST, NOW)

    def test_register_blocks_real_data_until_retention_is_approved(self):
        register = json.loads((ROOT / 'docs/security/privacy-register.json').read_text())
        self.assertFalse(register['real_data_enabled'])
        for entry in register['data_types']:
            self.assertTrue(entry['purpose'])
            self.assertTrue(entry['owner'])
            self.assertTrue(entry['retention']['synthetic'])
            self.assertIsNone(entry['retention']['production_days'])
            self.assertEqual(entry['retention']['status'], 'awaiting_institutional_approval')


if __name__ == '__main__':
    unittest.main()
