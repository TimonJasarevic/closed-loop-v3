"""A stand-in for the FNS cluster, for tests and offline test runs: NOT the real system.

It imitates what our services see of FNS (`FNS`): Jobs arriving as batches, each taking one of the
C-1 slots of a worker (container start-up, then 20-40 s of work), a packing scheduler (Jobs fill the
busiest worker that has a free slot), and cordon / uncordon. It writes records in the format of the
FNS observer's cluster-state.jsonl and workload.jsonl, so the sampler's parsing is exercised, and it
implements `odt_common.fns.Cluster`, so the decision loop and the actuator can run against it.

Results from it say whether our software works, not how the real cluster behaves.

The arrival schedules follow the method of FNS's endpoint (a homogeneous Poisson process at the peak
rate, thinned by the instantaneous rate):
Pattern from: https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/endpoint.py#L139-L189
Original license: MIT, Copyright (c) 2022 @Large Research (see LICENSES/continuum-MIT.txt)
Changes: rewritten as a rate function plus one sampler; adds the step (burst) pattern of Scenario B.
"""

import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from odt_common.fns import Worker
from odt_common.models.control import StateCounts


def iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def thinned_arrivals(
    rate: Callable[[float], float], peak: float, duration_s: float, seed: int
) -> list[float]:
    """Arrival offsets (s) of a Poisson process whose rate at offset t is rate(t) <= peak."""
    generator, offsets, t = random.Random(seed), [], 0.0
    while True:
        t += generator.expovariate(peak)
        if t >= duration_s:
            return offsets
        if generator.random() <= rate(t) / peak:
            offsets.append(t)


def periodic_rate(minimum: float, peak: float, period_s: float) -> Callable[[float], float]:
    """FNS's periodic pattern: a cosine between minimum and peak, starting at the minimum."""
    return lambda t: minimum + (peak - minimum) / 2 * (1 - math.cos(2 * math.pi * t / period_s))


def step_rate(low: float, peak: float, phase_s: float) -> Callable[[float], float]:
    """Scenario B: low for one phase, peak for the next, low again."""
    return lambda t: peak if phase_s <= t < 2 * phase_s else low


@dataclass
class SimJob:
    uid: str
    created: datetime
    work_s: float
    node: str | None = None
    started: datetime | None = None  # Pod start: the slot is taken from here
    exec_start: datetime | None = None  # classifier container start, after start-up
    finished: datetime | None = None


