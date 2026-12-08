"""The performance analysis of closed-loop runs (CLAUDE.md 10.2), from the recorder's files only.

    python scripts/analyze_runs.py runs/ --out runs/analysis

Per run, then per scenario and policy as the mean and min-max over repetitions:
- Performance: response time (completion - creation) and waiting time (start - creation, start =
  completion - execution duration) median and p95; throughput; % within the deadline.
- Elasticity (`versluis2018trace`, `ilyushkin2018autoscalers`): demand d_t = running + waiting
  Jobs, supply s_t = slots on accepting workers; A_U = mean(max(d-s, 0)), T_U = share with d > s;
  A_O, T_O with s - d.
- Efficiency: CPU utilization of accepting workers; average workers (accepting + draining);
  estimated energy (the topology's idle/max power model on measured CPU; no power meters);
  scaling actions.
- Twin accuracy: state accuracy (state checks passed, mean |twin - actual| per field); prediction
  accuracy as MAPE (`nicolae2026opendt`) of the chosen option's predicted p95 busy fraction
  against the observed one over the following horizon; late tasks. Two baselines for it: the
  share of predictions within 10% of the observation (OpenDT's NFR1 asks < 10% error at >= 90% of
  the time, `nicolae2026opendt`), and a naive "nothing changes" predictor whose forecast is the p95
  busy fraction of the horizon before the decision, scored on the same decisions. If the twin does
  not beat the naive MAPE, OpenDC adds no predictive value in that run.
- Scalability: decision latency (sample to applied action) and twin decision time vs. Jobs.
"""

import argparse
import json
import math
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

CHOSEN = {"hold": "keep", "scale_out": "add", "scale_in": "remove"}
COLORS = {"twin": "#257de0", "threshold": "#f47230", "static": "#00b894"}  # validated, fixed order
INK, MUTED, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"


def t(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(q / 100 * len(ordered)), 1) - 1]


def read(run: Path, name: str) -> list[dict]:
    path = run / f"{name}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def forecast_metrics(run: Path, created: dict, end: datetime | None) -> tuple[dict, list]:
    """Score expected counts against later recorded arrivals; never feeds back into fitting.

    Incomplete bins are excluded. Observed rates are noisy counts/bin, not oracle rates.
    Overlapping horizons are scored separately, as forecasts issued at different times.
    """
    rows, periods, methods = [], [], []
    for path in sorted((run / "whatif").glob("decision-*/forecast.json")):
        forecast = json.loads(path.read_text(encoding="utf-8"))
        methods.append(forecast["method"])
        model = forecast.get("model")
        if model:
            periods.append(model["period_s"])
        for prediction in forecast["predictions"]:
            start = t(forecast["cutoff"]) + timedelta(seconds=prediction["offset_s"])
            width = prediction["duration_s"]
            stop = start + timedelta(seconds=width)
            if end is None or stop > end:
                continue
            actual = sum(start <= time < stop for time in created.values())
            rows.append(
                {
                    "decision": path.parent.name,
                    "cutoff": forecast["cutoff"],
                    "method": forecast["method"],
                    "start": start.isoformat(),
                    "duration_s": width,
                    "expected_count": prediction["expected_count"],
                    "actual_count": actual,
                    "estimated_rate": prediction["expected_count"] / width,
                    "actual_rate": actual / width,
                    "period_s": model["period_s"] if model else None,
                }
            )
    errors = [row["estimated_rate"] - row["actual_rate"] for row in rows]
    return {
        "forecast_bins_scored": len(rows),
        "forecast_rate_mae": statistics.mean(abs(e) for e in errors) if errors else None,
        "forecast_rate_rmse": math.sqrt(statistics.mean(e * e for e in errors)) if errors else None,
        "detected_period_mean_s": statistics.mean(periods) if periods else None,
        "periodic_forecasts": methods.count("periodic"),
        "rolling_forecasts": methods.count("rolling_average"),
    }, rows


def policy_label(result: dict) -> str:
    """Keep the two twin forecasting methods separate in tables and plots."""
    if result["policy"] == "twin":
        return "twin/" + result.get("forecast_method", "rolling_average")
    return result["policy"]


