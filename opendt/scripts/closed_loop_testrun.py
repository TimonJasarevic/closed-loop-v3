"""An offline test run of the whole closed loop: sampler, decision loop (real OpenDC for the twin),
actuator (auto mode) and recorder, wired by topic as Kafka would, on a simulated clock in one-second
steps, against the STAND-IN cluster of odt_common.fns_sim instead of the FNS cluster.

It shows the software works end to end and produces a run directory the analysis reads. It does not
measure the real system: the stand-in's Job times and scheduling are assumptions. Not included: Kafka
itself and OpenDT's shadow twin (the simulator service), which need Docker.

    python scripts/closed_loop_testrun.py --scenario A --policy twin
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for service in ("sampler", "decision", "actuator", "recorder"):
    sys.path.insert(0, str(REPO / "services" / service))

from actuator.core import Actuator  # noqa: E402
from decision.loop import Decision  # noqa: E402
from odt_common.config import AppConfig  # noqa: E402
from odt_common.fns_sim import (  # noqa: E402
    SimulatedCluster,
    periodic_rate,
    step_rate,
    thinned_arrivals,
)
from odt_common.odc_runner import OpenDCRunner  # noqa: E402
from recorder.core import Recorder  # noqa: E402
from sampler.core import Sampler  # noqa: E402
from sampler.sources import SimSource  # noqa: E402

T0 = datetime(2026, 12, 1, 10, tzinfo=UTC)
OPENDC = REPO / "opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner"


def arrivals(args) -> tuple[list[float], float]:
    """Scenario A: FNS's periodic pattern; B: low, a step to peak, low again (one period each)."""
    if args.scenario == "A":
        duration = args.period * args.cycles
        rate = periodic_rate(args.min_rate, args.peak_rate, args.period)
    else:
        duration = args.period * 3
        rate = step_rate(args.min_rate, args.peak_rate, args.period)
    return thinned_arrivals(rate, args.peak_rate, duration, args.seed), duration


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--scenario", choices=("A", "B"), default="A")
    p.add_argument("--policy", choices=("twin", "threshold", "static"), default="twin")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument(
        "--forecast-method",
        choices=("rolling_average", "periodic"),
        help="override closed_loop.forecast.method; applies to twin policy",
    )
    p.add_argument("--config", default=str(REPO / "config/closed-loop.yaml"))
    p.add_argument("--runs-dir", default=str(REPO / "runs"))
    p.add_argument("--period", type=float, default=600)
    p.add_argument("--cycles", type=int, default=3)
    p.add_argument("--min-rate", type=float, default=0.02)
    p.add_argument("--peak-rate", type=float, default=0.18)
    p.add_argument("--work-s", type=float, nargs=2, default=(20, 40), help="stand-in Job work time")
    p.add_argument("--drain", type=float, default=600, help="max seconds after the last arrival")
    p.add_argument("--warmup", type=int, help="override closed_loop.warmup_s (e.g. short demos)")
    p.add_argument("--verbose", action="store_true", help="print every scaling decision and action")
    args = p.parse_args()

    config = AppConfig.load(args.config)
    update = {"policy": args.policy, "seed": args.seed, "actuator_mode": "auto"}
    if args.warmup is not None:
        update["warmup_s"] = args.warmup
    if args.forecast_method:
        update["forecast"] = config.closed_loop.forecast.model_copy(
            update={"method": args.forecast_method}
        )
    cfg = config.closed_loop.model_copy(update=update)
    config = config.model_copy(update={"closed_loop": cfg})
    offsets, duration = arrivals(args)
    run_id = f"test-{args.scenario}-{args.policy}-{cfg.forecast.method}-s{args.seed}-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    run_dir = Path(args.runs_dir) / run_id

    sim = SimulatedCluster(
        T0, offsets, accepting=cfg.starting_workers[args.policy], seed=args.seed,
        work_s=tuple(args.work_s), cpu_mhz=cfg.core_speed_mhz, namespace=cfg.cluster.namespace,
    )  # fmt: skip
    runner = OpenDCRunner(OPENDC) if args.policy == "twin" else None
    sampler = Sampler(cfg, SimSource(sim))
    decision = Decision(cfg, sim, runner, run_dir / "whatif", realtime=False)
    actuator = Actuator(cfg, sim, mode="auto")
    harness = {
        "harness": "offline test run: simulated clock, in-process bus, STAND-IN cluster "
        "(odt_common.fns_sim), not the FNS cluster; no Kafka, no shadow twin",
        "stand_in": {"jobs": len(offsets), "arrival_duration_s": duration, "work_s": args.work_s,
                     "min_rate": args.min_rate, "peak_rate": args.peak_rate, "period_s": args.period,
                     "cycles": args.cycles if args.scenario == "A" else None, "start": T0.isoformat()},
    }  # fmt: skip
    recorder = Recorder(run_dir, config, args.scenario, REPO, harness)
    subscribers = [decision, actuator, recorder]

    wall = time.monotonic()
    step = 0
    while True:
        now = T0 + timedelta(seconds=step)
        sim.advance(now)
        queue = sampler.tick(now) + decision.tick(now) + actuator.tick(now) + recorder.tick(now)
        while queue:
            topic, value, _ = queue.pop(0)
            if args.verbose and topic == "recommendation" and value["action"] != "hold":
                print(f"  t={step:5d}s  {value['id']} {value['action']}: {value['reason']}")
            elif args.verbose and topic == "action":
                print(f"  t={step:5d}s  {value['recommendation_id']} applied on {value['worker']}, "
                      f"confirmed={value['confirmed']}")  # fmt: skip
            for component in subscribers:
                if topic in component.topics:
                    queue += component.on_message(topic, value, now)
        done = step >= duration and sim.idle() and actuator.flight is None
        if done or step >= duration + args.drain:
            break
        if step % 300 == 0:
            accepting = len(sim.accepting)
            print(f"  t={step:5d}s  accepting={accepting}  jobs={len(sim.jobs)}  "
                  f"decisions={decision.number}", flush=True)  # fmt: skip
        step += 1

    recorder.metadata.update(
        {
            "late_tasks": sampler.late_tasks,
            "completed_jobs": sampler.completed,
            "twin_decision_seconds": decision.decision_seconds,
            "wall_seconds": round(time.monotonic() - wall, 1),
        }
    )
    recorder.close()
    print(json.dumps({"run": str(run_dir), "jobs": len(offsets), "simulated_s": step,
                      "decisions": decision.number, "actions": actuator.applied,
                      "wall_s": recorder.metadata["wall_seconds"]}))  # fmt: skip


if __name__ == "__main__":
    main()
