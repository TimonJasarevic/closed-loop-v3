"""The actuator against the stand-in cluster: never the live one."""

from datetime import UTC, datetime, timedelta

from actuator.core import Actuator
from odt_common.config import ClosedLoopConfig
from odt_common.fns_sim import SimulatedCluster
from odt_common.models import Topology, TopologySnapshot
from odt_common.models.control import Action

T0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
CFG = ClosedLoopConfig()


def at(s):
    return T0 + timedelta(seconds=s)


def rec(action, frm, to, s=0, rid="rec-0001"):
    return {
        "schema": 1, "id": rid, "time": at(s).isoformat(), "state_time": at(s).isoformat(),
        "policy": "twin", "action": action, "from_workers": frm, "to_workers": to,
        "state_checked": True, "reason": "test",
    }  # fmt: skip


def state_of(sim, s):
    return {
        "schema": 1,
        "time": at(s).isoformat(),
        "workers": [
            {"name": w.name, "accepting": w.accepting, "slots": 4, "busy": w.running, "cpu_util": 0}
            for w in sim.workers()
        ],
        "running_jobs": [],
        "queued_jobs": [],
    }


def by_topic(outs):
    out = {}
    for topic, value, _ in outs:
        out.setdefault(topic, []).append(value)
    return out


def test_scale_out_waits_boot_delay_then_confirms():
    sim = SimulatedCluster(T0, [], accepting=4)
    a = Actuator(CFG, sim, mode="auto")
    assert a.on_message("recommendation", rec("scale_out", 4, 5), at(1)) == []
    a.tick(at(100))
    assert "cloud5" not in sim.accepting  # boot delay: 120 s
    a.tick(at(121))
    assert "cloud5" in sim.accepting
    out = by_topic(a.on_message("state", state_of(sim, 125), at(125)))
    action = Action.model_validate(out["action"][0])
    assert (action.worker, action.approved, action.confirmed) == ("cloud5", True, True)
    assert action.applied_at == at(121)
    assert TopologySnapshot(**out["topology"][0]).topology.total_host_count() == 5
    assert Topology(**out["sim_topology"][0]).total_host_count() == 5


def test_scale_in_cordons_the_least_busy_worker():
    sim = SimulatedCluster(T0, [0, 0, 0, 0, 0], accepting=4, work_s=(100, 100), startup_s=0)
    sim.advance(at(0))  # packing: cloud1 gets 4 Jobs, cloud2 the fifth
    a = Actuator(CFG, sim, mode="auto")
    a.on_message("recommendation", rec("scale_in", 4, 3), at(1))
    assert sim.accepting == {"cloud1", "cloud2", "cloud4"}  # cloud3 idle, ties by name


def test_stale_recommendation_is_ignored():
    sim = SimulatedCluster(T0, [], accepting=4)
    a = Actuator(CFG, sim, mode="auto")
    assert a.on_message("recommendation", rec("scale_out", 4, 5, s=0), at(121)) == []
    assert a.flight is None


def test_one_change_in_flight():
    sim = SimulatedCluster(T0, [], accepting=4)
    a = Actuator(CFG, sim, mode="auto")
    a.on_message("recommendation", rec("scale_out", 4, 5), at(0))
    a.on_message("recommendation", rec("scale_in", 4, 3, rid="rec-0002"), at(5))
    assert a.flight.rec.id == "rec-0001" and len(sim.accepting) == 4


def test_recheck_rejects_when_cluster_moved():
    sim = SimulatedCluster(T0, [], accepting=3)
    a = Actuator(CFG, sim, mode="auto")
    action = Action.model_validate(
        a.on_message("recommendation", rec("scale_out", 4, 5), at(0))[0][1]
    )
    assert not action.approved and a.flight is None


def test_manual_no_is_published_as_rejected():
    sim = SimulatedCluster(T0, [], accepting=4)
    a = Actuator(CFG, sim, mode="manual", ask=lambda r: False)
    action = Action.model_validate(
        a.on_message("recommendation", rec("scale_in", 4, 3), at(0))[0][1]
    )
    assert (action.mode, action.approved) == ("manual", False)
    assert len(sim.accepting) == 4


def test_dry_run_changes_nothing(capsys):
    sim = SimulatedCluster(T0, [], accepting=4)
    a = Actuator(CFG, sim, mode="dry-run")
    assert a.on_message("recommendation", rec("scale_in", 4, 3), at(0)) == []
    assert len(sim.accepting) == 4 and "[dry-run] rec-0001" in capsys.readouterr().out


def test_hold_does_nothing():
    sim = SimulatedCluster(T0, [], accepting=4)
    assert (
        Actuator(CFG, sim, mode="auto").on_message("recommendation", rec("hold", 4, 4), at(0)) == []
    )
