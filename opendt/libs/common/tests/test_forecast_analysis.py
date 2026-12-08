"""Small recorded fixtures validate scoring boundaries and method separation."""

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from odt_common.config import ClosedLoopConfig

SPEC = importlib.util.spec_from_file_location(
    "analyze_runs", Path(__file__).resolve().parents[3] / "scripts/analyze_runs.py"
)
analysis = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(analysis)


def test_forecast_bins_score_only_complete_observed_intervals(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    at = lambda s: (start + timedelta(seconds=s)).isoformat()  # noqa: E731
    forecast = {
        "cutoff": at(0),
        "method": "periodic",
        "requested_method": "periodic",
        "model": {"period_s": 120},
        "predictions": [
            {"offset_s": 0, "duration_s": 10, "expected_count": 2},
            {"offset_s": 10, "duration_s": 10, "expected_count": 3},
            {"offset_s": 20, "duration_s": 10, "expected_count": 100},
        ],
    }
    directory = tmp_path / "whatif/decision-0001"
    directory.mkdir(parents=True)
    (directory / "forecast.json").write_text(json.dumps(forecast))
    created = {i: start + timedelta(seconds=s) for i, s in enumerate([0, 5, 10, 15, 20])}
    metrics, rows = analysis.forecast_metrics(tmp_path, created, start + timedelta(seconds=20))
    assert len(rows) == 2
    assert [r["actual_count"] for r in rows] == [2, 2]
    assert metrics["forecast_rate_mae"] == pytest.approx(0.05)
    assert metrics["detected_period_mean_s"] == 120


def test_analysis_reports_resource_response_and_method(tmp_path):
    cfg = ClosedLoopConfig().model_dump(mode="json")
    metadata = {"config": {"closed_loop": cfg}, "scenario": "A", "policy": "twin", "seed": 42}
    (tmp_path / "metadata.json").write_text(json.dumps(metadata))

    def write(name, rows):
        (tmp_path / (name + ".jsonl")).write_text("\n".join(json.dumps(r) for r in rows))

    write(
        "dc.state",
        [
            {
                "time": f"2026-01-01T00:00:{s:02d}+00:00",
                "workers": [{"accepting": True, "slots": 4, "busy": 1, "cpu_util": 0.2}],
                "running_jobs": [1],
                "queued_jobs": [2, 3],
            }
            for s in [0, 10, 20]
        ],
    )
    write(
        "dc.events",
        [
            {"event": "job_created", "job_id": 1, "time": "2026-01-01T00:00:00+00:00"},
            {"event": "job_completed", "job_id": 1, "time": "2026-01-01T00:00:10+00:00"},
        ],
    )
    result = analysis.analyze(tmp_path)
    assert result["allocated_worker_seconds"] == 20
    assert result["response_mean_s"] == 10
    assert result["queue_mean"] == 2
    assert result["slo_violations"] == 0
    assert result["forecast_method"] == "rolling_average"
    other = {**result, "forecast_method": "periodic"}
    table = analysis.table([result, other])
    assert "twin/periodic (n=1)" in table
    assert "twin/rolling_average (n=1)" in table


def test_plots_keep_both_forecasting_methods(tmp_path):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    results = [
        {
            "scenario": "A",
            "policy": "twin",
            "forecast_method": method,
            "seed": 42,
            "system": "fixture",
            "_response": [1, 2, 3],
            "_series": [(start, 1, 4), (start + timedelta(seconds=10), 2, 4)],
        }
        for method in ["rolling_average", "periodic"]
    ]
    made = analysis.figures(results, tmp_path, 42)
    assert len(made) == 2
    assert all(path.stat().st_size > 1000 for path in made)
