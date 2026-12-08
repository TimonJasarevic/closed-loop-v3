"""The policies and the decision loop, with a fake cluster and fake predictions (no OpenDC)."""

from datetime import UTC, datetime, timedelta

from decision.loop import Decision
from decision.policies import ThresholdRule, candidates, twin_choice
from odt_common.config import ClosedLoopConfig, ThresholdRuleConfig
from odt_common.models.control import Recommendation, StateCounts
from odt_common.whatif import Prediction

T0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
CFG = ClosedLoopConfig()


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def predictions(**p95):
    workers = {"keep": 4, "add": 5, "remove": 3}
    return {k: Prediction(workers=workers[k], p95_busy=v) for k, v in p95.items()}


# --- twin -------------------------------------------------------------------------------------


def test_candidates_within_bounds():
    assert candidates(4, CFG) == {"keep": 4, "add": 5, "remove": 3}
    assert candidates(1, CFG) == {"keep": 1, "add": 2}
    assert candidates(6, CFG) == {"keep": 6, "remove": 5}


def test_twin_adds_when_keep_is_too_full():
    """The design document's example: 94% busy with 4, 75% with 5, 100% with 3."""
    choice = twin_choice(predictions(keep=0.94, add=0.75, remove=1.0), 4, CFG)
    assert choice.action == "scale_out"
    assert choice.reason.startswith("Adding a worker (4 to 5): 94%")


def test_twin_picks_fewest_workers_that_qualify():
    assert twin_choice(predictions(keep=0.5, add=0.4, remove=0.7), 4, CFG).action == "scale_in"
    assert twin_choice(predictions(keep=0.8, add=0.6, remove=0.95), 4, CFG).action == "hold"


def test_twin_adds_when_nothing_qualifies_and_holds_at_max():
    assert twin_choice(predictions(keep=1.0, add=0.9, remove=1.0), 4, CFG).action == "scale_out"
    at_max = {"keep": Prediction(6, p95_busy=1.0), "remove": Prediction(5, p95_busy=1.0)}
    assert twin_choice(at_max, 6, CFG).action == "hold"


# --- threshold --------------------------------------------------------------------------------


def test_candidates_follow_configured_deltas():
    """+2 is simulated when configured, but only within the worker range."""
    cfg = ClosedLoopConfig(candidate_deltas=[-1, 0, 1, 2])
    assert candidates(4, cfg) == {"remove": 3, "keep": 4, "add": 5, "add2": 6}
    assert candidates(5, cfg) == {"remove": 4, "keep": 5, "add": 6}  # 7 > max_workers


def test_config_rejects_deltas_without_keep_or_beyond_two():
    import pytest

    for deltas in ([-1, 1], [0, 3], [0, 0, 1]):
        with pytest.raises(ValueError):
            ClosedLoopConfig(candidate_deltas=deltas)


def test_twin_approaches_a_two_worker_target_one_step_at_a_time():
    """Only +2 meets the SLO: add one worker now (one per decision), and say so."""
    p = {
        "keep": Prediction(4, p95_busy=1.0),
        "add": Prediction(5, p95_busy=0.9),
        "add2": Prediction(6, p95_busy=0.7),
    }
    choice = twin_choice(p, 4, CFG)
    assert choice.action == "scale_out"
    assert "4 to 5, one step towards 6" in choice.reason


def test_energy_objective_picks_lowest_energy_within_slo():
    """Both qualify; the larger one is cheaper here, so the energy rule keeps more workers."""
    cfg = ClosedLoopConfig(selection_objective="min_energy_within_slo")
    p = {
        "keep": Prediction(4, p95_busy=0.7, energy_wh=50),
        "remove": Prediction(3, p95_busy=0.8, energy_wh=60),
    }
    assert twin_choice(p, 4, CFG).action == "scale_in"  # fewest workers
    choice = twin_choice(p, 4, cfg)
    assert choice.action == "hold" and "lowest estimated energy (50 Wh" in choice.reason


def rule():
    return ThresholdRule(ThresholdRuleConfig(), 1, 6)