def analyze(run: Path) -> dict:
    meta = json.loads((run / "metadata.json").read_text(encoding="utf-8"))
    cfg = meta["config"]["closed_loop"]
    states = read(run, "dc.state")
    events = read(run, "dc.events")
    tasks = {
        m["task"]["id"]: m["task"] for m in read(run, "dc.workload") if m["message_type"] == "task"
    }
    recs = read(run, "ctl.recommendation")
    actions = read(run, "ctl.action")

    created = {e["job_id"]: t(e["time"]) for e in events if e["event"] == "job_created"}
    done = {e["job_id"]: t(e["time"]) for e in events if e["event"] == "job_completed"}
    response, waiting = [], []
    for job, end in done.items():
        if job in created:
            r = (end - created[job]).total_seconds()
            response.append(r)
            if job in tasks:
                waiting.append(max(r - tasks[job]["duration"] / 1000, 0))
    span_min = (
        (max(done.values()) - min(created.values())).total_seconds() / 60 if done and created else 0
    )

    # samples: time, demand, supply, busy fraction, cpu, allocated workers
    samples = []
    for s in states:
        accepting = [w for w in s["workers"] if w["accepting"]]
        draining = [w for w in s["workers"] if not w["accepting"] and w["busy"] > 0]
        supply = sum(w["slots"] for w in accepting)
        busy = sum(w["busy"] for w in accepting)
        samples.append({
            "time": t(s["time"]),
            "demand": len(s["running_jobs"]) + len(s["queued_jobs"]),
            "supply": supply,
            "busy_frac": busy / supply if supply else 1.0,
            "cpu": statistics.mean(w["cpu_util"] for w in accepting) if accepting else 0.0,
            "allocated": accepting + draining,
        })  # fmt: skip
    n = len(samples)
    under = [max(x["demand"] - x["supply"], 0) for x in samples]
    over = [max(x["supply"] - x["demand"], 0) for x in samples]
    energy_wh = 0.0
    for a, b in zip(samples, samples[1:], strict=False):
        dt_h = (b["time"] - a["time"]).total_seconds() / 3600
        power = sum(
            cfg["idle_power_w"] + (cfg["max_power_w"] - cfg["idle_power_w"]) * w["cpu_util"]
            for w in a["allocated"]
        )
        energy_wh += power * dt_h

    checks = [r["state_check"] for r in recs if r.get("state_check")]
    field_err = {
        f: statistics.mean(abs(c["twin"][f] - c["actual"][f]) for c in checks) if checks else None
        for f in ("workers", "running", "queued")
    }

    # prediction accuracy: chosen option's predicted p95 vs observed p95 over the next horizon
    ape, naive_ape, end = [], [], samples[-1]["time"] if samples else None
    for r in recs:
        p = r.get("predicted_p95_busy") or {}
        chosen = CHOSEN[r["action"]]
        start = t(r["state_time"])
        if chosen not in p or end is None or (end - start).total_seconds() < cfg["horizon_s"]:
            continue
        window = [
            x["busy_frac"]
            for x in samples
            if 0 <= (x["time"] - start).total_seconds() < cfg["horizon_s"]
        ]
        observed = pct(window, 95)
        if observed:
            ape.append(abs(p[chosen] - observed) / observed)
            before = [
                x["busy_frac"]
                for x in samples
                if 0 < (start - x["time"]).total_seconds() <= cfg["horizon_s"]
            ]
            naive = pct(before, 95)
            if naive is not None:
                naive_ape.append(abs(naive - observed) / observed)

    by_rec = {r["id"]: r for r in recs}
    latency = {"scale_out": [], "scale_in": []}  # sample to applied action, per direction
    for a in actions:
        rec = by_rec.get(a["recommendation_id"])
        if a.get("applied_at") and rec:
            latency[rec["action"]].append(
                (t(a["applied_at"]) - t(rec["state_time"])).total_seconds()
            )
    forecast_summary, forecast_rows = forecast_metrics(run, created, end)
    worker_seconds = sum(
        len(a["allocated"]) * (b["time"] - a["time"]).total_seconds()
        for a, b in zip(samples, samples[1:], strict=False)
    )
    queues = [len(state["queued_jobs"]) for state in states]
    return {
        **forecast_summary,
        "forecast_method": cfg.get("forecast", {}).get("method", "rolling_average"),
        "allocated_worker_seconds": worker_seconds,
        "response_mean_s": statistics.mean(response) if response else None,
        "queue_mean": statistics.mean(queues) if queues else None,
        "queue_max": max(queues) if queues else None,
        "slo_violations": sum(r > cfg["deadline_s"] for r in response),
        "unfinished_jobs": len(created.keys() - done.keys()),
        "scaling_decisions": sum(r["action"] != "hold" for r in recs),
        "_forecasts": forecast_rows,
        "run": run.name,
        "scenario": meta["scenario"],
        "policy": meta["policy"],
        "seed": meta["seed"],
        # what the run steered: the recorder's SYSTEM label, else stand-in (offline) or live
        "system": meta.get("system")
        or ("stand-in cluster" if "stand_in" in meta else "live cluster"),
        "jobs": len(created),
        "completed": len(done),
        "response_median_s": pct(response, 50),
        "response_p95_s": pct(response, 95),
        "waiting_median_s": pct(waiting, 50),
        "waiting_p95_s": pct(waiting, 95),
        "throughput_per_min": len(done) / span_min if span_min else None,
        "deadline_pct": 100 * sum(r <= cfg["deadline_s"] for r in response) / len(response)
        if response
        else None,
        "A_U": sum(under) / n if n else None,
        "A_O": sum(over) / n if n else None,
        "T_U": sum(u > 0 for u in under) / n if n else None,
        "T_O": sum(o > 0 for o in over) / n if n else None,
        "cpu_util": statistics.mean(x["cpu"] for x in samples) if samples else None,
        "avg_workers": statistics.mean(len(x["allocated"]) for x in samples) if samples else None,
        "energy_wh": energy_wh,
        "scaling_actions": sum(bool(a.get("applied_at")) for a in actions),
        "decisions": len(recs),
        "state_accuracy_pct": 100 * sum(c["passed"] for c in checks) / len(checks)
        if checks
        else None,
        "state_abs_err": field_err,
        "prediction_mape_pct": 100 * statistics.mean(ape) if ape else None,
        "predictions_scored": len(ape),
        "within_10pct_pct": 100 * sum(e < 0.10 for e in ape) / len(ape) if ape else None,
        "naive_mape_pct": 100 * statistics.mean(naive_ape) if naive_ape else None,
        "latency_out_median_s": pct(latency["scale_out"], 50),
        "latency_in_median_s": pct(latency["scale_in"], 50),
        "late_tasks": meta.get("late_tasks"),
        "twin_decision_s": meta.get("twin_decision_seconds") or [],
        "_series": [(x["time"], x["demand"], x["supply"]) for x in samples],
        "_response": response,
    }


