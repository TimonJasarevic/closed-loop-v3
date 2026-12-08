"""Observation-only periodic forecasts against independent synthetic Poisson counts."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from odt_common.config import ForecastConfig
from odt_common.whatif.estimator import arrival_rate, sample_arrivals
from odt_common.whatif.forecast import forecast_arrivals
from odt_common.whatif.periodic import fit_periodic

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def history(period=120, amplitude=0.7, seed=42, duration=1800, kind="periodic"):
    rng = np.random.default_rng(seed)
    centers = np.arange(duration) + 0.5
    rate = 1 + amplitude * np.cos(2 * np.pi * centers / period + 0.6)
    if kind == "noise":
        rate = np.ones(duration)
    if kind == "step":
        rate = np.where((centers > duration / 3) & (centers < 2 * duration / 3), 2, 0.2)
    counts = rng.poisson(rate)
    seconds = np.repeat(np.arange(duration), counts)
    return [T0 + timedelta(seconds=float(t + rng.random())) for t in seconds]


@pytest.mark.parametrize("period", [83, 120, 237])
@pytest.mark.parametrize("amplitude", [0.4, 0.9])
@pytest.mark.parametrize("seed", [4, 42, 123])
def test_detects_period_and_fits_parameters(period, amplitude, seed):
    model, diagnostics = fit_periodic(
        history(period, amplitude, seed), T0, T0 + timedelta(seconds=1800), ForecastConfig(bin_s=5)
    )
    assert model is not None, diagnostics
    assert model.period_s == pytest.approx(period, rel=0.04)
    assert model.baseline == pytest.approx(1, abs=0.12)
    assert model.amplitude == pytest.approx(amplitude, abs=0.16)
    assert np.min(model.rate(np.arange(0, 3600))) >= 0


@pytest.mark.parametrize("kind", ["noise", "step"])
@pytest.mark.parametrize("seed", range(10))
def test_nonperiodic_rejected(kind, seed):
    model, _ = fit_periodic(
        history(seed=seed, kind=kind), T0, T0 + timedelta(seconds=1800), ForecastConfig(bin_s=5)
    )
    assert model is None


def test_fallback_is_exact_original_estimator():
    now = T0 + timedelta(seconds=50)
    created = history(duration=50)
    result = forecast_arrivals(created, T0, now, ForecastConfig(method="periodic"), 300, 120, 5)
    assert result.diagnostics["method"] == "rolling_average"
    assert result.diagnostics["reason"] == "insufficient_history"
    assert result.arrivals == sample_arrivals(arrival_rate(created, now, 300), 120, 5)
    baseline = forecast_arrivals(created, T0, now, ForecastConfig(), 300, 120, 5)
    assert baseline.arrivals == result.arrivals


def test_future_and_partial_bin_observations_cannot_change_fit():
    created = history()
    now = T0 + timedelta(seconds=1802)
    cfg = ForecastConfig(method="periodic", bin_s=5)
    a = forecast_arrivals(created, T0, now, cfg, 300, 120, 5)
    future = [now + timedelta(seconds=1)] * 10000
    partial = [T0 + timedelta(seconds=1801)] * 10000
    b = forecast_arrivals(created + future + partial, T0, now, cfg, 300, 120, 5)
    assert a.arrivals == b.arrivals
    assert a.diagnostics["model"] == b.diagnostics["model"]


def test_thinning_matches_integrated_rate_and_phase():
    model, _ = fit_periodic(history(), T0, T0 + timedelta(seconds=1800), ForecastConfig(bin_s=5))
    edges = np.arange(0, 121, 10)
    samples = [model.sample(1800, 120, seed) for seed in range(300)]
    observed = sum(np.histogram(s, edges)[0] for s in samples) / len(samples)
    expected = np.array([model.integral(1800 + t, 10) for t in edges[:-1]])
    assert np.allclose(observed, expected, rtol=0.12, atol=0.4)
    assert np.corrcoef(observed, expected)[0, 1] > 0.98
    assert samples[0] == model.sample(1800, 120, 0)
    assert samples[0] != samples[1]
    assert all(s == sorted(s) and all(0 <= t < 120 for t in s) for s in samples)


def test_zero_history_and_invalid_configuration():
    assert fit_periodic([], T0, T0 + timedelta(seconds=1800), ForecastConfig())[0] is None
    for kwargs in ({"bin_s": 0}, {"history_s": 1}, {"method": "oracle"}, {"min_cycles": 1}):
        with pytest.raises(ValueError):
            ForecastConfig(**kwargs)


@pytest.mark.parametrize("period", [200, 400, 600])
@pytest.mark.parametrize("seed", [42, 43, 44])
def test_sparse_job_arrivals_at_default_bin_width(period, seed):
    rng = np.random.default_rng(seed)
    centers = np.arange(3600) + 0.5
    counts = rng.poisson(0.1 + 0.08 * np.cos(2 * np.pi * centers / period))
    created = [
        T0 + timedelta(seconds=float(t + rng.random())) for t in np.repeat(np.arange(3600), counts)
    ]
    model, diagnostics = fit_periodic(created, T0, T0 + timedelta(seconds=3600), ForecastConfig())
    assert model is not None, diagnostics
    assert model.period_s == pytest.approx(period, rel=0.07)


def test_rolling_average_filters_future_and_ignores_long_history():
    now = T0 + timedelta(seconds=1800)
    created = history() + [now + timedelta(seconds=1)] * 100
    result = forecast_arrivals(created, T0, now, ForecastConfig(), 300, 123, 42)
    assert result.arrivals == sample_arrivals(arrival_rate(created, now, 300), 123, 42)
    assert result.diagnostics["predictions"][-1]["duration_s"] == 3


def test_bounded_history_excludes_old_regime():
    now = T0 + timedelta(seconds=3600)
    recent = [t + timedelta(seconds=1800) for t in history(period=120)]
    cfg = ForecastConfig(history_s=1800, bin_s=5)
    a, _ = fit_periodic(recent, T0, now, cfg)
    b, _ = fit_periodic(history(period=237) + recent, T0, now, cfg)
    assert a == b


def test_validation_frequency_is_fit_on_training_prefix_only():
    from odt_common.whatif.periodic import historical_validation

    centers = np.arange(360) * 5 + 2.5
    prefix = 1 + 0.8 * np.cos(2 * np.pi * centers[:240] / 120)
    same = np.r_[prefix, 1 + 0.8 * np.cos(2 * np.pi * centers[240:] / 120)]
    changed = np.r_[prefix, 1 + 0.8 * np.cos(2 * np.pi * centers[240:] / 83)]
    gain, period = historical_validation(centers, same, 5, 240)
    changed_gain, changed_period = historical_validation(centers, changed, 5, 240)
    assert period == changed_period
    assert period == pytest.approx(120, rel=0.01)
    assert gain > 0.9
    assert changed_gain < 0
