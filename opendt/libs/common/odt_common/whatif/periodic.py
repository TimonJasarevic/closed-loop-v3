"""FFT detection, harmonic rate fitting and NHPP thinning from past arrivals only.

Methods: `numpy_fft`, `numpy_lstsq`, `lewis1979simulation` in REFERENCES.md.
No workload generator or generator settings are used. Times are seconds relative
to the observation origin. Reliability gates are heuristics, not a statistical guarantee.
"""

import math
import random
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from odt_common.config import ForecastConfig


@dataclass(frozen=True)
class PeriodicRate:
    """Nonnegative baseline + amplitude*cos(2*pi*t/period + phase), in Jobs/s."""

    period_s: float
    baseline: float
    amplitude: float
    phase: float

    def rate(self, seconds):
        """Evaluate the rate at seconds relative to the observation origin."""
        return np.maximum(
            0,
            self.baseline
            + self.amplitude * np.cos(2 * np.pi * np.asarray(seconds) / self.period_s + self.phase),
        )

    def integral(self, start: float, duration: float) -> float:
        """Expected arrivals in [start, start + duration), with times in seconds."""
        omega = 2 * math.pi / self.period_s
        return max(
            0.0,
            self.baseline * duration
            + self.amplitude
            / omega
            * (
                math.sin(omega * (start + duration) + self.phase)
                - math.sin(omega * start + self.phase)
            ),
        )

    def sample(self, start: float, horizon_s: float, seed: int) -> list[float]:
        """Exact NHPP thinning; sorted offsets from start within [0, horizon_s)."""
        rng = random.Random(seed)
        bound = self.baseline + self.amplitude
        offsets, offset = [], 0.0
        if bound <= 0:
            return offsets
        while True:
            offset += rng.expovariate(bound)
            if offset >= horizon_s:
                return offsets
            if rng.random() * bound < self.rate(start + offset):
                offsets.append(offset)


def _design(centers, frequency, width):
    """Bin-integrated harmonic design, avoiding midpoint amplitude attenuation."""
    angle = 2 * np.pi * frequency * centers
    scale = np.sinc(frequency * width)
    return np.column_stack((np.ones(len(centers)), scale * np.cos(angle), scale * np.sin(angle)))


def _fit(centers, rates, frequency, width):
    """Fit a sinusoid and constrain amplitude to baseline to keep every rate nonnegative."""
    design = _design(centers, frequency, width)
    baseline, cosine, sine = np.linalg.lstsq(design, rates, rcond=None)[0]
    baseline = max(0.0, float(baseline))
    amplitude = min(baseline, float(np.hypot(cosine, sine)))
    phase = float(np.arctan2(-sine, cosine))
    model = PeriodicRate(1 / frequency, baseline, amplitude, phase)
    predicted = baseline + amplitude * np.sinc(frequency * width) * np.cos(
        2 * np.pi * frequency * centers + phase
    )
    return model, predicted


def _refine(centers, rates, width, peak, minimum_cycles):
    """Find the least-squares frequency in the dominant FFT band of these bins only."""
    n = len(rates)
    frequencies = np.linspace(
        max(minimum_cycles, peak - 1) / (n * width),
        min(n / 4, peak + 1) / (n * width),
        81,
    )
    fits = [_fit(centers, rates, frequency, width) for frequency in frequencies]
    errors = [float(np.sum((rates - predicted) ** 2)) for _, predicted in fits]
    best = int(np.argmin(errors))
    return fits[best][0], errors[best]


def historical_validation(centers, rates, width, split):
    """Fit frequency and coefficients on a prefix; score untouched later historical bins.

    Returns the relative squared-error improvement over the training mean and the
    independently estimated training period. Suffix values cannot affect that period.
    """
    training = rates[:split]
    power = abs(np.fft.rfft(training - training.mean())) ** 2
    power[0] = 0
    peak = int(np.argmax(power))
    if peak == 0 or peak > len(training) / 4:
        return 0.0, None
    trained, _ = _refine(centers[:split], training, width, peak, 1)
    validation = np.array([trained.integral(t - width / 2, width) / width for t in centers[split:]])
    constant_error = float(np.sum((rates[split:] - training.mean()) ** 2))
    error = float(np.sum((rates[split:] - validation) ** 2))
    gain = 1 - error / constant_error if constant_error > 0 else 0.0
    return gain, trained.period_s


def fit_periodic(
    created: Iterable[datetime], origin: datetime, now: datetime, cfg: ForecastConfig
) -> tuple[PeriodicRate | None, dict]:
    """Fit complete observed bins before now, including empty bins since observation began.

    `origin` is when observation started, not the first arrival or a generator phase.
    Only the most recent history_s is used. A dominant FFT frequency must span at
    least min_cycles, exceed a Poisson-noise threshold, explain count variation,
    and predict the final historical third (at least one cycle) better than a
    constant training mean.
    Returns a model or None, and diagnostics with a stable rejection reason.
    """
    width = cfg.bin_s
    end_bin = math.floor((now - origin).total_seconds() / width)
    first_bin = max(0, end_bin - cfg.history_s // width)
    n = end_bin - first_bin
    diagnostics = {"bins": max(0, n), "bin_s": width, "reason": "insufficient_history"}
    if n < cfg.min_bins:
        return None, diagnostics
    seconds = np.array([(t - origin).total_seconds() for t in created if origin <= t <= now])
    start, end = first_bin * width, end_bin * width
    seconds = seconds[(seconds >= start) & (seconds < end)]
    counts = np.histogram(seconds, bins=n, range=(start, end))[0].astype(float)
    mean = float(counts.mean())
    if mean == 0 or np.var(counts) == 0:
        return None, {**diagnostics, "reason": "no_variation"}
    power = abs(np.fft.rfft(counts - mean)) ** 2
    power[0] = 0
    peak = int(np.argmax(power))
    # Check the overall dominant peak first: never reinterpret step/trend harmonics as cycles.
    if peak < cfg.min_cycles or peak > n / 4:
        return None, {**diagnostics, "reason": "insufficient_cycles_or_resolution"}
    strength = float(power[peak] / (n * mean))
    threshold = math.log((len(power) - 1) / cfg.significance)
    diagnostics.update(spectral_strength=strength, spectral_threshold=threshold)
    if strength < threshold:
        return None, {**diagnostics, "reason": "weak_spectrum"}
    centers = (np.arange(n) + first_bin + 0.5) * width
    rates = counts / width
    # FFT supplies the dominant band; refine within it to avoid frequency-grid bias.
    model, error = _refine(centers, rates, width, peak, cfg.min_cycles)
    r_squared = 1 - error / float(np.sum((rates - rates.mean()) ** 2))
    diagnostics.update(period_s=model.period_s, r_squared=r_squared)
    if r_squared < cfg.min_r_squared:
        return None, {**diagnostics, "reason": "weak_fit"}
    split = n - math.ceil(n / 3)
    gain, training_period = historical_validation(centers, rates, width, split)
    diagnostics.update(validation_gain=gain, validation_period_s=training_period)
    if gain < cfg.min_validation_gain:
        return None, {**diagnostics, "reason": "validation_failed"}
    return model, {**diagnostics, "reason": "reliable_periodicity"}
