"""The actuator (CLAUDE.md 6.6): with the sampler, the new physical orchestrator (supervisor comment
5.2). It applies a recommendation to the FNS cluster by cordoning or uncordoning one worker.

Safety: recommendations older than `freshness_s` are ignored; one change at a time; the cluster is
re-read just before acting. Scale-out waits `boot_delay_s` (imitating a VM boot), then uncordons the
lowest-named cordoned worker; scale-in cordons the accepting worker with the fewest running Jobs.
The change is confirmed in a later dc.state, then ctl.action and the new topology (dc.topology and
sim.topology, as OpenDT's simulator only follows sim.topology) are published.

Modes: manual (asks y/n), auto, dry-run (prints only, publishes nothing).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from odt_common.config import ClosedLoopConfig
from odt_common.fns import Cluster, topology, topology_snapshot
from odt_common.models.control import Action, ClusterState, Recommendation, dump
from odt_common.service import Out

logger = logging.getLogger(__name__)


def ask_terminal(rec: Recommendation) -> bool:
    print(f"\n[{rec.id}] {rec.policy}: {rec.action} {rec.from_workers} -> {rec.to_workers}")
    print(f"  {rec.reason}")
    return input("  Apply? [y/N] ").strip().lower() in ("y", "yes")


@dataclass
class InFlight:
    rec: Recommendation
    requested_at: datetime
    worker: str
    apply_at: datetime
    accepting_after: bool  # the worker's accepting state once applied
    applied_at: datetime | None = None


class Actuator:
    topics = ["recommendation", "state"]

    def __init__(
        self,
        cfg: ClosedLoopConfig,
        cluster: Cluster,
        mode: str | None = None,
        ask: Callable[[Recommendation], bool] = ask_terminal,
    ):
        self.cfg = cfg
        self.cluster = cluster
        self.mode = mode or cfg.actuator_mode
        self.ask = ask
        self.flight: InFlight | None = None
        self.applied = 0

    def _action(self, rec: Recommendation, requested: datetime, approved: bool, worker=None,
                applied=None, confirmed=False) -> Out:  # fmt: skip
        mode = "manual" if self.mode == "manual" else "auto"
        action = Action(
            recommendation_id=rec.id, mode=mode, approved=approved, worker=worker,
            requested_at=requested, applied_at=applied, confirmed=confirmed,
        )  # fmt: skip
        return ("action", dump(action), rec.id)

    def on_message(self, topic: str, value: dict[str, Any], now: datetime) -> list[Out]:
        if topic == "recommendation":
            return self._recommendation(Recommendation.model_validate(value), now)
        if topic == "state" and self.flight and self.flight.applied_at:
            return self._confirm(ClusterState.model_validate(value), now)
        return []

    def _recommendation(self, rec: Recommendation, now: datetime) -> list[Out]:
        if rec.action == "hold":
            return []
        if (now - rec.time).total_seconds() > self.cfg.freshness_s:
            logger.warning(f"{rec.id} ignored: older than {self.cfg.freshness_s} s")
            return []
        if self.flight:
            logger.warning(f"{rec.id} ignored: {self.flight.rec.id} is still in flight")
            return []
        if self.mode == "dry-run":
            print(
                f"[dry-run] {rec.id} {rec.action} {rec.from_workers} -> {rec.to_workers}: {rec.reason}"
            )
            return []
        if self.mode == "manual" and not self.ask(rec):
            logger.info(f"{rec.id} rejected by the operator")
            return [self._action(rec, now, approved=False)]
        workers = self.cluster.workers()  # re-check just before acting
        accepting = [w for w in workers if w.accepting]
        if len(accepting) != rec.from_workers:
            logger.warning(
                f"{rec.id} not applied: {len(accepting)} accepting, not {rec.from_workers}"
            )
            return [self._action(rec, now, approved=False)]
        if rec.action == "scale_out":
            cordoned = sorted(w.name for w in workers if not w.accepting)
            if not cordoned:
                return [self._action(rec, now, approved=False)]
            apply_at = now + timedelta(seconds=self.cfg.boot_delay_s)
            self.flight = InFlight(rec, now, cordoned[0], apply_at, accepting_after=True)
        else:
            victim = min(accepting, key=lambda w: (w.running, w.name))
            self.flight = InFlight(rec, now, victim.name, now, accepting_after=False)
        logger.info(f"{rec.id}: {rec.action} on {self.flight.worker} at {self.flight.apply_at}")
        return self.tick(now)

    def tick(self, now: datetime) -> list[Out]:
        f = self.flight
        if f is None:
            return []
        if f.applied_at is None and now >= f.apply_at:
            if f.accepting_after:
                self.cluster.uncordon(f.worker)
            else:
                self.cluster.cordon(f.worker)
            f.applied_at = now
            self.applied += 1
            logger.info(
                f"{f.rec.id}: {'uncordoned' if f.accepting_after else 'cordoned'} {f.worker}"
            )
        elif f.applied_at and now - f.applied_at > timedelta(seconds=self.cfg.confirm_timeout_s):
            logger.error(f"{f.rec.id}: not confirmed within {self.cfg.confirm_timeout_s} s")
            self.flight = None
            return [self._action(f.rec, f.requested_at, True, f.worker, f.applied_at, False)]
        return []

    def _confirm(self, state: ClusterState, now: datetime) -> list[Out]:
        f = self.flight
        if state.time < f.applied_at:
            return []
        worker = next((w for w in state.workers if w.name == f.worker), None)
        if worker is None or worker.accepting != f.accepting_after:
            return []
        self.flight = None
        accepting = len(state.accepting_workers())
        logger.info(f"{f.rec.id}: confirmed, {accepting} workers accepting")
        return [
            self._action(f.rec, f.requested_at, True, f.worker, f.applied_at, True),
            ("topology", topology_snapshot(accepting, self.cfg, state.time), "datacenter"),
            ("sim_topology", topology(accepting, self.cfg).model_dump(mode="json"), "datacenter"),
        ]