ROWS = [
    ("Arrival rate MAE (Jobs/s)", "forecast_rate_mae", 4),
    ("Arrival rate RMSE (Jobs/s)", "forecast_rate_rmse", 4),
    ("Detected period mean (s)", "detected_period_mean_s", 1),
    ("Periodic forecasts", "periodic_forecasts", 0),
    ("Rolling forecasts", "rolling_forecasts", 0),
    ("Response mean (s)", "response_mean_s", 1),
    ("Deadline violations (completed Jobs)", "slo_violations", 0),
    ("Unfinished Jobs", "unfinished_jobs", 0),
    ("Allocated worker-seconds", "allocated_worker_seconds", 1),
    ("Queue mean (sampled)", "queue_mean", 2),
    ("Queue max", "queue_max", 0),
    ("Scaling decisions", "scaling_decisions", 0),
    ("Response median (s)", "response_median_s", 1), ("Response p95 (s)", "response_p95_s", 1),
    ("Waiting median (s)", "waiting_median_s", 1), ("Waiting p95 (s)", "waiting_p95_s", 1),
    ("Throughput (Jobs/min)", "throughput_per_min", 2), ("Within deadline (%)", "deadline_pct", 1),
    ("A_U (slots)", "A_U", 2), ("A_O (slots)", "A_O", 2), ("T_U", "T_U", 2), ("T_O", "T_O", 2),
    ("CPU utilization", "cpu_util", 2), ("Average workers", "avg_workers", 2),
    ("Estimated energy (Wh)", "energy_wh", 0), ("Scaling actions", "scaling_actions", 1),
    ("State accuracy (%)", "state_accuracy_pct", 1), ("Prediction MAPE (%)", "prediction_mape_pct", 1),
    ("Predictions within 10% (%)", "within_10pct_pct", 1), ("Naive MAPE (%)", "naive_mape_pct", 1),
    ("Decision latency, scale-out, median (s)", "latency_out_median_s", 0),
    ("Decision latency, scale-in, median (s)", "latency_in_median_s", 0), ("Late tasks", "late_tasks", 1),
]  # fmt: skip


def table(results: list[dict]) -> str:
    out = []
    groups = defaultdict(list)
    for r in results:
        groups[(r["scenario"], policy_label(r))].append(r)
    for scenario in sorted({s for s, _ in groups}):
        policies = sorted(p for s, p in groups if s == scenario)
        reps = {p: len(groups[(scenario, p)]) for p in policies}
        out.append(f"\n### Scenario {scenario}\n")
        out.append("| Metric | " + " | ".join(f"{p} (n={reps[p]})" for p in policies) + " |")
        out.append("|---|" + "---|" * len(policies))
        for label, key, digits in ROWS:
            cells = []
            for p in policies:
                values = [r[key] for r in groups[(scenario, p)] if r[key] is not None]
                if not values:
                    cells.append("–")
                    continue
                m, lo, hi = statistics.mean(values), min(values), max(values)
                cells.append(f"{m:.{digits}f} [{lo:.{digits}f}–{hi:.{digits}f}]")
            out.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def style(ax):
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=9)


