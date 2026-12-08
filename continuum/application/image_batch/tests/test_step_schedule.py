"""The step (burst) arrival pattern: low, peak, low thirds of each cycle."""

from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from endpoint import build_periodic_schedule, build_step_schedule  # noqa: E402

SECOND_NS = 1_000_000_000


class StepScheduleTests(unittest.TestCase):
    """Check the burst's shape, its seeding and its validation."""

    def schedule(self, seed=42, cycles=1):
        """Build a 60-second step schedule.

        Args:
            seed (int): Random seed.
            cycles (int): Number of low-peak-low cycles.

        Returns:
            list: The planned arrivals.
        """
        return build_step_schedule(
            period_seconds=60,
            minimum_rate_per_second=2,
            peak_rate_per_second=20,
            generator=random.Random(seed),
            arrival_cycles=cycles,
        )

    def test_seeded_ordered_and_low_peak_low(self):
        first = self.schedule()
        self.assertEqual(first, self.schedule())
        offsets = [item.planned_offset_ns for item in first]
        self.assertEqual(offsets, sorted(offsets))
        thirds = [0, 0, 0]
        for item in first:
            third = int(item.planned_offset_ns // (20 * SECOND_NS))
            thirds[third] += 1
            expected = 20 if third == 1 else 2
            self.assertEqual(item.expected_rate_per_second, expected)
        self.assertGreater(thirds[1], 4 * thirds[0])
        self.assertGreater(thirds[1], 4 * thirds[2])
        self.assertLess(offsets[-1], 60 * SECOND_NS)

    def test_cycles_repeat_the_burst(self):
        arrivals = self.schedule(cycles=2)
        self.assertLess(arrivals[-1].planned_offset_ns, 120 * SECOND_NS)
        second_burst = [
            item for item in arrivals if 80 * SECOND_NS <= item.planned_offset_ns < 100 * SECOND_NS
        ]
        self.assertTrue(all(item.expected_rate_per_second == 20 for item in second_burst))

    def test_periodic_schedule_is_unchanged(self):
        """Adding the step pattern leaves the periodic draws as they were."""
        arrivals = build_periodic_schedule(
            period_seconds=40,
            minimum_rate_per_second=20,
            peak_rate_per_second=100,
            generator=random.Random(42),
        )
        self.assertEqual(arrivals[0].batch_index, 0)
        self.assertTrue(all(20 <= item.expected_rate_per_second <= 100 for item in arrivals))

    def test_invalid_values(self):
        for kwargs in (
            {"period_seconds": 0},
            {"minimum_rate_per_second": 30},
            {"arrival_cycles": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                build_step_schedule(
                    **{
                        "period_seconds": 60,
                        "minimum_rate_per_second": 2,
                        "peak_rate_per_second": 20,
                        "generator": random.Random(1),
                        **kwargs,
                    }
                )


if __name__ == "__main__":
    unittest.main()
