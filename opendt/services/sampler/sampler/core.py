"""The sampler (CLAUDE.md 6.1): half of the new physical orchestrator (supervisor comment 5.2), in
place of dc-mock. It turns what the FNS observer records into the closed loop's messages, push-based:

- Job events as they happen: job_created when a Job first appears in a cluster snapshot,
  job_completed when its task record appears in workload.jsonl (dc.events);
- measurements periodically: a dc.state snapshot every `state_period_s`, with CPU per worker;
- completed tasks on dc.workload in dc-mock's format, and heartbeats `heartbeat_lag_s` behind, as
  a task is only known once it finished; tasks that arrive after their heartbeat are counted (late);
- the real topology on dc.topology whenever the accepting workers change.

Job ids: the observer only numbers a Job when it completes, so the sampler gives each Job (by its
Kubernetes UID) its own integer id in order of creation and uses it everywhere, rewriting the task
record's id (docs/DECISIONS.md, 2026-11-27).

Record formats: FNS opendt_observer.py `build_cluster_state_record` and `build_workload_record`
(https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/opendt_observer.py#L352-L425).
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from odt_common.config import ClosedLoopConfig
from odt_common.fns import topology_snapshot
from odt_common.models import Task
from odt_common.models.control import (
    ClusterState,
    JobEvent,
    QueuedJob,
    RunningJob,
    WorkerState,
    dump,
)
from odt_common.service import Out

logger = logging.getLogger(__name__)
MINUTE = timedelta(minutes=1)


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass
class Batch:
    """What a source observed since its last poll."""

    cluster_states: list[dict] = field(default_factory=list)  # cluster-state.jsonl records
    workloads: list[dict] = field(default_factory=list)  # workload.jsonl records
    resources: list[dict] = field(default_factory=list)  # resource-snapshots.jsonl records
    node_cpu: dict[str, float] | None = None  # CPU utilization per worker, if measured directly


class Source(Protocol):
    def poll(self, now: datetime) -> Batch: ...


class Sampler:
    """Reads nothing from Kafka: its input is the source it polls on every tick."""

    topics: list[str] = []

    def __init__(self, cfg: ClosedLoopConfig, source: Source):
        self.cfg = cfg
        self.source = source
        self.ids: dict[str, int] = {}  # Kubernetes Job UID -> our id
        self.state: ClusterState | None = None
        self.published_state: datetime | None = None
        self.next_state_due: datetime | None = None
        self.accepting: frozenset[str] | None = None
        self.job_cpu: dict[str, float] = {}  # Job UID -> last measured CPU cores
        self.node_cpu: dict[str, float] = {}
        self.next_heartbeat: datetime | None = None
        self.last_heartbeat: datetime | None = None
        self.late_tasks = 0
        self.completed = 0

    def on_message(self, topic: str, value: dict[str, Any], now: datetime) -> list[Out]:
        return []

    # --- ids -----------------------------------------------------------------------------------

    def _id(self, uid: str) -> tuple[int, bool]:
        """The Job's id, and whether it is new."""
        if uid in self.ids:
            return self.ids[uid], False
        self.ids[uid] = len(self.ids) + 1
        return self.ids[uid], True

    # --- records -------------------------------------------------------------------------------

    def _cluster_state(self, record: dict) -> list[Out]:
        """A snapshot: new Jobs become job_created events; the state is kept for the next dc.state."""
        at = parse_time(record["timestamp"])
        out: list[Out] = []
        jobs = record["jobs"]
        everything = sorted(
            jobs.get("queued", []) + jobs.get("active", []),
            key=lambda j: (j["creation_time"], j["kubernetes_job_uid"]),
        )
        for job in everything:  # ids in order of creation
            job_id, new = self._id(job["kubernetes_job_uid"])
            if new:
                event = JobEvent(
                    time=parse_time(job["creation_time"]), event="job_created", job_id=job_id
                )
                out.append(("events", dump(event), str(job_id)))
        running, busy, uids = [], {}, {}
        for job in jobs.get("active", []):
            node = job.get("node_name")
            started = job.get("execution_start_time") or job.get("start_time")
            elapsed = (at - parse_time(started)).total_seconds() if started else 0.0
            running.append(
                RunningJob(
                    id=self.ids[job["kubernetes_job_uid"]], worker=node, elapsed_s=max(elapsed, 0)
                )
            )
            busy[node] = busy.get(node, 0) + 1
            uids.setdefault(node, []).append(job["kubernetes_job_uid"])
        queued = [
            QueuedJob(id=self.ids[j["kubernetes_job_uid"]], created=parse_time(j["creation_time"]))
            for j in jobs.get("queued", [])
        ]
        for job in jobs.get("queued", []):  # starting on a worker: its slot is already taken
            if job.get("node_name"):
                busy[job["node_name"]] = busy.get(job["node_name"], 0) + 1
        workers = []
        for w in record["workers"]:
            name = w["node_name"]
            cores = w.get("allocatable_cpu_count")
            slots = int(round(cores)) - 1 if cores else self.cfg.slots_per_worker  # C-1 rule
            if name in self.node_cpu:
                cpu = self.node_cpu[name]
            else:  # from the Jobs' resource samples
                used = sum(self.job_cpu.get(uid, 0.0) for uid in uids.get(name, []))
                cpu = used / cores if cores else 0.0
            workers.append(
                WorkerState(
                    name=name,
                    accepting=bool(w["ready"] and w["schedulable"]),
                    slots=max(slots, 0),
                    busy=busy.get(name, 0),
                    cpu_util=min(max(cpu, 0.0), 1.0),
                )
            )
        self.state = ClusterState(
            time=at, workers=workers, queued_jobs=queued, running_jobs=running
        )
        accepting = frozenset(w.name for w in self.state.accepting_workers())
        if accepting != self.accepting:
            self.accepting = accepting
            out.append(("topology", topology_snapshot(len(accepting), self.cfg, at), "datacenter"))
        return out

    def _workload(self, record: dict) -> list[Out]:
        """A completed Job: its task on dc.workload under our id, and a job_completed event."""
        source = record.get("source", {})
        job_id, _ = self._id(source["kubernetes_job_uid"])
        task = dict(record["task"])
        task["id"] = job_id
        task["fragments"] = [{**f, "id": job_id} for f in task.get("fragments", [])]
        parsed = Task(**task)
        if self.last_heartbeat is not None and parsed.submission_time < self.last_heartbeat:
            self.late_tasks += 1
            logger.info(f"Late task {job_id}: after its window closed ({self.late_tasks} so far)")
        self.completed += 1
        completed_at = parse_time(source.get("completion_time") or record["timestamp"])
        message = {
            "message_type": "task",
            "timestamp": parsed.submission_time.isoformat(),
            "task": parsed.model_dump(mode="json"),
        }
        event = JobEvent(time=completed_at, event="job_completed", job_id=job_id)
        return [("workload", message, str(job_id)), ("events", dump(event), str(job_id))]

    def _resources(self, record: dict) -> None:
        self.job_cpu[record["job_uid"]] = float(record.get("cpu_usage_cores", 0.0))

    # --- time ----------------------------------------------------------------------------------

    def _heartbeats(self, now: datetime) -> list[Out]:
        """A heartbeat for each whole minute at least `heartbeat_lag_s` ago."""
        if self.next_heartbeat is None:
            if self.state is None:
                return []
            self.next_heartbeat = self.state.time.replace(second=0, microsecond=0)
        out = []
        while self.next_heartbeat <= now - timedelta(seconds=self.cfg.heartbeat_lag_s):
            hb = self.next_heartbeat
            out.append(
                (
                    "workload",
                    {"message_type": "heartbeat", "timestamp": hb.isoformat()},
                    "heartbeat",
                )
            )
            self.last_heartbeat, self.next_heartbeat = hb, hb + MINUTE
        return out

    def tick(self, now: datetime) -> list[Out]:
        batch = self.source.poll(now)
        if batch.node_cpu is not None:
            self.node_cpu = batch.node_cpu
        for record in batch.resources:
            self._resources(record)
        out: list[Out] = []
        for record in batch.cluster_states:
            out += self._cluster_state(record)
        for record in batch.workloads:
            out += self._workload(record)
        if self.state is not None and (self.next_state_due is None or now >= self.next_state_due):
            if self.published_state != self.state.time:  # only new measurements
                out.append(("state", dump(self.state), None))
                self.published_state = self.state.time
            self.next_state_due = now + timedelta(seconds=self.cfg.state_period_s)
        return out + self._heartbeats(now)
