"""
Phase 1 Deterministic Voice-Readiness and IR Scorer Regression Evals.
"""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SCORERS_PATH = ROOT_DIR / "packages" / "eval-framework" / "scorers.py"
DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "voice_formatting_cases.json"


def _load_scorers():
    spec = importlib.util.spec_from_file_location("eval_scorers", SCORERS_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


scorers = _load_scorers()


class TestPhase1VoiceScorers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    def test_voice_formatting_golden_cases(self):
        for case in self.dataset["cases"]:
            tts_score = scorers.no_tts_markdown(case["expected"], case["actual"])
            concise_score = scorers.voice_conciseness(case["expected"], case["actual"])

            if case["expect_tts_clean"]:
                self.assertEqual(tts_score, 1.0, f"{case['id']} expected clean TTS output")
            else:
                self.assertEqual(tts_score, 0.0, f"{case['id']} should flag TTS-hostile markdown")

            if case["expect_concise"]:
                self.assertEqual(concise_score, 1.0, f"{case['id']} expected concise voice response")
            else:
                self.assertLess(concise_score, 1.0, f"{case['id']} should penalize overly verbose output")

            if case["expect_tts_clean"] and case["expect_concise"]:
                composite = scorers.VOICE_READY_SCORER.score(case["expected"], case["actual"])
                self.assertGreaterEqual(round(composite, 4), 0.8, f"{case['id']} composite score too low: {composite}")

    def test_ir_metrics_accuracy(self):
        self.assertEqual(scorers.recall_at_k(["doc-2"], ["doc-1", "doc-2", "doc-3"], k=5), 1.0)
        self.assertEqual(scorers.recall_at_k(["doc-4"], ["doc-1", "doc-2", "doc-3"], k=2), 0.0)
        self.assertAlmostEqual(scorers.reciprocal_rank(["doc-2"], ["doc-1", "doc-2", "doc-3"]), 0.5)
        self.assertAlmostEqual(scorers.mean_reciprocal_rank([1.0, 0.5, 0.0]), 0.5)


if __name__ == "__main__":
    unittest.main()