def test_threshold_up_after_60_s_over_80():
    r = rule()
    for s in range(0, 61, 5):
        r.observe(at(s), 0.9)
    assert r.decide(at(55), 4).action == "hold"  # not yet 60 s of samples back from 55
    assert r.decide(at(60), 4).action == "scale_out"


def test_threshold_down_after_180_s_under_40():
    r = rule()
    for s in range(0, 181, 5):
        r.observe(at(s), 0.2)
    assert r.decide(at(180), 4).action == "scale_in"


def test_cooldown_blocks_a_second_action():
    """Busy all the time, checked every 10 s: out at 60 s, nothing for 180 s, out again at 240 s."""
    r, workers, actions = rule(), 4, {}
    for s in range(0, 250, 10):
        r.observe(at(s), 0.95)
        choice = r.decide(at(s), workers)
        if choice.action == "scale_out":
            actions[s] = choice
            workers += 1
        elif s == 130:
            assert "cooldown" in choice.reason
    assert list(actions) == [60, 240]


def test_threshold_respects_max():
    r = rule()
    for s in range(0, 61, 5):
        r.observe(at(s), 0.95)
    assert r.decide(at(60), 6).action == "hold"


# --- the loop ---------------------------------------------------------------------------------


class FakeCluster:
    def __init__(self, counts):
        self.now = counts

    def counts(self):
        return self.now


def state_msg(s, running=2, queued=0, accepting=4):
    busy = [min(4, max(running - 4 * (i - 1), 0)) for i in range(1, 7)]  # packed
    workers = [
        {
            "name": f"cloud{i}",
            "accepting": i <= accepting,
            "slots": 4,
            "busy": busy[i - 1],
            "cpu_util": 0,
        }
        for i in range(1, 7)
    ]
    return {
        "schema": 1,
        "time": at(s).isoformat(),
        "workers": workers,
        "running_jobs": [{"id": i, "worker": "cloud1", "elapsed_s": 1} for i in range(running)],
        "queued_jobs": [{"id": 100 + i, "created": at(s).isoformat()} for i in range(queued)],
    }


def recs(outs):
    return [Recommendation.model_validate(v) for t, v, _ in outs if t == "recommendation"]


def loop(policy="static", counts=StateCounts(workers=4, running=2, queued=0), **kw):
    cfg = ClosedLoopConfig(policy=policy, warmup_s=0, **kw)
    return Decision(cfg, FakeCluster(counts), runner=None, work_dir=None, realtime=False)


def test_every_cycle_is_published_with_its_state_check():
    d = loop()
    out = recs(d.on_message("state", state_msg(0), at(0)))
    assert len(out) == 1
    rec = out[0]
    assert rec.action == "hold" and rec.state_checked and rec.state_check.passed
    assert rec.state_time == at(0) and rec.reason == "Keeping 4 workers: static policy."
    assert recs(d.on_message("state", state_msg(5), at(5))) == []  # next one after 90 s
    assert len(recs(d.on_message("state", state_msg(90), at(90)))) == 1


def test_mismatch_skips_the_decision():
    # Difference of 2 in running: exceeds ±1 tolerance → skipped.
    d = loop(counts=StateCounts(workers=4, running=4, queued=0))
    rec = recs(d.on_message("state", state_msg(0), at(0)))[0]
    assert not rec.state_checked and rec.action == "hold"
    assert (
        rec.reason
        == "Decision skipped: the twin's state differs from the cluster (running 2 vs 4)."
    )


def test_state_check_tolerates_one_job_difference():
    # Difference of 1 in running: within ±1 tolerance → check passes, decision proceeds.
    d = loop(counts=StateCounts(workers=4, running=3, queued=0))
    rec = recs(d.on_message("state", state_msg(0), at(0)))[0]
    assert rec.state_checked and rec.action == "hold"
    assert rec.reason == "Keeping 4 workers: static policy."


