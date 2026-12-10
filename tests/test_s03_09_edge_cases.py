"""S03-09 conservative review checks on fixed synthetic inputs."""

import json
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
        data = baseline.read_synthetic_png(image, MANIFEST["two_faces"]["sha256"])
        two = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        for frame, expected in ((blank, 0), (two, 2)):
            with self.subTest(expected=expected):
                result = self.runner.infer(frame).report()
                self.assertEqual(result["face_count"], expected)
                self.assertTrue(result["human_review_required"])

    def test_malformed_image_fails_before_review_result(self):
        with self.assertRaises(ValueError):
            self.runner.infer(self.runner.np.zeros((0, 0, 3), dtype=self.runner.np.uint8))
