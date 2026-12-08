"""The decision loop (CLAUDE.md 6.2, 6.5): keeps the twin's state in memory, updated on every message,
and decides on its policy's cadence.

Before each decision it checks the twin's state against a fresh, read-only read of the cluster; on a
difference, or a state older than `freshness_s`, it skips the decision. Every cycle, skipped ones too,
is published on ctl.recommendation with the check's counts: the state accuracy metric.
"""

import json
import logging
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from odt_common.config import ClosedLoopConfig
from odt_common.fns import Cluster
from odt_common.models import Task
from odt_common.models.control import (
    Action,
    ClusterState,
    JobEvent,
    Recommendation,
    StateCheck,
    StateCounts,
    dump,
)
from odt_common.odc_runner import OpenDCRunner
from odt_common.service import Out
from odt_common.whatif import JobProfile, evaluate, job_profile
from odt_common.whatif.forecast import forecast_arrivals

from decision.policies import Choice, ThresholdRule, candidates, plural, twin_choice

logger = logging.getLogger(__name__)
STEP = {"scale_out": 1, "scale_in": -1, "hold": 0}


class Decision:
    topics = ["state", "events", "workload", "action"]

    def __init__(
        self,
        cfg: ClosedLoopConfig,
        cluster: Cluster,
        runner: OpenDCRunner | None,
        work_dir: Path,
        realtime: bool = True,
    ):
        self.cfg = cfg
        self.cluster = cluster
        self.runner = runner
        self.work_dir = work_dir
        self.realtime = realtime  # the decision's time includes OpenDC's run time
        self.state: ClusterState | None = None
        self.first_state: datetime | None = None
        self.created: deque[datetime] = deque()
        self.completed: deque[Task] = deque(maxlen=cfg.profile_jobs)
        self.number = 0
        self.next_due: datetime | None = None
        self.pending: tuple[str, datetime] | None = None  # a scale recommendation not yet resolved
        self.threshold = ThresholdRule(cfg.threshold, cfg.min_workers, cfg.max_workers)
        self.period = (
            cfg.threshold.check_period_s if cfg.policy == "threshold" else cfg.decision_period_s
        )
        self.decision_seconds: list[tuple[int, float]] = []  # (Jobs in snapshot, OpenDC seconds)

    # --- the twin's state ----------------------------------------------------------------------

    def on_message(self, topic: str, value: dict[str, Any], now: datetime) -> list[Out]:
        if topic == "state":
            self.state = ClusterState.model_validate(value)
            self.first_state = self.first_state or self.state.time
            retention = self.cfg.window_s
            if self.cfg.forecast.method == "periodic":
                retention = max(retention, self.cfg.forecast.history_s + self.cfg.forecast.bin_s)
            cutoff = self.state.time - timedelta(seconds=retention)
            # Timestamp filtering works even when event messages arrive out of order.
            self.created = deque(t for t in self.created if t >= cutoff)
            slots = self.state.slots()
            busy = sum(w.busy for w in self.state.accepting_workers())
            self.threshold.observe(self.state.time, busy / slots if slots else 1.0)
            if self.next_due is None or now >= self.next_due:  # decide on fresh state
                self.next_due = now + timedelta(seconds=self.period)
                return self.decide(now)
        elif topic == "events":
            event = JobEvent.model_validate(value)
            if event.event == "job_created":
                self.created.append(event.time)
        elif topic == "workload" and value.get("message_type") == "task":
            self.completed.append(Task(**value["task"]))
        elif topic == "action":
            action = Action.model_validate(value)
            # the actuator sends one action per recommendation: confirmed, rejected or given up
            if self.pending and action.recommendation_id == self.pending[0]:
                self.pending = None
        return []

    def tick(self, now: datetime) -> list[Out]:
        return []

    # --- deciding ------------------------------------------------------------------------------

    def _check(self, now: datetime) -> StateCheck:
        s = self.state
        twin = StateCounts(
            workers=len(s.accepting_workers()),
            running=len(s.running_jobs),
            queued=len(s.queued_jobs),
        )
        actual = self.cluster.counts()
        age = max((now - s.time).total_seconds(), 0.0)
        # Allow ±1 on running/queued: job state changes between sampler publish and check.
        # Workers must match exactly — that is what the loop controls.
        close = (
            twin.workers == actual.workers
            and abs(twin.running - actual.running) <= 1
            and abs(twin.queued - actual.queued) <= 1
        )
        return StateCheck(
            age_s=age,
            twin=twin,
            actual=actual,
            passed=close and age <= self.cfg.freshness_s,
        )

    def _recommend(
        self, now: datetime, choice: Choice, check: StateCheck | None, predicted=None
    ) -> list[Out]:
        self.number += 1
        workers = len(self.state.accepting_workers())
        rec = Recommendation(
            id=f"rec-{self.number:04d}",
            time=now,
            state_time=self.state.time,
            policy=self.cfg.policy,
            action=choice.action,
            from_workers=workers,
            to_workers=workers + STEP[choice.action],
            predicted_p95_busy=predicted or {},
            state_checked=bool(check and check.passed),
            state_check=check,
            reason=choice.reason,
        )
        if choice.action != "hold":
            self.pending = (rec.id, now)
        logger.info(f"{rec.id} {rec.action}: {rec.reason}")
        return [("recommendation", dump(rec), rec.id)]

    def decide(self, now: datetime) -> list[Out]:
        workers = len(self.state.accepting_workers())
        check = self._check(now)
        if self.pending:  # one change in flight: wait for it, or give up on it
            limit = self.cfg.freshness_s + self.cfg.boot_delay_s + self.cfg.confirm_timeout_s
            if now - self.pending[1] > timedelta(seconds=limit):
                logger.warning(f"No action for {self.pending[0]}; no longer waiting")
                self.pending = None
            else:
                return self._recommend(
                    now,
                    Choice(
                        "hold",
                        f"Keeping {plural(workers)}: waiting for {self.pending[0]} to be applied.",
                    ),
                    check,
                )
        if (now - self.first_state).total_seconds() < self.cfg.warmup_s:
            return self._recommend(
                now, Choice("hold", f"Keeping {plural(workers)}: warm-up, observing only."), check
            )
        if not check.passed:
            t, a = check.twin, check.actual
            if check.age_s > self.cfg.freshness_s:
                why = f"the twin's state is {check.age_s:.0f} s old"
            else:
                diffs = [
                    f"{k} {getattr(t, k)} vs {getattr(a, k)}"
                    for k in ("workers", "running", "queued")
                    if abs(getattr(t, k) - getattr(a, k)) > (1 if k != "workers" else 0)
                ]
                why = "the twin's state differs from the cluster (" + ", ".join(diffs) + ")"
            logger.info(f"state_mismatch: {why}")
            return self._recommend(now, Choice("hold", f"Decision skipped: {why}."), check)
        if self.cfg.policy == "static":
            return self._recommend(
                now, Choice("hold", f"Keeping {plural(workers)}: static policy."), check
            )
        if self.cfg.policy == "threshold":
            return self._recommend(now, self.threshold.decide(self.state.time, workers), check)
        return self._twin(now, workers, check)

    def _twin(self, now: datetime, workers: int, check: StateCheck) -> list[Out]:
        cfg = self.cfg
        default = JobProfile(cfg.default_job_s, cfg.core_speed_mhz)
        profile = job_profile(list(self.completed), default, cfg.profile_jobs)
        forecast = forecast_arrivals(
            self.created,
            self.first_state,
            self.state.time,
            cfg.forecast,
            cfg.window_s,
            cfg.horizon_s,
            cfg.seed + self.number,
        )
        arrivals = forecast.arrivals  # same sample for every candidate
        decision_dir = self.work_dir / f"decision-{self.number + 1:04d}"
        decision_dir.mkdir(parents=True, exist_ok=True)
        (decision_dir / "forecast.json").write_text(
            json.dumps(forecast.diagnostics, indent=2), encoding="utf-8"
        )
        logger.info("Arrival forecast: %s", json.dumps(forecast.diagnostics))
        options = candidates(workers, cfg)
        started = time.monotonic()
        try:
            predictions = evaluate(
                self.state, arrivals, profile, options,
                slots_per_worker=cfg.slots_per_worker, horizon_s=cfg.horizon_s, runner=self.runner,
                work_dir=decision_dir,
                idle_w=cfg.idle_power_w, max_w=cfg.max_power_w,
                boot_delay_s=cfg.boot_delay_s, current_workers=workers,
            )  # fmt: skip
        except Exception as error:
            logger.exception("What-if evaluation failed")
            return self._recommend(
                now,
                Choice("hold", f"Keeping {plural(workers)}: the what-if run failed ({error})."),
                check,
            )
        seconds = time.monotonic() - started
        self.decision_seconds.append((self.state.demand(), seconds))
        logger.info(f"What-if: {len(arrivals)} arrivals, {seconds:.1f} s")
        choice = twin_choice(predictions, workers, cfg)
        decided = now + timedelta(seconds=seconds) if self.realtime else now
        contract = {"keep", "add", "remove"}  # add2/remove2 are only in the log and the reason
        for name, p in predictions.items():
            logger.info(f"  {name}: {p.workers} workers, p95 busy {p.p95_busy:.0%}, "
                        f"{p.energy_wh:.0f} Wh")  # fmt: skip
        return self._recommend(
            decided,
            choice,
            check,
            {k: round(p.p95_busy, 4) for k, p in predictions.items() if k in contract},
        )
