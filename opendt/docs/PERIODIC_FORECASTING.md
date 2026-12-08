# Automatic periodic arrival forecasting

The twin supports `closed_loop.forecast.method: rolling_average` (default) and `periodic`. Both feed the same what-if evaluator, use the same snapshot and one shared arrival sample across candidates, and retain the same policy/scaling constraints. `periodic` automatically uses rolling average when its reliability checks fail. The workload generator is unchanged.

## Design and limits

The model observes only runtime `job_created` timestamps received by Decision. Observation starts at the first state snapshot. At each decision it ignores timestamps after the snapshot, drops arrivals outside the configured history, counts arrivals in complete fixed-width bins (including zero bins), and excludes the unfinished final bin. It reads no FNS formula, phase, period or generator configuration.

A demeaned real FFT identifies the strongest frequency. The dominant peak must represent at least three cycles and at least four bins per cycle; rejecting the overall low-frequency peak prevents interpreting the smaller harmonics of a step as repetition. A Poisson-noise spectral threshold and an explained-variance threshold reject weak signals. Least squares refines the frequency locally around the FFT peak and estimates baseline, cosine and sine coefficients with bin integration. Amplitude is capped at baseline, giving a nonnegative continuous rate. Phase is relative to the observation origin. The final historical third (at least one cycle) must be predicted better than a constant training mean before accepting the model. The validation model independently selects its frequency and fits coefficients using only the first two thirds; the final third cannot affect its fitted period. Once this check passes, the model fitted on all complete past bins is used for forecasting. This retrospective holdout is not a calibrated guarantee or continuous online validation.

