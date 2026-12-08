"""The what-if evaluator (CLAUDE.md 6.4): OpenDC (`OpenDC`) predicts, per candidate number of
accepting workers, how many Job slots are busy over the horizon.

Every candidate gets the same snapshot and the same sampled arrivals, so they are compared fairly:
- hosts are accepting workers with `slots_per_worker` cores (the FNS C-1 rule, `FNS`) at the
  profile's speed, so a one-core Job takes exactly one slot;
- queued Jobs are submitted at t = 0; running Jobs too, with their remaining duration (profile
  duration minus elapsed time, at least 1 s);
- the future arrivals follow;
- cordoned (draining) workers and their running Jobs are left out of every candidate, a deliberate
  simplification of FNS's native cordon.

Busy slots are counted per second from each task's start and finish in OpenDC's task export, which
is finer than the host export's `tasks_running` (every 150 s) and equal to it at those times.
"""

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pyarrow.parquet as pq

from odt_common.models import Fragment, Task, Topology
from odt_common.models.control import ClusterState
from odt_common.odc_runner import OpenDCRunner
from odt_common.whatif.estimator import JobProfile

MEMORY_BYTES = 8 * 1024**3  # an FNS worker VM: 8 GiB
JOB_MEMORY_MB = 512  # job_submitter.py


@dataclass
class Prediction:
    """What OpenDC predicts for one candidate."""

    workers: int
    busy: list[int] = field(default_factory=list)  # busy slots, per second of the horizon
    waits_s: list[float] = field(default_factory=list)  # per task, start minus submission
    p95_busy: float = 0.0  # p95 of busy / (workers x slots) over the horizon
    energy_wh: float = 0.0  # estimated, see estimated_energy_wh

    @property
    def p95_wait_s(self) -> float:
        return percentile(self.waits_s, 95) if self.waits_s else 0.0


def estimated_energy_wh(
    busy: list[int], workers: int, slots_per_worker: int, idle_w: float, max_w: float
) -> float:
    """Estimated energy over the horizon (one value per second in `busy`): each accepting worker
    draws idle_w plus (max_w - idle_w) times its busy share of slots, a linear power model. Summed
    over workers that is workers * idle_w + (max_w - idle_w) * busy / slots_per_worker. An estimate
    for comparing candidates: the FNS cluster has no power meters (CLAUDE.md 10.2)."""
    joules = sum(workers * idle_w + (max_w - idle_w) * b / slots_per_worker for b in busy)
    return joules / 3600


def score_busy(
    busy: list[int],
    workers: int,
    slots_per_worker: int,
    current_workers: int,
    boot_delay_s: int,
) -> float:
    """p95 busy fraction for a candidate.

    For scale-out candidates (workers > current_workers), only the window
    [boot_delay_s, horizon_s) is scored: the new worker is not yet available during boot.
    Keep and scale-in candidates are scored over the full horizon."""
    capacity = workers * slots_per_worker
    start = boot_delay_s if workers > current_workers else 0
    scored = busy[start:]
    return percentile([b / capacity for b in scored], 95) if scored else 0.0


def percentile(values: list[float], q: float) -> float:
    """The nearest-rank q-th percentile (q in 0..100) of a non-empty list."""
    ordered = sorted(values)
    rank = max(math.ceil(q / 100 * len(ordered)), 1)
    return ordered[rank - 1]


def build_tasks(
    snapshot: ClusterState, arrivals: list[float], profile: JobProfile
) -> tuple[list[Task], datetime]:
    """OpenDC's tasks for a snapshot: queued and running Jobs at t = 0, then arrivals; and t = 0."""
    t0 = snapshot.time
    accepting = {w.name for w in snapshot.accepting_workers()}
    duration_ms = round(profile.duration_s * 1000)

    def task(task_id: int, offset_s: float, ms: int) -> Task:
        fragment = Fragment(id=task_id, duration=ms, cpu_count=1, cpu_usage=profile.cpu_mhz)
        return Task(
            id=task_id,
            submission_time=t0 + timedelta(seconds=offset_s),
            duration=ms,
            cpu_count=1,
            cpu_capacity=profile.cpu_mhz,
            mem_capacity=JOB_MEMORY_MB,
            fragments=[fragment],
        )

    tasks = [
        task(job.id, 0, max(duration_ms - round(job.elapsed_s * 1000), 1000))
        for job in snapshot.running_jobs
        if job.worker in accepting
    ]
    tasks += [task(job.id, 0, duration_ms) for job in snapshot.queued_jobs]
    next_id = max((t.id for t in tasks), default=0) + 1
    tasks += [task(next_id + i, offset, duration_ms) for i, offset in enumerate(arrivals)]
    return tasks, t0