def figures(results: list[dict], out: Path, seed: int) -> list[Path]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    made = []
    for scenario in sorted({r["scenario"] for r in results}):
        runs = {
            policy_label(r): r for r in results if r["scenario"] == scenario and r["seed"] == seed
        }
        policies = sorted(runs)
        if not policies:
            continue
        system = " / ".join(sorted({runs[p]["system"] for p in policies}))
        # demand vs supply, one panel per policy, one y-scale
        fig, axes = plt.subplots(
            len(policies), 1, figsize=(9, 2.4 * len(policies)), sharex=True, sharey=True
        )
        axes = axes if len(policies) > 1 else [axes]
        for ax, policy in zip(axes, policies, strict=True):
            series = runs[policy]["_series"]
            t0 = series[0][0]
            minutes = [(x[0] - t0).total_seconds() / 60 for x in series]
            ax.step(
                minutes, [x[2] for x in series], where="post", color=COLORS["twin"], linewidth=2
            )
            ax.plot(minutes, [x[1] for x in series], color=COLORS["threshold"], linewidth=1.5)
            ax.text(
                minutes[-1], series[-1][2], "  supply (slots)", color=INK, fontsize=8, va="center"
            )
            ax.text(
                minutes[-1], series[-1][1], "  demand (Jobs)", color=INK, fontsize=8, va="center"
            )
            ax.set_title(f"{policy}", loc="left", fontsize=10, color=INK)
            style(ax)
        axes[-1].set_xlabel("minutes", color=MUTED, fontsize=9)
        fig.suptitle(
            f"Scenario {scenario}, seed {seed}: demand vs. supply ({system})",
            x=0.01,
            ha="left",
            fontsize=11,
            color=INK,
        )
        fig.legend(handles=[plt.Line2D([], [], color=COLORS["twin"], lw=2, label="supply: slots on accepting workers"),
                            plt.Line2D([], [], color=COLORS["threshold"], lw=1.5, label="demand: running + waiting Jobs")],
                   loc="upper right", frameon=False, fontsize=8)  # fmt: skip
        fig.tight_layout(rect=(0, 0, 0.93, 0.95))
        path = out / f"demand_supply_{scenario}.png"
        fig.savefig(path, dpi=150)
        plt.close(fig)
        made.append(path)

        # response times over all repetitions, one box per policy
        fig, ax = plt.subplots(figsize=(6, 3.2))
        data = [
            [
                v
                for r in results
                if r["scenario"] == scenario and policy_label(r) == p
                for v in r["_response"]
            ]
            for p in policies
        ]
        ax.boxplot(data, tick_labels=policies, widths=0.45, showfliers=True,
                   medianprops={"color": INK, "linewidth": 2},
                   boxprops={"color": MUTED}, whiskerprops={"color": MUTED}, capprops={"color": MUTED},
                   flierprops={"markersize": 3, "markeredgecolor": MUTED})  # fmt: skip
        ax.set_ylabel("response time (s)", color=MUTED, fontsize=9)
        ax.set_title(
            f"Scenario {scenario}: response times, all repetitions ({system})",
            loc="left",
            fontsize=10,
            color=INK,
        )
        style(ax)
        fig.tight_layout()
        path = out / f"response_{scenario}.png"
        fig.savefig(path, dpi=150)
        plt.close(fig)
        made.append(path)
    return made


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("runs", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--seed", type=int, default=42, help="repetition shown in the time-series figures"
    )
    args = p.parse_args()
    out = args.out or args.runs / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    runs = sorted(d for d in args.runs.iterdir() if (d / "metadata.json").exists())
    results = [analyze(r) for r in runs]
    public = [{k: v for k, v in r.items() if not k.startswith("_")} for r in results]
    (out / "metrics.json").write_text(json.dumps(public, indent=2), encoding="utf-8")
    forecast_rows = [
        {
            "run": r["run"],
            "scenario": r["scenario"],
            "seed": r["seed"],
            "forecast_method": r["forecast_method"],
            **row,
        }
        for r in results
        for row in r["_forecasts"]
    ]
    (out / "forecast-rates.json").write_text(json.dumps(forecast_rows, indent=2), encoding="utf-8")
    md = table(results)
    decision = [d for r in results for d in r["twin_decision_s"]]
    if decision:
        md += "\n\nTwin decision time (wall, this machine): " + ", ".join(
            f"{jobs} Jobs: {s:.1f} s" for jobs, s in sorted(decision)[:: max(len(decision) // 8, 1)]
        )
    (out / "metrics.md").write_text(md + "\n", encoding="utf-8")
    made = figures(results, out, args.seed)
    print(md)
    print("\n" + "\n".join(str(m) for m in made))


if __name__ == "__main__":
    main()