class SimulatedCluster:
    """The stand-in cluster. Call `advance(now)` with increasing times."""

    def __init__(
        self,
        start: datetime,
        arrivals: list[float],
        *,
        workers: int = 6,
        cores: int = 5,
        accepting: int = 4,
        seed: int = 42,
        work_s: tuple[float, float] = (20, 40),
        startup_s: float = 3,
        cpu_mhz: float = 2100,
        namespace: str = "fns-demo",
    ):
        self.names = [f"cloud{i}" for i in range(1, workers + 1)]
        self.cores = cores
        self.slots = cores - 1  # C-1 rule
        self.accepting = set(self.names[:accepting])
        self.random = random.Random(seed)
        self.pending = sorted(start + timedelta(seconds=a) for a in arrivals)
        self.work_s, self.startup_s, self.cpu_mhz = work_s, startup_s, cpu_mhz
        self.namespace = namespace
        self.jobs: list[SimJob] = []  # not finished
        self.completed: list[dict] = []  # workload.jsonl records not yet read
        self.next_task_id = 1  # the observer numbers tasks in order of completion
        self.created = 0
        self.now = start

    # --- the cluster's behaviour ---------------------------------------------------------------

    def _busy(self, name: str) -> int:
        return sum(j.node == name for j in self.jobs)

    def advance(self, now: datetime) -> None:
        """Arrivals, completions and admissions up to `now`."""
        self.now = now
        while self.pending and self.pending[0] <= now:
            created = self.pending.pop(0)
            self.created += 1
            uid = f"uid-{self.created:06d}"
            self.jobs.append(SimJob(uid, created, self.random.uniform(*self.work_s)))
        for job in [j for j in self.jobs if j.exec_start and j.exec_start + _s(j.work_s) <= now]:
            job.finished = job.exec_start + _s(job.work_s)
            self.jobs.remove(job)
            self.completed.append(self._workload_record(job))
        for job in sorted((j for j in self.jobs if j.node is None), key=lambda j: j.created):
            free = [n for n in sorted(self.accepting) if self._busy(n) < self.slots]
            if not free:
                break
            job.node = max(free, key=lambda n: (self._busy(n), -self.names.index(n)))  # packing
            job.started = now
            job.exec_start = now + _s(self.startup_s)

    def _state(self, job: SimJob) -> str:
        return "active" if job.exec_start and job.exec_start <= self.now else "queued"

    # --- the FNS observer's records ------------------------------------------------------------

    def _job_record(self, job: SimJob) -> dict:
        active = self._state(job) == "active"
        return {
            "kubernetes_job_uid": job.uid,
            "job_name": f"batch-{job.uid}",
            "namespace": self.namespace,
            "creation_time": iso(job.created),
            "start_time": iso(job.started) if job.started else None,
            "execution_state": "running" if active else ("waiting" if job.node else "unknown"),
            "execution_start_time": iso(job.exec_start) if active else None,
            "pod_phase": "Running" if active else "Pending",
            "node_name": job.node,
            "requested_cpu_count": 1.0,
        }

    def cluster_state_record(self) -> dict:
        """A record as in cluster-state.jsonl."""
        jobs = {"queued": [], "active": [], "finished": []}
        for job in sorted(self.jobs, key=lambda j: (j.created, j.uid)):
            jobs[self._state(job)].append(self._job_record(job))
        workers = [
            {
                "node_name": n,
                "ready": True,
                "schedulable": n in self.accepting,
                "allocatable_cpu_count": float(self.cores),
            }
            for n in self.names
        ]
        return {
            "schema_version": 1,
            "message_type": "cluster_state",
            "timestamp": iso(self.now),
            "jobs": jobs,
            "workers": workers,
            "counts": {
                "queued_jobs": len(jobs["queued"]),
                "active_jobs": len(jobs["active"]),
                "workers": len(workers),
                "ready_schedulable_workers": len(self.accepting),
            },
        }

    def _workload_record(self, job: SimJob) -> dict:
        task_id, self.next_task_id = self.next_task_id, self.next_task_id + 1
        duration_ms = math.ceil(job.work_s * 1000)
        fragment = {
            "id": task_id,
            "duration": duration_ms,
            "cpu_count": 1,
            "cpu_usage": 0.9 * self.cpu_mhz,
        }
        return {
            "schema_version": 1,
            "message_type": "task",
            "timestamp": iso(job.created),
            "task": {
                "id": task_id,
                "submission_time": iso(job.created),
                "duration": duration_ms,
                "cpu_count": 1,
                "cpu_capacity": self.cpu_mhz,
                "mem_capacity": 512,
                "fragments": [fragment],
            },
            "source": {
                "kubernetes_job_uid": job.uid,
                "namespace": self.namespace,
                "start_time": iso(job.started),
                "completion_time": iso(job.finished),
                "execution_start_time": iso(job.exec_start),
                "execution_completion_time": iso(job.finished),
                "terminal_status": "Complete",
            },
        }

    def take_completed(self) -> list[dict]:
        """New workload.jsonl records since the last call."""
        records, self.completed = self.completed, []
        return records

    def node_cpu(self) -> dict[str, float]:
        """CPU utilization per worker (0-1), as metrics-server would report it."""
        return {
            n: min(
                sum(0.9 if self._state(j) == "active" else 0.3 for j in self.jobs if j.node == n)
                / self.cores,
                1.0,
            )
            for n in self.names
        }

    # --- odt_common.fns.Cluster ----------------------------------------------------------------

    def workers(self) -> list[Worker]:
        return [
            Worker(
                n,
                n in self.accepting,
                sum(self._state(j) == "active" for j in self.jobs if j.node == n),
            )
            for n in self.names
        ]

    def counts(self) -> StateCounts:
        active = sum(self._state(j) == "active" for j in self.jobs)
        return StateCounts(
            workers=len(self.accepting), running=active, queued=len(self.jobs) - active
        )

    def cordon(self, name: str) -> None:
        self.accepting.discard(name)

    def uncordon(self, name: str) -> None:
        self.accepting.add(name)

    def idle(self) -> bool:
        return not self.jobs and not self.pending


def _s(seconds: float) -> timedelta:
    return timedelta(seconds=seconds)
