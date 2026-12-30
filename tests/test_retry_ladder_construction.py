from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from supervisor_public import Project  # noqa: E402


class RetryLadderConstructionTests(unittest.TestCase):
    def test_normalizes_a_copy_and_accepts_the_cooldown_endpoint(self) -> None:
        for rungs, expected in (
            ([], ()),
            ([30], (30.0,)),
            ([0.25, 1, 1.5], (0.25, 1.0, 1.5)),
        ):
            with self.subTest(rungs=rungs):
                original = rungs.copy()
                project = Project(
                    "sample", priority=1, weight=1, cooldown_seconds=30,
                    retry_ladder_seconds=rungs,
                )
                self.assertIsInstance(project.retry_ladder_seconds, tuple)
                self.assertEqual(project.retry_ladder_seconds, expected)
                for rung in project.retry_ladder_seconds:
                    self.assertIsInstance(rung, float)
                self.assertEqual(rungs, original)
                self.assertEqual(list(map(type, rungs)), list(map(type, original)))

    def test_rejects_equal_neighbors_and_nonpositive_first_rungs(self) -> None:
        for rungs in ([1, 2, 2], [0, 1], [-1, 1]):
            with self.subTest(rungs=rungs):
                original = rungs.copy()
                with self.assertRaises(ValueError):
                    Project("sample", priority=1, weight=1, retry_ladder_seconds=rungs)
                self.assertEqual(rungs, original)
                self.assertEqual(list(map(type, rungs)), list(map(type, original)))


if __name__ == "__main__":
    unittest.main()
