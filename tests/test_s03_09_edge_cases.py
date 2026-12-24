"""S03-09 conservative review checks on fixed synthetic inputs."""

import json
from copy import deepcopy
from hashlib import md5
import os
from pathlib import Path
import unittest

from services.recognition import baseline


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "tests/fixtures/recognition/baseline.json").read_text())


class ReviewPolicyTests(unittest.TestCase):
    def test_zero_and_multiple_faces_never_claim_automatic_acceptance(self):
        vector = (1.0,) + (0.0,) * 127
        face = baseline.Detection((0.0, 0.0, 20.0, 20.0), 0.99, vector)
        for faces in ((), (face, face)):
            with self.subTest(count=len(faces)):
                report = baseline.Result(faces, {"fixture": "synthetic"}).report()
                self.assertTrue(report["human_review_required"])
                self.assertEqual(report["face_count"], len(faces))
                self.assertNotIn("embedding", report)

    def test_identical_candidate_vectors_still_require_review(self):
        vector = (1.0,) + (0.0,) * 127
        candidates = (baseline.Detection((0, 0, 20, 20), 0.99, vector),
                      baseline.Detection((30, 0, 20, 20), 0.99, vector))
        report = baseline.Result(candidates, {"fixture": "synthetic look-alike proxy"}).report()
        self.assertTrue(report["human_review_required"])
        self.assertEqual(report["face_count"], 2)


@unittest.skipUnless(os.getenv("CIRRUS_MODEL_TESTS") == "1", "opt-in pinned CPU model")
class RealModelEdgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = baseline.CPUBaseline(Path(os.environ["CIRRUS_MODEL_CACHE"]), similarity_threshold=0.5)

    def test_fixed_blank_and_two_face_inputs_require_review(self):
        np, cv2 = self.runner.np, self.runner.cv2
        blank = np.zeros((320, 320, 3), dtype=np.uint8)
        image = Path(os.environ["CIRRUS_SYNTHETIC_IMAGE"])
        data = baseline.read_synthetic_png(image, os.environ.get("CIRRUS_SYNTHETIC_SHA256", MANIFEST["two_faces"]["sha256"]))
        two = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        for frame, expected in ((blank, 0), (two, 2)):
            with self.subTest(expected=expected):
                result = self.runner.infer(frame).report()
                self.assertEqual(result["face_count"], expected)
                self.assertTrue(result["human_review_required"])

    def test_malformed_image_fails_before_review_result(self):
        with self.assertRaises(ValueError):
            self.runner.infer(self.runner.np.zeros((0, 0, 3), dtype=self.runner.np.uint8))


class ServiceAndReviewEdges(unittest.TestCase):
    def test_malformed_jpeg_and_png_reach_decoder_then_dlq_without_result(self):
        from services.recognition.image_policy import decode_photo, InvalidPhoto
        from services.recognition.worker import RecognitionWorker
        from scripts.kafka import events
        from tests.test_recognition_worker import Adapter, photo_event, CONTENT
        for content in (b'not-an-image', b'\xff\xd8\xff\xe0\x00', b'\x89PNG\r\n\x1a\nbroken', CONTENT[:33]):
            with self.subTest(content_length=len(content)):
                with self.assertRaises(InvalidPhoto):
                    decode_photo(content)
                source = photo_event()
                source['payload']['object_ref']['etag'] = md5(content, usedforsecurity=False).hexdigest()
                called = []
                worker = RecognitionWorker(Adapter(content), lambda frame: called.append(frame) or 'completed')
                key, value = events.encode('photo.stored', source)
                decision = worker.handle(key, value, partition=0, offset=0)
                self.assertEqual(called, [])
                self.assertEqual(len(decision.records), 1)
                self.assertEqual(decision.records[0][0], 'photo.stored.recognition.dlq')
                self.assertEqual(decision.failure_code, 'schema_invalid')

    def test_duplicate_person_and_multiple_candidates_have_real_review_reasons(self):
        from tests.attendance_adapter import AttendanceAdapter, AcceptanceError
        folder = ROOT / 'tests/fixtures/attendance'
        roster = json.loads((folder / 'official-roster.json').read_text())
        result = json.loads((folder / 'recognition-cases.json').read_text())['reviewed-example']
        session = AttendanceAdapter(roster)
        session.receive(deepcopy(result))
        flags = session.draft()['flags']
        self.assertIn('duplicate_identity', flags['face-known'])
        self.assertIn('duplicate_identity', flags['face-duplicate'])
        self.assertIn('uncertain_identity', flags['face-ambiguous'])
        self.assertIn('uncertain_identity', flags['face-unknown'])
        with self.assertRaises(AcceptanceError):
            session.finalize(None, authorized=True)
        self.assertIsNone(session.final_rows)
        self.assertEqual(session.audit, [])
        self.assertNotIn('A', [r['status'] for r in session.draft()['rows']])

    def test_zero_faces_and_lookalike_candidates_never_finalize_without_review(self):
        from tests.attendance_adapter import AttendanceAdapter, AcceptanceError
        folder = ROOT / 'tests/fixtures/attendance'
        roster = json.loads((folder / 'official-roster.json').read_text())
        fixtures = json.loads((folder / 'recognition-cases.json').read_text())
        for name in ('no-faces', 'low-confidence', 'outside-roster', 'reviewed-example'):
            with self.subTest(case=name):
                session = AttendanceAdapter(roster)
                session.receive(deepcopy(fixtures[name]))
                with self.assertRaises(AcceptanceError):
                    session.finalize(None, authorized=True)
                self.assertIsNone(session.final_rows)
                self.assertEqual(session.audit, [])
                self.assertNotIn('A', [r['status'] for r in session.draft()['rows']])