def test_stale_state_skips_the_decision():
    d = loop()
    rec = recs(d.on_message("state", state_msg(0), at(121)))[0]
    assert not rec.state_checked and "121 s old" in rec.reason


def test_warmup_only_observes():
    cfg = ClosedLoopConfig(policy="threshold", warmup_s=600)
    d = Decision(cfg, FakeCluster(StateCounts(workers=4, running=16, queued=0)), None, None, False)
    for s in range(0, 600, 10):
        for rec in recs(d.on_message("state", state_msg(s, running=16), at(s))):
            assert rec.action == "hold" and "warm-up" in rec.reason


def test_waits_for_the_action_in_flight():
    d = loop(policy="threshold", counts=StateCounts(workers=4, running=16, queued=0))
    actions = []
    for s in range(0, 200, 10):
        actions += [r.action for r in recs(d.on_message("state", state_msg(s, running=16), at(s)))]
    assert actions.count("scale_out") == 1  # then holds: waiting for rec to be applied
    assert d.pending is not None
    d.on_message("action", {"schema": 1, "recommendation_id": d.pending[0], "mode": "auto",
                            "approved": False, "requested_at": at(70).isoformat(),
                            "confirmed": False}, at(200))  # fmt: skip
    assert d.pending is None


def test_periodic_history_reaches_real_whatif_task_builder(tmp_path):
    """An in-process OpenDC stub receives identical tasks for each candidate; no Java/cluster."""
    import json
    import math

    import pyarrow as pa
    import pyarrow.parquet as pq
    from odt_common.config import ForecastConfig

    class Runner:
        def __init__(self):
            self.submissions = []

        def run_simulation(self, tasks, topology, run_dir, number, t0, **kwargs):
            self.submissions.append([t.submission_time for t in tasks])
            run_dir.mkdir(parents=True, exist_ok=True)
            starts = [(t.submission_time - t0).total_seconds() * 1000 for t in tasks]
            pq.write_table(
                pa.table(
                    {
                        "task_id": [t.id for t in tasks],
                        "schedule_time": starts,
                        "finish_time": [s + 1000 for s in starts],
                    }
                ),
                run_dir / "task.parquet",
            )
            return True, run_dir

    cfg = ClosedLoopConfig(
        warmup_s=1800,
        horizon_s=60,
        window_s=100,
        forecast=ForecastConfig(method="periodic", bin_s=5),
    )
    runner = Runner()
    d = Decision(
        cfg,
        FakeCluster(StateCounts(workers=4, running=0, queued=0)),
        runner,
        tmp_path,
        realtime=False,
    )
    d.on_message("state", state_msg(0, running=0), at(0))
    job_id = 0
    for s in range(1800):
        # Deterministic independent periodic test fixture; no generator imports.
        for _ in range(round(2 + 2 * math.cos(2 * math.pi * s / 120))):
            job_id += 1
            d.on_message(
                "events",
                {"time": at(s).isoformat(), "event": "job_created", "job_id": job_id},
                at(s),
            )
    rec = recs(d.on_message("state", state_msg(1800, running=0), at(1800)))[0]
    assert rec.predicted_p95_busy
    diagnostic = json.loads((tmp_path / "decision-0002" / "forecast.json").read_text())
    assert diagnostic["method"] == "periodic"
    assert abs(diagnostic["model"]["period_s"] - 120) < 3
    assert len(runner.submissions) == 3
    assert runner.submissions[0] == runner.submissions[1] == runner.submissions[2]
    assert all(at(1800) <= t < at(1860) for t in runner.submissions[0])


def test_out_of_order_history_pruned_at_snapshot(tmp_path):
    """Future and late event timestamps cannot evict useful history."""
    d = loop()
    d.work_dir = tmp_path
    d.on_message("state", state_msg(0), at(0))
    for i, second in enumerate([99, 100000, 1, 200]):
        d.on_message(
            "events", {"time": at(second).isoformat(), "event": "job_created", "job_id": i}, at(200)
        )
    d.on_message("state", state_msg(400), at(400))
    assert at(200) in d.created
    assert at(1) not in d.created
