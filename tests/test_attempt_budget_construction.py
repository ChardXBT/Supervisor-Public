from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from supervisor_public import Project  # noqa: E402


class AttemptBudgetConstructionTests(unittest.TestCase):
    def test_preserves_both_endpoints_including_zero_budget(self) -> None:
        for attempts, maximum in ((0, 0), (0, 1), (1, 1)):
            with self.subTest(attempts=attempts, max_attempts=maximum):
                project = Project(
                    "sample", priority=1, weight=1,
                    attempts=attempts, max_attempts=maximum,
                )
                self.assertEqual((project.attempts, project.max_attempts), (attempts, maximum))

    def test_rejects_negative_counts_and_attempts_above_budget(self) -> None:
        for attempts, maximum in ((-1, 1), (0, -1), (2, 1)):
            with self.subTest(attempts=attempts, max_attempts=maximum):
                with self.assertRaises(ValueError):
                    Project(
                        "sample", priority=1, weight=1,
                        attempts=attempts, max_attempts=maximum,
                    )


if __name__ == "__main__":
    unittest.main()
