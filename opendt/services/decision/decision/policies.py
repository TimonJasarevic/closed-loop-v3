"""The scaling policies (CLAUDE.md 6.5). Each returns an action and a one-sentence reason; all go
through the same actuator path, so the comparison is fair. Pure logic, no I/O."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from odt_common.config import ClosedLoopConfig, ThresholdRuleConfig
from odt_common.whatif import Prediction


def plural(n: int) -> str:
    return f"{n} worker" if n == 1 else f"{n} workers"


@dataclass(frozen=True)
class Choice:
    action: str  # scale_out | scale_in | hold
    reason: str


# names of the simulated worker-count changes; keep/add/remove are the contract's candidates
NAMES = {0: "keep", 1: "add", -1: "remove", 2: "add2", -2: "remove2"}


def candidates(workers: int, cfg: ClosedLoopConfig) -> dict[str, int]:
    """The worker counts to simulate: workers + each of cfg.candidate_deltas (default -1, 0, +1),
    within [min_workers, max_workers]."""
    return {
        NAMES[d]: workers + d
        for d in sorted(cfg.candidate_deltas)
        if d == 0 or cfg.min_workers <= workers + d <= cfg.max_workers
    }


def _step(target: int, workers: int) -> str:
    """One step towards `target` (one worker per decision, rule P1)."""
    return "scale_out" if target > workers else "scale_in" if target < workers else "hold"


def twin_choice(predictions: dict[str, Prediction], workers: int, cfg: ClosedLoopConfig) -> Choice:
    """Among the candidates whose predicted p95 busy fraction is at most the SLO: the fewest workers
    (`fewest_workers_within_slo`), or the lowest estimated energy, then the fewest workers
    (`min_energy_within_slo`). If none qualifies, one worker more (when allowed). A target two
    workers away is approached one worker per decision."""
    slo = cfg.slo_p95_busy
    ok = [(name, p) for name, p in predictions.items() if p.p95_busy <= slo]
    keep = predictions["keep"].p95_busy
    if ok:
        if cfg.selection_objective == "min_energy_within_slo":
            name, best = min(ok, key=lambda item: (item[1].energy_wh, item[1].workers))
            why = f", the lowest estimated energy ({best.energy_wh:.0f} Wh over the horizon)"
        else:
            name, best = min(ok, key=lambda item: (item[1].workers, item[0]))
            why = ""
        target, p95 = best.workers, best.p95_busy
        action = _step(target, workers)
        if action == "hold":
            return Choice(
                "hold",
                f"Keeping {plural(workers)}: {keep:.0%} of slots predicted busy (limit {slo:.0%})"
                f"{why}.",
            )
        to = workers + (1 if action == "scale_out" else -1)
        towards = "" if to == target else f", one step towards {target}"
        if action == "scale_in":
            return Choice(
                "scale_in",
                f"Removing a worker ({workers} to {to}{towards}): {p95:.0%} of slots predicted busy "
                f"with {target}, within the {slo:.0%} limit{why}.",
            )
        return Choice(
            "scale_out",
            f"Adding a worker ({workers} to {to}{towards}): {keep:.0%} of slots predicted busy with "
            f"{plural(workers)}, {p95:.0%} with {target} (limit {slo:.0%}){why}.",
        )
    more = [p for p in predictions.values() if p.workers > workers]
    if more:
        best = min(more, key=lambda p: p.p95_busy)
        return Choice(
            "scale_out",
            f"Adding a worker ({workers} to {workers + 1}): no option meets the {slo:.0%} limit "
            f"({keep:.0%} busy with {workers}, {best.p95_busy:.0%} with {best.workers}).",
        )
    return Choice(
        "hold",
        f"Keeping {plural(workers)}, the maximum: {keep:.0%} of slots predicted busy "
        f"(limit {slo:.0%}).",
    )


class ThresholdRule:
    """Add a worker if more than `up` of the slots were busy for `up_for_s`; remove one if fewer
    than `down` were busy for `down_for_s`; nothing during `cooldown_s` after an action; within
    min/max workers. The rule form of Lorido-Botran et al. (`Autoscaling_approaches`)."""

    def __init__(self, rule: ThresholdRuleConfig, min_workers: int, max_workers: int):
        self.rule = rule
        self.min, self.max = min_workers, max_workers
        self.samples: deque[tuple[datetime, float]] = deque()
        self.last_action: datetime | None = None

    def observe(self, at: datetime, busy_fraction: float) -> None:
        self.samples.append((at, busy_fraction))
        keep = timedelta(seconds=max(self.rule.up_for_s, self.rule.down_for_s) + 60)
        while self.samples and self.samples[0][0] < at - keep:
            self.samples.popleft()

    def _held(self, now: datetime, seconds: int, test) -> bool:
        """True if the samples cover the last `seconds` and all pass `test`."""
        if not self.samples or self.samples[0][0] > now - timedelta(seconds=seconds):
            return False
        return all(test(f) for t, f in self.samples if t >= now - timedelta(seconds=seconds))

    def decide(self, now: datetime, workers: int) -> Choice:
        r = self.rule
        if self.last_action and now < self.last_action + timedelta(seconds=r.cooldown_s):
            left = (self.last_action + timedelta(seconds=r.cooldown_s) - now).total_seconds()
            return Choice(
                "hold",
                f"Keeping {plural(workers)}: cooldown after the last action ({left:.0f} s left).",
            )
        if workers < self.max and self._held(now, r.up_for_s, lambda f: f > r.up_busy_fraction):
            self.last_action = now
            return Choice(
                "scale_out",
                f"Adding a worker ({workers} to {workers + 1}): over {r.up_busy_fraction:.0%} of "
                f"slots busy for {r.up_for_s} s.",
            )
        if workers > self.min and self._held(now, r.down_for_s, lambda f: f < r.down_busy_fraction):
            self.last_action = now
            return Choice(
                "scale_in",
                f"Removing a worker ({workers} to {workers - 1}): under {r.down_busy_fraction:.0%} "
                f"of slots busy for {r.down_for_s} s.",
            )
        latest = self.samples[-1][1] if self.samples else 0.0
        return Choice(
            "hold", f"Keeping {plural(workers)}: {latest:.0%} of slots busy, within the thresholds."
        )
