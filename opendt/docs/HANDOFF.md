# Handoff

Last updated: 2026-12-08. Periodic forecasting is implemented and locally verified; no new experiments or infrastructure runs were executed. See [the reproduction guide](PERIODIC_FORECASTING.md). The live-run evidence below remains historical (2026-12-04). Historical December 4 changes: [`changes/2026-12-04.md`](changes/2026-12-04.md). Re-planning (decisions D1–D11, roles): [`decisions/2026-12-04-replanning.md`](decisions/2026-12-04-replanning.md), `OWNERS.md`. Not recorded yet: the outcome of the supervisor demo.

## Current state

Automatic observation-only periodic forecasting is available under `closed_loop.forecast.method: periodic`; rolling average remains the default and exact fallback. FFT detection, constrained sinusoidal fitting, independent historical holdout fitting and NHPP thinning are modular in `whatif/periodic.py` and `whatif/forecast.py`. Decision retains sufficient past events and writes per-decision diagnostics without changing Kafka contracts. Existing scenario runner and analysis scripts now select/compare forecasting methods. The workload generator is unchanged.

Verification on Linux/Python 3.12 with repository-pinned dependencies: 127 shared-library tests, 20 decision, 6 sampler, 8 actuator and 1 recorder test passed (162 total), including two small actual OpenDC integration checks. Ruff passed on changed Python files. The bundled Linux OpenDC launcher needed execute permission; its content is unchanged. Review identified and resolved leakage within historical validation: the validation frequency now comes only from the training prefix. Test environment: `/tmp/opendt-periodic-venv`; no full experiments, Kubernetes workloads, deployment or benchmarks ran. User-run matched scenario/seed commands, metrics definitions and model limits are in [PERIODIC_FORECASTING.md](PERIODIC_FORECASTING.md).

The full closed loop **runs live on a local Kubernetes cluster** (kind) that runs FNS's own application, observer and scheduler: the twin scaled out and back in by itself, every action confirmed. It has **not** run on the course machines (FNS cluster not provisioned).

- **Repositories (local only, nothing pushed; remotes still point at atlarge-research):**
  - `Code/opendt`, branch `feat/contracts`: `4ec6875` (closed loop), `e441026` (local cluster, policy options, baselines, fixes).
  - `Code/continuum`, branch `feat/step-pattern`: `b51ff80` (Scenario B step pattern).
- **Code:** `libs/common/odt_common/` (contracts, what-if estimator and evaluator on OpenDC, `fns.py`, `service.py`), `services/{sampler,decision,actuator,recorder}/`, `docker-compose.closed-loop.yml`, `scripts/{closed_loop_testrun,analyze_runs,opendt_cli}.py`, `scripts/demo.sh`, **`deploy/local/`** (local cluster).

## What works (verified)

- Tests pass: libs/common 69 (needs Java 21), sampler 6, decision 17, actuator 8, recorder 1, plus upstream suites. Run each folder separately (`cd services/x && pytest tests`), as `make test` does. Ruff passes.
- All Docker images build.
- **Local cluster** (`deploy/local/up.sh`): 3 workers × 2 Job slots, FNS's packing scheduler, metrics-server, FNS adapter + observer. A real image batch runs as a Job in about 22 s.
- **Live loop** (run `runs/2026_12_04_17_01_11`, shortened Scenario A, twin, auto): scale-out 2→3 (applied after the 120 s boot delay, confirmed 4 s later), scale-in 3→2 (confirmed 3 s later); 95/95 Jobs done, all within the deadline.
- **Full-length run** (`runs/2026_12_04_18_08_03`, Scenario A, 10-minute cycles, twin, auto; analysis in `runs/2026_12_04_18_08_03-analysis/`): 4 scaling actions, all confirmed within 6 s; 163/163 Jobs, 96.3% within the deadline, response median 26 s / p95 79 s; prediction MAPE 15%, but the naive baseline scores 0% because the observed p95 busy fraction was always 100% (see open problem 5).

## Open problems

1. **Exact state check skips decisions under load** (4 of 9 in the first run): the observer's snapshot lags Kubernetes by seconds. Team to choose: keep, allow ±1 Job, or read Kubernetes directly (`DECISIONS.md`).
2. **The twin reacts late** (5-minute rate window + boot delay): D4.
3. Prediction accuracy: measured once (see 5), not yet meaningful.
4. Local-cluster caveats: workers share the laptop's CPUs, no Prometheus (task records lack CPU fragments), no endpoint VM. Ask Matthijs whether it counts as the in-vitro system (D11).
5. **p95 busy fraction saturates at 100% on a small cluster**, so prediction accuracy (and the naive baseline) is not informative there; the twin under-predicts peaks and scaled out late in cycle 3 (`DECISIONS.md`).

## How to run locally (Git Bash, from `Code/opendt`)

```bash
export PATH="/c/Users/alfon/tools/bin:$PATH"       # kind, kubectl
bash deploy/local/up.sh                             # cluster (reused if it exists)
kubectl --context kind-fns-local -n fns-demo delete jobs --all   # clean start, then
kubectl --context kind-fns-local -n fns-demo rollout restart deployment/image-batch-adapter
kubectl --context kind-fns-local cordon fns-local-worker3        # start with 2 workers (twin)
CONFIG=./config/closed-loop-local-auto.yaml bash deploy/local/stack.sh up A-local   # fresh Kafka
PERIOD=600 bash deploy/local/load.sh A 42           # Scenario A; B for the burst
bash deploy/local/stack.sh down
```

Restart the adapter only **after** deleting Jobs, or the new observer records them again. `stack.sh up` wipes Kafka so a run's files hold only that run.

## Development environment

- Windows 11, 14 GB RAM, Docker Desktop (WSL2, ~6.7 GB for Docker). Close other apps before runs; the laptop must not sleep during a run.
- kind v0.33.0 and kubectl in `C:/Users/alfon/tools/bin`; Java 21 in `C:/Users/alfon/tools/jdk-21` (`JAVA_HOME`); venv `.venv` (`.venv/Scripts/python`).
- Git Bash rewrites `/paths` for `docker exec` / `kubectl exec`: prefix `MSYS_NO_PATHCONV=1`.
- `.gitattributes` keeps shell scripts and the OpenDC launcher on LF (CRLF broke OpenDC in containers).
- The repository is inside OneDrive; consider moving it out.

## Next steps

1. Scenario B and the threshold and static policies on the local cluster (one run ≈ 35 min).
2. Team: state check option, D2 and other "Proposed" rows, names in `OWNERS.md`, demo outcome; ask Matthijs about D11.
3. Role C: create the GitHub fork and push both branches (ask the team first).
4. Role A: course machines (provision, `prepare`, `check`, one `--control-arm none` capture). Moving there = kubeconfig + slot settings (`config/closed-loop.yaml`).
5. Twin lag fix (D4), report skeleton (LaTeX), experiment runner.

## Where data lives

- Local runs: `Code/opendt/runs/2026_12_04_*` (gitignored); the 16:21 one is a short smoke test, the 17:01 one includes messages from 16:21 (bug since fixed; filtered copy analysed in `runs/2026_12_04_17_01_11-analysis/`).
- Offline test runs: `runs/test-*`, `runs/analysis/`.
- No course-cluster recordings yet.
