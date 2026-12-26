from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from supervisor_public import SupervisorEngine, demo_engine  # noqa: E402


class StableRunEqualityTests(unittest.TestCase):
    def crash(self, engine: SupervisorEngine, duration: float) -> float:
        project = engine.schedule()
        self.assertIsNotNone(project)
        self.assertEqual(project.name, "worker-alpha")
        wait = engine.unexpected_exit("worker-alpha", ran_for_seconds=duration)
        engine.release_cooldown("worker-alpha")
        return wait

    def test_streak_resets_at_the_threshold_and_advances_from_the_reset(self) -> None:
        for offset, expected in ((-1, (120, 300)), (0, (30, 60)), (1, (30, 60))):
            with self.subTest(seconds_from_threshold=offset):
                engine = demo_engine()
                threshold = engine.project("worker-alpha").stable_run_seconds
                self.assertEqual(self.crash(engine, 10), 30)
                self.assertEqual(self.crash(engine, 10), 60)
                current = self.crash(engine, threshold + offset)
                following = self.crash(engine, 10)
                self.assertEqual((current, following), expected)


if __name__ == "__main__":
    unittest.main()
