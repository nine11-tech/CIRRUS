import importlib.util
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('enrollment', ROOT / 'services/recognition/enrollment.py')
enrollment = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = enrollment
spec.loader.exec_module(enrollment)


class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.store = enrollment.SyntheticEnrollment()
        self.grant = enrollment.Grant('synthetic-project', 'synthetic-module', frozenset({
            'reference.enroll', 'reference.read', 'reference.delete'}), True)
        self.consent = enrollment.Consent('synthetic-consent', 'synthetic-project',
            'synthetic-module', 'synthetic-student', datetime(2026, 1, 1, tzinfo=timezone.utc), True)

    def test_enrollment_records_consent_and_deletion_erases_both_adapters(self):
        record = self.store.enroll(self.grant, 'synthetic-reference', self.consent)
        self.assertEqual(record.consent_id, self.consent.record_id)
        self.assertEqual(record.subject, self.consent.subject)
        self.assertEqual(self.store.read(self.grant, record.reference_id), record)
        self.assertEqual(len(self.store.photos), 1)
        self.assertEqual(len(self.store.embeddings), 1)
        self.store.delete(self.grant, record.reference_id)
        self.store.delete(self.grant, record.reference_id)
        self.assertEqual((self.store.photos, self.store.embeddings), ({}, {}))
        self.assertEqual(self.store.references[record.reference_id].state, 'deleted')
        with self.assertRaisesRegex(enrollment.EnrollmentError, 'unavailable'):
            self.store.read(self.grant, record.reference_id)
        with self.assertRaisesRegex(enrollment.EnrollmentError, 'conflict'):
            self.store.enroll(self.grant, record.reference_id, self.consent)

    def test_missing_or_invalid_consent_has_no_effects(self):
        for consent in (None, replace(self.consent, permitted=False),
                        replace(self.consent, permitted=1), replace(self.consent, record_id=''),
                        replace(self.consent, recorded_at=datetime(2026, 1, 1))):
            with self.subTest(consent=consent), self.assertRaises(enrollment.EnrollmentError):
                self.store.enroll(self.grant, 'synthetic-reference', consent)
            self.assertEqual((self.store.references, self.store.photos, self.store.embeddings), ({}, {}, {}))

    def test_scope_and_action_checks_apply_to_every_operation(self):
        self.store.enroll(self.grant, 'synthetic-reference', self.consent)
        for grant in (None, replace(self.grant, actions='reference.enroll'),
                      replace(self.grant, project='other'), replace(self.grant, module='other'),
                      replace(self.grant, verified=False), replace(self.grant, actions=frozenset())):
            for operation in (lambda: self.store.enroll(grant, 'new-reference', self.consent),
                              lambda: self.store.read(grant, 'synthetic-reference'),
                              lambda: self.store.delete(grant, 'synthetic-reference')):
                with self.subTest(grant=grant), self.assertRaisesRegex(enrollment.EnrollmentError, 'denied'):
                    operation()
        self.assertEqual(self.store.references['synthetic-reference'].state, 'active')

    def test_interrupted_deletion_is_unreadable_and_retryable_at_both_stores(self):
        class FailOnce(dict):
            def pop(self, key, default=None):
                if self.after_removal:
                    super().pop(key, default)
                if not getattr(self, 'failed', False):
                    self.failed = True
                    raise OSError('synthetic adapter failure')
                return super().pop(key, default)

        for field in ('photos', 'embeddings'):
            for after_removal in (False, True):
                with self.subTest(field=field, after_removal=after_removal):
                    self.setUp()
                    self.store.enroll(self.grant, 'synthetic-reference', self.consent)
                    failing = FailOnce(getattr(self.store, field))
                    failing.after_removal = after_removal
                    setattr(self.store, field, failing)
                    with self.assertRaises(OSError):
                        self.store.delete(self.grant, 'synthetic-reference')
                    with self.assertRaisesRegex(enrollment.EnrollmentError, 'unavailable'):
                        self.store.read(self.grant, 'synthetic-reference')
                    self.store.delete(self.grant, 'synthetic-reference')
                    self.assertEqual((self.store.photos, self.store.embeddings), ({}, {}))

    def test_partial_enrollment_can_be_cleaned_without_becoming_readable(self):
        class FailingWrites(dict):
            def __setitem__(self, key, value):
                raise OSError('synthetic adapter unavailable')

        for field in ('photos', 'embeddings'):
            with self.subTest(field=field):
                self.setUp()
                setattr(self.store, field, FailingWrites())
                with self.assertRaises(OSError):
                    self.store.enroll(self.grant, 'synthetic-reference', self.consent)
                with self.assertRaisesRegex(enrollment.EnrollmentError, 'unavailable'):
                    self.store.read(self.grant, 'synthetic-reference')
                self.store.delete(self.grant, 'synthetic-reference')
                self.assertEqual((self.store.photos, self.store.embeddings), ({}, {}))

    def test_concurrent_enrollment_preserves_one_reference_and_delete_is_retryable(self):
        def enroll(_):
            try:
                return self.store.enroll(self.grant, 'synthetic-reference', self.consent).state
            except enrollment.EnrollmentError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(enroll, range(4)))
            self.assertEqual(outcomes.count('active'), 1)
            self.assertEqual(outcomes.count('reference_conflict'), 3)
            list(pool.map(lambda _: self.store.delete(self.grant, 'synthetic-reference'), range(4)))
        self.assertEqual((self.store.photos, self.store.embeddings), ({}, {}))
        self.assertEqual(self.store.references['synthetic-reference'].state, 'deleted')
