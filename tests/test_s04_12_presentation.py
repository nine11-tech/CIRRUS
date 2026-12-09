"""Check the independent defense and video timing in the slide model."""
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODEL = json.loads((ROOT / "apps/web/s04-12/diapositives.json").read_bytes())


class DefensePresentationTests(unittest.TestCase):
    def test_five_speaking_slots_and_architecture_presenter(self):
        slides = MODEL["slides"]
        speaker_order = list(dict.fromkeys(slide["speaker"] for slide in slides))
        self.assertEqual(speaker_order, ["R1", "R2", "R3", "R4", "R5"])
        self.assertEqual([speaker["id"] for speaker in MODEL["speakers"]], speaker_order)
        self.assertEqual(len(slides), 12)
        self.assertEqual(sum(slide["seconds"] for slide in slides), 720)
        self.assertEqual(slides[3]["speaker"], "R2")

    def test_final_slide_matches_recording_chapters_and_visible_workflow(self):
        slide = MODEL["slides"][11]
        self.assertEqual(re.findall(r"^\- (\d\d:\d\d–\d\d:\d\d)", slide["note"], re.M), [
            "00:00–00:45", "00:45–01:45", "01:45–02:35", "02:35–03:25", "03:25–04:25",
            "04:25–05:25", "05:25–07:05", "07:05–08:10", "08:10–09:15", "09:15–10:00",
        ])
        self.assertIn("09:45", slide["note"])
        visible = " ".join(slide["items"][1])
        for stage in ("Swift", "reconnaissance", "Kafka", "PostgreSQL", "liste officielle", "revue", "CSV P/A"):
            self.assertIn(stage, visible)
