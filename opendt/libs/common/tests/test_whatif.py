"""The workload estimator and the what-if evaluator, with hand-checkable numbers."""

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from odt_common.models.control import ClusterState
from odt_common.odc_runner import OpenDCRunner
from odt_common.odc_runner.java_home import detect_java_home
from odt_common.whatif import JobProfile, arrival_rate, evaluate, percentile, sample_arrivals
from odt_common.whatif.evaluator import build_tasks, busy_series, score_busy

T0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[3]
OPENDC = REPO / "opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner"
PROFILE = JobProfile(duration_s=30, cpu_mhz=2100)


def java21() -> bool:
    try:
        java = Path(detect_java_home()) / "bin" / "java"
        out = subprocess.run([str(java), "-version"], capture_output=True, text=True).stderr
        return '"21' in out or " 21" in out
    except Exception:
        return False


def state(workers, running=(), queued=()):
    """workers: (name, accepting); running: (id, worker, elapsed_s); queued: ids."""
    return ClusterState.model_validate(
        {
            "time": T0,
            "workers": [
                {"name": n, "accepting": a, "slots": 4, "busy": 0, "cpu_util": 0}
                for n, a in workers
            ],
            "running_jobs": [{"id": i, "worker": w, "elapsed_s": e} for i, w, e in running],
            "queued_jobs": [{"id": i, "created": T0} for i in queued],
        }
    )


def test_rate_54_jobs_in_300_s():
    created = [T0 - timedelta(seconds=s) for s in range(0, 270, 5)]  # 54 Jobs
    assert arrival_rate(created, T0, 300) == pytest.approx(0.18)


def test_same_seed_same_arrivals():
    a, b = sample_arrivals(0.18, 600, 42), sample_arrivals(0.18, 600, 42)
    assert a == b and a != sample_arrivals(0.18, 600, 43)
    assert all(0 <= t < 600 for t in a) and a == sorted(a)
    assert sample_arrivals(0, 600, 42) == []


def test_percentile():
    assert percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95) == 10
    assert percentile([0.5] * 19 + [1.0], 95) == 0.5


def test_snapshot_to_tasks():
    """Running Jobs keep their remaining time (at least 1 s); draining workers are left out."""
    s = state(
        [("cloud1", True), ("cloud2", False)],
        running=[(1, "cloud1", 10), (2, "cloud1", 45), (3, "cloud2", 5)],
        queued=[4],
    )
    tasks, t0 = build_tasks(s, [12.5], PROFILE)
    assert t0 == T0
    assert {t.id: t.duration for t in tasks} == {1: 20_000, 2: 1000, 4: 30_000, 5: 30_000}
    assert tasks[-1].submission_time == T0 + timedelta(seconds=12.5)


def test_busy_series(tmp_path):
    """Two tasks: 0-30 s and 30-60 s; OpenDC's times count from the earliest submission."""
    s = state([("cloud1", True)], queued=[1, 2])
    tasks, t0 = build_tasks(s, [], PROFILE)
    file = tmp_path / "task.parquet"
    pq.write_table(
        pa.table(
            {"task_id": [1, 2], "schedule_time": [0, 30_000], "finish_time": [30_000, 60_000]}
        ),
        file,
    )
    busy, waits = busy_series(file, tasks, t0, 90)
    assert busy[:30] == [1] * 30 and busy[30:60] == [1] * 30 and busy[60:] == [0] * 30
    assert waits == [0, 30]


@pytest.mark.skipif(not OPENDC.exists() or not java21(), reason="needs OpenDC and Java 21")
def test_fifth_job_waits(tmp_path):
    """CLAUDE.md 6.4: 5 one-core tasks on one 4-core host; the fifth waits, so OpenDC enforces the
    slot limit we assume. One worker: p95 busy is 4 of 4 slots."""
    s = state([("cloud1", True)], queued=[1, 2, 3, 4, 5])
    out = evaluate(
        s, [], PROFILE, {"keep": 1, "add": 2},
        slots_per_worker=4, horizon_s=90, runner=OpenDCRunner(OPENDC), work_dir=tmp_path,
    )  # fmt: skip
    keep, add = out["keep"], out["add"]
    assert sorted(keep.waits_s) == [0, 0, 0, 0, 30]
    assert keep.busy[0] == 4 and keep.busy[35] == 1 and keep.p95_busy == 1.0
    assert sorted(add.waits_s) == [0, 0, 0, 0, 0]
    assert add.p95_busy == pytest.approx(5 / 8)


def test_scale_out_scored_after_boot_delay():
    """D4 lag fix: scale-out candidates are scored over [boot_delay_s, horizon_s).
    A burst in the first 100 s should not penalise a candidate whose extra worker
    arrives at 120 s; keep and scale-in candidates still use the full window."""
    # 1 worker, 4 slots; all slots busy for the first 100 s, then idle
    busy = [4] * 100 + [0] * 500  # 600 s horizon

    # keep (current=1, candidate=1): full window; 100 of 600 s above 0 → p95 = 1.0
    # (rank = ceil(0.95×600) = 570; sorted ascending [0.0]×500 + [1.0]×100, index 569 = 1.0)
    assert score_busy(busy, workers=1, slots_per_worker=4, current_workers=1, boot_delay_s=120) == 1.0

    # add (candidate=2 > current=1): scored from 120 s; busy[120:] is all zeros → p95 = 0.0
    assert score_busy(busy, workers=2, slots_per_worker=4, current_workers=1, boot_delay_s=120) == 0.0

    # add without boot delay: busy[0:], capacity=8; fractions [0.5]×100+[0.0]×500 → p95 = 0.5
    assert score_busy(busy, workers=2, slots_per_worker=4, current_workers=1, boot_delay_s=0) == pytest.approx(0.5)

    # scale-in (candidate=0 < current=1): no boot delay applied → full window
    # capacity=0 would divide by zero, so test with valid remove candidate
    busy2 = [2] * 600  # 2 slots busy throughout; 1 worker, 4 slots → fraction 0.5
    assert score_busy(busy2, workers=1, slots_per_worker=4, current_workers=2, boot_delay_s=120) == pytest.approx(0.5)


def test_estimated_energy_by_hand():
    """2 workers x 4 slots for 3600 s, 4 slots busy throughout: 2 x 25 W + 149 W x 4/4 = 199 Wh."""
    from odt_common.whatif.evaluator import estimated_energy_wh

    assert estimated_energy_wh([4] * 3600, 2, 4, 25, 174) == 199