def build_topology(
    workers: int, slots: int, profile: JobProfile, idle_w: float, max_w: float
) -> Topology:
    """`workers` identical FNS workers, `slots` one-CPU Job slots each."""
    host = {
        "name": "worker",
        "count": workers,
        "cpu": {"coreCount": slots, "coreSpeed": profile.cpu_mhz},
        "memory": {"memorySize": MEMORY_BYTES},
        "cpuPowerModel": {
            "modelType": "mse",
            "power": max_w,
            "idlePower": idle_w,
            "maxPower": max_w,
        },
    }
    return Topology(clusters=[{"name": "fns", "hosts": [host]}])


def busy_series(
    task_file: Path, tasks: list[Task], t0: datetime, horizon_s: int
) -> tuple[list[int], list[float]]:
    """Busy slots per second over [0, horizon_s), and each task's wait, from OpenDC's task export.

    OpenDC's times are milliseconds since the earliest submission; a task OpenDC did not start
    waits the whole horizon."""
    base_s = (min(t.submission_time for t in tasks) - t0).total_seconds()
    rows: dict[int, tuple[float, float]] = {}
    for row in pq.read_table(task_file).to_pylist():  # a task can appear once per export
        start, finish = row.get("schedule_time"), row.get("finish_time")
        if start is not None and start >= 0 and finish is not None and finish >= start:
            rows[row["task_id"]] = (base_s + start / 1000, base_s + finish / 1000)
    busy = [0] * horizon_s
    waits = []
    for task in tasks:
        submitted = (task.submission_time - t0).total_seconds()
        start, finish = rows.get(task.id, (math.inf, math.inf))
        if submitted < horizon_s:
            waits.append(min(start, horizon_s) - submitted)
        for second in range(max(math.ceil(start), 0), min(math.ceil(finish), horizon_s)):
            busy[second] += 1
    return busy, waits


def evaluate(
    snapshot: ClusterState,
    arrivals: list[float],
    profile: JobProfile,
    candidates: dict[str, int],
    *,
    slots_per_worker: int,
    horizon_s: int,
    runner: OpenDCRunner,
    work_dir: Path,
    idle_w: float = 25,
    max_w: float = 174,
    boot_delay_s: int = 0,
    current_workers: int = 0,
) -> dict[str, Prediction]:
    """Run OpenDC once per candidate (name -> accepting workers), all on the same snapshot and
    arrivals, in parallel; work_dir keeps each run's input and output.

    boot_delay_s and current_workers implement the D4 lag fix: scale-out candidates are scored
    over [boot_delay_s, horizon_s) only, since the new worker is unavailable during boot."""
    tasks, t0 = build_tasks(snapshot, arrivals, profile)
    if not tasks:  # nothing running, queued or arriving: every candidate is idle
        return {
            name: Prediction(
                workers=n,
                busy=[0] * horizon_s,
                energy_wh=estimated_energy_wh([0] * horizon_s, n, slots_per_worker, idle_w, max_w),
            )
            for name, n in candidates.items()
        }

    def run(item: tuple[int, tuple[str, int]]) -> tuple[str, Prediction]:
        number, (name, workers) = item
        topology = build_topology(workers, slots_per_worker, profile, idle_w, max_w)
        run_dir = work_dir / name
        ok, output = runner.run_simulation(
            tasks, topology, run_dir, number, t0, exports=("task",), future=False
        )
        files = list(output.rglob("task.parquet")) if ok else []
        if not files:
            raise RuntimeError(f"OpenDC failed for candidate {name} ({workers} workers)")
        busy, waits = busy_series(files[0], tasks, t0, horizon_s)
        p95 = score_busy(busy, workers, slots_per_worker, current_workers, boot_delay_s)
        energy = estimated_energy_wh(busy, workers, slots_per_worker, idle_w, max_w)
        return name, Prediction(
            workers=workers, busy=busy, waits_s=waits, p95_busy=p95, energy_wh=energy
        )

    with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
        return dict(pool.map(run, enumerate(candidates.items(), 1)))