Future arrivals are sampled by thinning a homogeneous Poisson process at the fitted maximum rate, accepting each point with probability fitted_rate / maximum_rate. See the [method reference](https://doi.org/10.1002/nav.3800260304). The seed is unchanged (`config seed + decision number`); rolling mode and fallback call the original rolling estimator and sampler. Exact future-bin expectations are saved separately from the stochastic sample.

Configuration lives in `config/closed-loop.yaml` and the validated `ForecastConfig`. `history_s=3600`, `bin_s=10`, `min_cycles=3`, `min_bins=24`, `significance=0.01`, `min_r_squared=0.15`, `min_validation_gain=0.05` are configurable defaults, not generator knowledge. There is no configured period. With defaults, resolvable periods are approximately 40–1200 seconds once history is full. A longer period needs more history; a shorter period needs smaller bins. Three cycles are a minimum: low rates/noisy signals can take longer or remain on fallback. The significance setting is a heuristic screening threshold, not a calibrated false-positive guarantee under overdispersion or repeated decisions.

One stationary sinusoid cannot represent multiple independent periods, abrupt regime changes or arbitrary waveforms. The historical check does not immediately detect a new step after a long periodic regime. Model uncertainty, online forecast scoring, missing-observation detection, duplicate-event handling beyond the existing sampler, and reactive safeguards are future extensions. Forecast accuracy is scored offline from recorded arrivals, never fed into fitting. A telemetry gap can look like zero arrivals. Retention is time-bounded and pruned on snapshots; memory within that window still scales with arrival volume.

## Setup (Linux, from this checkout)

These are commands for the user to run. No experiments were executed during implementation. Python 3.11+ and Java 21 are required for the existing offline OpenDC runner. The additional direct Python dependency is NumPy (already pinned in `constraints.txt`). Use a separate environment so the existing environment remains available:

```bash
cd /home/timon/Documents/CLS/CLS_Year2/DS/closed-loop-v3/opendt
uv venv .venv-periodic --python python3
uv pip install --python .venv-periodic/bin/python -c constraints.txt \
  -e 'libs/common[test]' numpy matplotlib ruff
export PYTHON="$PWD/.venv-periodic/bin/python"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export MPLCONFIGDIR=/tmp/opendt-matplotlib
java -version  # must report Java 21; set JAVA_HOME to your Java 21 installation if necessary
chmod u+x opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner
```

The Linux launcher was checked in without execute permission; the `chmod` is required on such checkouts. No new service, SciPy, scikit-learn, Kubernetes or Docker installation is needed for the offline comparison.

## Matched offline experiments using the existing runner

These runs use the existing stand-in cluster and real OpenDC what-if simulations. They test the software and modeled performance; they are not measurements of FNS hardware. The forecasting component sees only event timestamps, even though the separate runner configures the synthetic workload.

Create a fresh comparison directory and freeze a copy of the common configuration. Six cycles in Scenario A provide time to learn and then evaluate; the old three-cycle default mostly measures startup/fallback for a three-cycle detector. Scenario B retains the existing low/peak/low step workload (three 600-second segments).

```bash
set -euo pipefail
export COMPARE="$PWD/runs/forecast-comparison-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$COMPARE/logs"
cp config/closed-loop.yaml "$COMPARE/config.yaml"
git rev-parse HEAD > "$COMPARE/source-commit.txt"
git diff HEAD > "$COMPARE/source-changes.patch"
uv pip freeze --python "$PYTHON" > "$COMPARE/packages.txt"
# Includes uncommitted/new source files as well as tracked files:
tar --exclude='__pycache__' -czf "$COMPARE/source.tar.gz" \
  libs/common/odt_common services/decision services/sampler services/actuator services/recorder \
  scripts/closed_loop_testrun.py scripts/analyze_runs.py config/closed-loop.yaml \
  constraints.txt libs/common/pyproject.toml

run_case() {
  local scenario="$1" method="$2" seed="$3"
  "$PYTHON" scripts/closed_loop_testrun.py \
    --config "$COMPARE/config.yaml" --runs-dir "$COMPARE" \
    --policy twin --forecast-method "$method" --scenario "$scenario" --seed "$seed" \
    --period 600 --cycles 6 --min-rate 0.02 --peak-rate 0.18 \
    --work-s 20 40 --warmup 600 --drain 600 --verbose \
    > "$COMPARE/logs/${scenario}-${method}-s${seed}.log" 2>&1
}

# 1. Existing rolling-average approach, Scenario A:
run_case A rolling_average 42
# 2. New automatic periodic approach, identical Scenario A:
run_case A periodic 42
# 3. Both approaches under Scenario B:
run_case B rolling_average 42
run_case B periodic 42

# 4. Repeat the same matrix with additional matched seeds:
for seed in 43 44; do
  for scenario in A B; do
    for method in rolling_average periodic; do
      run_case "$scenario" "$method" "$seed"
    done
  done
done
```

Run sequentially and check each command's exit status. Use a new comparison directory for another campaign. All pairs share the frozen config, initial empty cluster with four accepting workers, six total workers, four slots/worker, workload seed and job-duration seed, rates, 600-second forecast horizon, 90-second decision cadence, 120-second boot delay, 600-second warm-up, worker limits 1–6, candidate deltas −1/0/+1, and scaling objective. Each runner invocation constructs a fresh simulated cluster; no manual reset is needed. The method is the sole configuration difference within a pair. With the same seed, the exogenous workload schedule is identical; the two forecasting algorithms intentionally produce different forecast samples.

The runner drains until idle or the configured drain limit; policies can therefore have different final recording times. Worker-seconds cover the full observed run, including draining. Report that duration difference and unfinished jobs rather than interpreting allocation as an equal-duration measure. For stricter paired forecast comparisons, use common cutoff/bin keys from `forecast-rates.json`; decision opportunities can differ because pending actions suppress forecasts.

## Retrieve metrics and diagnostics

Reuse the existing evaluator (now separates `twin/rolling_average` from `twin/periodic`):

```bash
"$PYTHON" scripts/analyze_runs.py "$COMPARE" --out "$COMPARE/analysis" --seed 42
cat "$COMPARE/analysis/metrics.md"
"$PYTHON" -m json.tool "$COMPARE/analysis/metrics.json"

# Each prediction bin: estimated/observed rates, expected/observed counts, method and period.
"$PYTHON" -m json.tool "$COMPARE/analysis/forecast-rates.json" | less

# Raw detector diagnostics and fitted baseline/amplitude/phase for every evaluated decision:
find "$COMPARE" -path '*/whatif/decision-*/forecast.json' -print
# Run progress, actions, failures:
less "$COMPARE/logs/A-periodic-s42.log"
# Existing recorder files:
find "$COMPARE" -name 'ctl.recommendation.jsonl' -o -name 'ctl.action.jsonl' \
  -o -name 'dc.state.jsonl' -o -name 'dc.events.jsonl'
```

`metrics.json` and `metrics.md` include arrival-rate MAE/RMSE (Jobs/s), accepted mean detected period, periodic/rolling forecast counts, mean/median/P95 response time, completed-job deadline violations, unfinished jobs, allocated worker-seconds, scaling decisions/actions, mean/max sampled queue length and existing busy-fraction prediction/state metrics. `forecast-rates.json` preserves per-bin estimated versus actual observed rates and per-decision periods; `forecast.json` also records rejected candidate periods, reasons, spectral strength, fit quality and validation gain. Only fully observed future bins are scored. Missing old forecast files produce null forecast accuracy rather than zero error.

Observed arrival rate means recorded count divided by bin duration, not the generator's latent intensity. MAE/RMSE includes Poisson noise; overlapping horizons are separate forecasts. Deadline violations count completed jobs exceeding `deadline_s`; unfinished jobs are reported separately because their final response is censored. Allocated workers mean accepting plus busy draining workers, not powered VMs. Queue mean is a snapshot mean; worker-seconds integrate the preceding snapshot between adjacent samples. The existing steering SLO remains predicted P95 busy fraction, distinct from the measured response deadline.

For fair performance conclusions, inspect both whole-run results (including learning/fallback) and the phase after detection. Do not select only seeds where periodic succeeds. Compare matching scenario/seed pairs before aggregating. Per-run metadata preserves effective config and seed; the frozen package/source files above supplement it.

## Existing live FNS path

For an already prepared cluster, the same nested `forecast` YAML settings select the method in the decision service. Existing `deploy/local/stack.sh`, `deploy/local/load.sh`, recorder and analysis entry points remain available. No generator edit is needed. Do not interpret the offline commands above as provisioning or live commands.

The default local load wrapper runs only three periods. Use it for an unchanged short comparison while expecting substantial fallback; a useful learned periodic phase needs a longer capture using the existing endpoint/capture CLI. Live matched runs additionally require identical initial cordons, no leftover jobs, fresh Kafka state, identical observer/source/images, matched seed and workload options, and equivalent hardware conditions; those cannot be reset by the forecaster. Follow the established live procedure in `docs/HANDOFF.md` for the target cluster.

Live decision artifacts are stored under `data/<run-id>/whatif` while recorder streams are under `runs/<run-id>`. After stopping the run and preserving its logs, copy the diagnostics beside the recordings before analysis:

```bash
RUN_ID=$(cat .run_id)
docker compose -f docker-compose.yml -f docker-compose.closed-loop.yml \
  -f deploy/local/compose.yml logs --no-color decision > "runs/$RUN_ID/decision.log"
cp -a "data/$RUN_ID/whatif" "runs/$RUN_ID/whatif"
"$PYTHON" scripts/analyze_runs.py runs --out runs/analysis
```

## Lightweight verification

```bash
"$PYTHON" -m pytest -q
for service in decision sampler actuator recorder; do
  "$PYTHON" -m pytest "services/$service/tests" -q
done
```

Tests use small synthetic histories and fixture recordings; the shared suite includes two small actual OpenDC checks. No full scenario runs, infrastructure deployment or benchmarks are part of verification.
