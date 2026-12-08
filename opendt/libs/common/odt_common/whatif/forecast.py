"""Select arrival forecasts without coupling model fitting to the decision policy."""

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime

from odt_common.config import ForecastConfig
from odt_common.whatif.estimator import arrival_rate, sample_arrivals
from odt_common.whatif.periodic import fit_periodic


@dataclass(frozen=True)
class ArrivalForecast:
    """Sampled what-if offsets and serializable diagnostics for later validation."""

    arrivals: list[float]
    diagnostics: dict


def forecast_arrivals(
    created: Iterable[datetime],
    origin: datetime,
    now: datetime,
    cfg: ForecastConfig,
    window_s: float,
    horizon_s: int,
    seed: int,
) -> ArrivalForecast:
    """Use only events observed by the caller and timestamped no later than now.

    Rolling average (including fallback) calls the original estimator and sampler
    unchanged. One deterministic sample is shared by all what-if candidates.
    Prediction bins contain expected counts, not noisy sampled counts.
    """
    created = list(created)
    rate = arrival_rate(created, now, window_s)
    model, detection = None, {"reason": "configured_rolling_average"}
    if cfg.method == "periodic":
        model, detection = fit_periodic(created, origin, now, cfg)
    start = (now - origin).total_seconds()
    arrivals = (
        model.sample(start, horizon_s, seed) if model else sample_arrivals(rate, horizon_s, seed)
    )
    predictions = []
    for offset in range(0, horizon_s, cfg.bin_s):
        width = min(cfg.bin_s, horizon_s - offset)
        expected = model.integral(start + offset, width) if model else rate * width
        predictions.append({"offset_s": offset, "duration_s": width, "expected_count": expected})
    return ArrivalForecast(
        arrivals,
        {
            "schema": 1,
            "cutoff": now.isoformat(),
            "origin": origin.isoformat(),
            "requested_method": cfg.method,
            "method": "periodic" if model else "rolling_average",
            **detection,
            "rolling_rate": rate,
            "model": asdict(model) if model else None,
            "seed": seed,
            "horizon_s": horizon_s,
            "sampled_count": len(arrivals),
            "predictions": predictions,
        },
    )
