"""The workload estimator (CLAUDE.md 6.3): what the twin is asked about. It makes the twin proactive
(supervisor comment 4) and is kept apart from the what-if evaluator, which only answers "what if".

A rolling-window arrival rate, Poisson arrivals sampled with a fixed seed per decision (the same
arrivals for every candidate), and a Job profile from recently completed Jobs.
"""

import random
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from odt_common.models import Task


@dataclass(frozen=True)
class JobProfile:
    """A typical Job: its duration and its CPU speed per core (one core, FNS Jobs request 1 CPU)."""

    duration_s: float
    cpu_mhz: float


def arrival_rate(created: Iterable[datetime], now: datetime, window_s: float) -> float:
    """Jobs created in (now - window_s, now], per second. 54 Jobs in 300 s give 0.18."""
    start = now - timedelta(seconds=window_s)
    return sum(start < t <= now for t in created) / window_s


def sample_arrivals(rate: float, horizon_s: float, seed: int) -> list[float]:
    """Poisson arrivals at `rate` over [0, horizon_s), as offsets in seconds; one seed gives the
    same arrivals."""
    if rate <= 0:
        return []
    generator, offsets, t = random.Random(seed), [], 0.0
    while True:
        t += generator.expovariate(rate)
        if t >= horizon_s:
            return offsets
        offsets.append(t)


def job_profile(completed: list[Task], default: JobProfile, last: int) -> JobProfile:
    """The median duration and CPU speed of the `last` completed Jobs; `default` before any."""
    recent = completed[-last:]
    if not recent:
        return default
    return JobProfile(
        duration_s=statistics.median(t.duration for t in recent) / 1000,
        cpu_mhz=statistics.median(t.cpu_capacity / max(t.cpu_count, 1) for t in recent),
    )
