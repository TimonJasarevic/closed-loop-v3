"""The sampler on the stand-in cluster and on a replayed recording."""

import json
from datetime import UTC, datetime, timedelta

from odt_common.config import ClosedLoopConfig
from odt_common.fns_sim import SimulatedCluster
from odt_common.models import Task, TopologySnapshot
from odt_common.models.control import ClusterState, JobEvent
from sampler.core import Sampler
from sampler.sources import ReplaySource, SimSource

T0 = datetime(2026, 12, 1, 10, tzinfo=UTC)


def run(sampler, cluster, seconds):
    """Every message the sampler sends in `seconds` of one-second ticks, by topic."""
    out: dict[str, list] = {}
    for s in range(seconds + 1):
        now = T0 + timedelta(seconds=s)
        cluster.advance(now)
        for topic, value, _ in sampler.tick(now):
            out.setdefault(topic, []).append(value)
    return out


def cluster(arrivals, accepting=1, work=(30, 30)):
    return SimulatedCluster(T0, arrivals, accepting=accepting, work_s=work, startup_s=0)


def test_five_jobs_on_one_worker():
    """5 Jobs at t=0 on one 4-slot worker: 4 run, 1 queues; ids in order of creation."""
    sim = cluster([0, 0.1, 0.2, 0.3, 0.4])
    out = run(Sampler(ClosedLoopConfig(), SimSource(sim)), sim, 5)
    created = [JobEvent.model_validate(e) for e in out["events"]]
    assert [e.job_id for e in created] == [1, 2, 3, 4, 5]
    state = ClusterState.model_validate(out["state"][-1])
    assert (len(state.running_jobs), len(state.queued_jobs)) == (4, 1)
    assert state.queued_jobs[0].id == 5
    cloud1 = state.workers[0]
    assert (cloud1.name, cloud1.accepting, cloud1.slots, cloud1.busy) == ("cloud1", True, 4, 4)
    assert state.slots() == 4 and state.demand() == 5


def test_completed_task_keeps_our_id():
    """The observer numbers tasks by completion; the sampler's id is the creation-order one."""
    sim = cluster([0, 1], accepting=1, work=(30, 30))
    out = run(Sampler(ClosedLoopConfig(), SimSource(sim)), sim, 40)
    tasks = [Task(**m["task"]) for m in out["workload"] if m["message_type"] == "task"]
    assert sorted(t.id for t in tasks) == [1, 2]
    assert all(f.task_id == t.id for t in tasks for f in t.fragments)
    completed = [e for e in out["events"] if e["event"] == "job_completed"]
    assert len(completed) == 2


def test_heartbeats_lag_and_late_tasks():
    """Heartbeats trail by heartbeat_lag_s; a task completing after its window closed is late."""
    cfg = ClosedLoopConfig(heartbeat_lag_s=60)
    sim = cluster([0], work=(150, 150))  # submitted at 10:00, completes at 10:02:30
    sampler = Sampler(cfg, SimSource(sim))
    out = run(sampler, sim, 180)
    beats = [m["timestamp"] for m in out["workload"] if m["message_type"] == "heartbeat"]
    assert beats == [
        "2026-12-01T10:00:00+00:00",
        "2026-12-01T10:01:00+00:00",
        "2026-12-01T10:02:00+00:00",
    ]
    assert sampler.late_tasks == 1


def test_topology_when_accepting_workers_change():
    sim = cluster([], accepting=4)
    sampler = Sampler(ClosedLoopConfig(), SimSource(sim))
    first = run(sampler, sim, 2)["topology"]
    sim.cordon("cloud4")
    sim.advance(T0 + timedelta(seconds=3))
    changed = [v for t, v, _ in sampler.tick(T0 + timedelta(seconds=3)) if t == "topology"]
    counts = [TopologySnapshot(**v).topology.total_host_count() for v in first + changed]
    assert counts == [4, 3]


def test_replay_moves_times_to_now(tmp_path):
    """A recording replayed at full speed: the same messages, with times moved to the replay's."""
    sim = cluster([0, 1, 2], work=(10, 10))
    states, workloads = [], []
    for s in range(20):
        sim.advance(T0 + timedelta(seconds=s))
        states.append(sim.cluster_state_record())
        workloads += sim.take_completed()
    (tmp_path / "cluster-state.jsonl").write_text("\n".join(json.dumps(r) for r in states))
    (tmp_path / "workload.jsonl").write_text("\n".join(json.dumps(r) for r in workloads))
    later = T0 + timedelta(days=3)
    source = ReplaySource(tmp_path, speed=-1)
    out = {}
    for topic, value, _ in Sampler(ClosedLoopConfig(), source).tick(later):
        out.setdefault(topic, []).append(value)
    assert source.done()
    assert len([m for m in out["workload"] if m["message_type"] == "task"]) == 3
    state = ClusterState.model_validate(out["state"][-1])
    assert state.time == later


def test_starting_job_takes_a_slot():
    """A saturated worker: when a Job finishes, the next one starts (3 s container start-up). It is
    still queued to the observer, but its slot is taken, so busy stays 4 of 4."""
    sim = SimulatedCluster(T0, [0, 1, 2, 3, 4], accepting=1, work_s=(10, 10), startup_s=3)
    sampler = Sampler(ClosedLoopConfig(state_period_s=1), SimSource(sim))
    out = run(sampler, sim, 15)
    at_13 = ClusterState.model_validate(out["state"][13])  # the 1st Job ended at 13: 5th starting
    assert (len(at_13.running_jobs), len(at_13.queued_jobs), at_13.workers[0].busy) == (3, 1, 4)
