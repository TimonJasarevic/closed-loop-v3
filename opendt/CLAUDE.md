# CLAUDE.md: Closed-loop OpenDT (Distributed Computing Systems lab, VU 2026)

This file is the working brief for any Claude Code session on this project. It lives at the root of our fork of OpenDT. Read it fully before changing anything.

## 0. Ground rules (read first)

1. **Sources of truth, in order:** the assignment brief, the supervisors' feedback (section 14), this file, then your own judgement. If they conflict, stop and ask the human.
2. **Verify before relying.** Every fact about OpenDT and FNS below was checked on 2026-11-27 against OpenDT `master` at commit `21da08c` and Continuum branch `codex/fns-2026-10-08` at commit `0a72e11`. If either repository has moved, re-check the facts you depend on and update this file.
3. **External code must be referenced every time.** Section 4 is mandatory, not optional. No exceptions for "small" snippets.
4. **Stay in scope.** Section 3 lists what we will not build. Do not add features outside it without the human's explicit approval.
5. **Ask before anything destructive or shared:** deleting Kubernetes namespaces, re-running FNS `prepare`, rebuilding guests, changing the message formats in section 7, or copying code whose license is missing or incompatible.
6. **Never commit secrets:** kubeconfigs, course-account credentials, SSH keys, `.env` files. Keep them in gitignored paths and pass them in by environment variable or mounted file.
7. **At the end of every session,** update `docs/HANDOFF.md` (section 13) so the next person or session can continue.

## 1. The project in brief

We extend OpenDT, an existing datacenter digital twin that only works in-silico (it replays a recorded SURF trace through its `dc-mock` service), into a **closed-loop digital twin** of a small real (in-vitro) system: the FNS Kubernetes cluster built with Continuum. The twin observes the cluster live, uses OpenDC to predict the outcome of scaling options, recommends the best one in human- and machine-readable form, and applies it to the real cluster. Autoscaling is the **use case**; the research topic is closed-loop digital twins (supervisor feedback, comment 2).

- **Course:** Distributed Computing Systems (X_400130), large lab exercise. Supervisors: Radu Nicolae (OpenDT) and Matthijs Jansen (Continuum/FNS).
- **Team:** Max Wong, Swapnil Dalela, Alfonso Gondra Ostos, Wessel, Timon. Component owners are recorded in `docs/OWNERS.md` (create it; section 6 suggests five roles).
- **Deadlines:** live demo with a 7-slide deck **before 4 December 2026** (aim for a dry run on 3 December). Final report **22 December 2026**.
- **Status:** the design was approved with comments (section 14). Implementation starts now.

## 2. Hard requirements (from the assignment)

- The code is a **fork of OpenDT**. New work lives in that fork.
- **OpenDC** (the discrete-event simulator OpenDT already bundles) is the core predictive component.
- **Closed loop with an in-vitro system:** observe → predict → recommend → act → observe the effect, on the FNS cluster.
- **Integrate OpenDT with the FNS in-vivo version** (Continuum branch `codex/fns-2026-10-08`). Our integration: the sampler feeds OpenDT from the FNS observer, and our actuator steers the FNS cluster.
- **At least 2 autoscaling scenarios** in experiments.
- **Live demo** with all components connected and working online, plus an analysis of how well the twin works in each experiment.
- **Recommendations in two formats:** machine-readable JSON and a one-sentence human explanation.
- **No library that provides mandatory functionality.** Do not use an off-the-shelf autoscaler (for example Kubernetes HPA or Karpenter) or a digital-twin framework as our decision logic. Ordinary libraries (the Kubernetes Python client, Kafka client, pandas, pydantic) are fine. If in doubt, ask the human, who will ask the supervisors.

## 3. Team rules: scope and parallel work

These two rules come from the team and override convenience:

- **P1, focused scope:** one real system (the FNS cluster), one SLO, one type of action (one worker more or fewer), two scenarios. Do a few things well rather than many things partly.
- **P2, parallel development:** independent services, each in its own folder and container, that only talk through the Kafka messages in section 7. Each component must be buildable and testable alone, against recorded or fake inputs.

**Out of scope** (do not build unless the human says so):

- Response-time *prediction* (we predict slot usage; response times are only measured).
- Statistical forecasting models beyond rolling average and the observation-only periodic estimator explicitly requested on 2026-12-08.
- Reinforcement learning (the professor advised against it).
- Calibration changes (OpenDT's calibrator tunes a power model, and the FNS cluster has no power meters).
- New dashboards or UIs. Reuse OpenDT's Grafana; the approval step is a command-line prompt.
- Scaling more than one worker per decision; booting or stopping real VMs.
- Fault tolerance beyond "a crashed service can be restarted and rebuilds its state from Kafka".
- Multiple clusters; deployment as a hosted service.
- **Experiment 2 from the design document** (comparison with HPA and Karpenter on a web app). It is pending a team decision; Karpenter needs a cloud provider or a Cluster API–managed cluster, and HPA scales Deployments, not Jobs. Do not start it unless the human confirms.

### 3.1 Deviations from the approved design document

The supervisors approved `Distributed_Systems_design (3).pdf`. Where this file narrows or changes it, the report must say so and why. Keep this list current; record each change in `docs/DECISIONS.md`.

| Design document | Here | Reason |
|---|---|---|
| §5.2 Experiment 2: twin vs. HPA and Karpenter on a web app, response-time SLO, trend detection, +2/−1 scaling | Pending team decision. Default replacement: Scenarios A (cyclic) and B (burst) on the Experiment 1 setup, against threshold and static (section 10) | Karpenter needs a cloud provider or Cluster API; HPA scales Deployments, not Jobs; +2 breaks rule P1; response-time prediction is out of scope |
| §2.1, §4: the twin "corrects its model" when telemetry diverges; the digital orchestrator calibrates | No calibration; divergence is measured (state accuracy, MAPE) and the state check skips decisions on stale or mismatched state | OpenDT's calibrator tunes a power model and the FNS cluster has no power meters |
| §4 Interface: API server serves CPU usage, traffic and Job completion time; web interface displays them | No API or dashboard changes; the shadow twin uses OpenDT's Grafana unchanged; the CLI is the actuator's y/n prompt | Scope rule P1; analysis comes from the recorder's `runs/` files |
| §4: sampler gathers data periodically at an operator-chosen frequency | Push-based: Job events as they happen, measurements every 5 s (section 6.1) | Supervisor feedback (section 14) |
| §5.1 owners: A sampler, B what-if, C decision loop + actuator, D experiments (three authors) | Six roles A–F (2026-12-04, `docs/OWNERS.md`): cluster lead, actuator + cluster operations, integration, policy + simulation, experiments + analysis, report + coordination | Six team members; the cluster is the bottleneck |
| §6 Table 1 "Decision time: time from sample to applied action" | Decision latency (section 10.2), from `state_time` in `ctl.recommendation` | Needed a snapshot timestamp in the contract |
| §5.1 worked example: 7 waiting + 14 running = 21 Jobs, yet "15 of 20 slots busy" with 5 workers | Use for slides: 4 workers (16 slots); 2 waiting + 13 running; predicted p95 busy keep 15/16 = 94% (too full), add 15/20 = 75% (fine), remove 12/12 = 100% (too full) → add one worker | The original numbers do not add up (21 Jobs would fill 20 slots) |

## 4. External code and references policy (mandatory)

We will reuse code from other GitHub repositories (at least FNS/Continuum and OpenDT itself). Every use must be traceable, both for academic honesty and because the report must cite it.

### 4.1 What counts as "external code"

Anything you did not write from scratch for this project:

- Copied code, even one function or a few lines.
- Adapted or ported code (same logic, changed names, structure or language).
- Code that closely follows another implementation's structure, even if retyped.
- Configuration, manifests, Dockerfiles or scripts taken from another repository.
- Algorithms or formulas taken from a paper or documentation (these are cited, see 4.5).
- Snippets from documentation pages, blog posts or Stack Overflow. Stack Overflow content is CC BY-SA and requires attribution; prefer rewriting it.

### 4.2 Check the license before copying

| Source | License (verified) | What it means for us |
|---|---|---|
| FNS / Continuum (`atlarge-research/continuum`) | MIT, "Copyright (c) 2022 @Large Research" | May copy and adapt; must keep the copyright notice and license text |
| OpenDC binary bundled in OpenDT (`opendc/bin/OpenDCExperimentRunner/LICENSE-OpenDC.txt`) | MIT, "Copyright (c) 2017 AtLarge Research" | Same |
| OpenDT (`atlarge-research/opendt`) | **No license file at commit `21da08c`** | We are required to fork it, so modifying it in our fork is expected. Do not copy OpenDT code into other repositories, and ask the supervisors before publishing our fork publicly (the open-source bonus needs a license decision) |
| Anything else | Check its LICENSE file first | MIT, BSD or Apache-2.0: allowed with attribution. GPL, AGPL or no license: **do not copy**; ask the human |

### 4.3 How to record every use (all four steps, every time)

1. **Header comment** at the top of the file or directly above the function:
   ```python
   # Adapted from: https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/opendt_observer.py#L1200-L1260
   # Original license: MIT, Copyright (c) 2022 @Large Research (see LICENSES/continuum-MIT.txt)
   # Changes: publishes to Kafka instead of appending to JSONL; removed Prometheus client.
   ```
   Always link to a **specific commit**, never to a branch name, so the reference stays valid.
2. **License text:** for MIT/BSD/Apache sources, keep a copy of the original license in `LICENSES/<project>-<license>.txt`.
3. **`THIRD_PARTY.md` entry** at the repository root, one row per reuse:

   | Our file | Source (URL at commit) | License | Type (copied / adapted / ported / pattern) | What changed |
   |---|---|---|---|---|

   Add a second table for **dependencies** (package, version, license) whenever you add a package to `pyproject.toml` or a Dockerfile.
4. **Commit message:** include a line `Adapted-from: <URL at commit>` for every commit that introduces external code.

### 4.4 Code written with AI help

Code generated in a Claude Code session is our own work, **unless** it reproduces or closely follows a known source (for example FNS's observer or controller logic). In that case, treat it as external code and record it as above. If you read an FNS file to write ours, reference that file.

### 4.5 Methods from papers and documentation

When code implements a method from a paper or documentation, cite it in the docstring with the **BibTeX key used in our report**, and list it in `REFERENCES.md`:

| Method | Cite as | Where |
|---|---|---|
| Threshold autoscaling rule (thresholds, durations, cooldown, min/max) | `Autoscaling_approaches` (Lorido-Botran et al. 2014) | threshold policy |
| Elasticity metrics (A_U, A_O, T_U, T_O) | `versluis2018trace`, `ilyushkin2018autoscalers` | analysis |
| Prediction error as MAPE | `nicolae2026opendt` | analysis |
| OpenDT architecture and services | `OpenDT`, `OpenDT_architecture` | design docs |
| FNS environment, observer, C−1 slot convention, admission-delay idea | `FNS` | sampler, evaluator, actuator |
| OpenDC simulator | `OpenDC` | evaluator |

Before every commit, check: does any new file contain external code without a header? Is `THIRD_PARTY.md` up to date?

## 5. Verified facts about the systems

### 5.1 OpenDT (our base repository)

- **Layout:** `services/{api,calibrator,dc-mock,grafana,kafka-init,simulator}`; shared library `libs/common/odt_common/` with `config.py`, `models/{task,fragment,topology,consumption}.py`, `odc_runner/runner.py`, `task_accumulator.py`, `result_cache.py`, `utils/kafka.py`; configuration in `config/default.yaml`; the SURF workload in `workload/SURF`; the OpenDC binary in `opendc/bin/OpenDCExperimentRunner`.
- **Tooling:** Python ≥ 3.11 with `uv`; Docker Compose. Make targets: `setup`, `up`, `down`, `test`, `lint`, `logs-<service>`, `shell-<service>`. `make up` checks the config, then starts the stack. `make test` runs each folder's `tests/` separately (`libs/common`, `services/api`, `services/dc-mock`, `services/simulator`, `services/calibrator`, `services/grafana`); **add our new services to that loop**. `make lint` runs Ruff (line length 100, target py311).
- **Config is strict:** `config.py` models use `extra="forbid"`, so a new YAML section (for example `closed_loop:`) must also be added as a model in `config.py`, or startup fails.
- **Kafka topics** (`config.py`, `TOPICS`):

  | Logical name | Topic | Notes |
  |---|---|---|
  | workload | `dc.workload` | 24 h retention |
  | power | `dc.power` | 1 h retention |
  | topology | `dc.topology` | compacted |
  | system | `sys.config` | compacted |
  | sim_topology | `sim.topology` | compacted |

- **Message formats on `dc.workload`** (from `dc-mock`'s workload producer):
  - Task: `{"message_type": "task", "timestamp": <ISO>, "task": <Task as JSON>}`
  - Heartbeat: `{"message_type": "heartbeat", "timestamp": <ISO>}`. The simulator treats a heartbeat for time t as "all tasks submitted before t have arrived".
- **Models:**
  - `Task`: `id` int, `submission_time` UTC datetime, `duration` in **milliseconds**, `cpu_count`, `cpu_capacity` (**MHz per core**), `mem_capacity` (MB), `fragments`.
  - `Fragment`: `id` (the task's id), `duration` ms, `cpu_count`, `cpu_usage` (MHz per core).
  - `Topology`: datacenter → clusters → hosts (CPU `coreCount`, `coreSpeed` in MHz; memory in bytes; CPU power model `asymptotic` or `mse` with `idlePower` / `maxPower`).
  - `dc.topology` carries a `TopologySnapshot` (`timestamp` + `topology`).
- **OpenDC runner:** `OpenDCRunner.run_simulation(tasks, topology, run_dir, run_number, simulated_time, timeout_seconds=120, scheduler=None, exports=("powerSource",), future=False)` returns `(success, path)`.
  - Host exports include `cpu_utilization`, `tasks_running` and `power_draw`.
  - With `future=True`, a second OpenDC run writes each task's real start and finish times to `output/future/task.parquet`.
  - The simulator service calls it with `exports=("powerSource", "host", "service")`.
- **Simulator topology behaviour:** it simulates **one** topology per window (`simulated_topology`). On the first `dc.topology` message it copies the real topology; afterwards it only changes when a message arrives on `sim.topology`. It does **not** follow later changes to the real topology on its own, so our actuator must publish the new topology on `sim.topology` too.
- **Calibration** is off by default (`calibration_enabled: false`). Leave it off.

### 5.2 FNS (the in-vitro system)

All paths below are relative to `application/image_batch/` in the Continuum repository, unless they start with `configuration/`.

- **Infrastructure:** course accounts on two physical hosts (~20 cores each). Continuum provisions **1 control plane, 6 workers and 1 endpoint VM** (`cloud_nodes = 7`, `cloud_cores = 5`, 8 GiB each; endpoint 2 vCPUs, outside Kubernetes). Follow `SETUP.md` (template `logs/student-demo/cluster.cfg`, then `python continuum.py logs/student-demo/cluster.cfg`).
- **Helper:** `bash application/image_batch/scripts/student_demo.sh {prepare|check|kubectl|url|capture|python}`. `prepare` builds images, installs metrics-server v0.7.2, enables a "packing" scheduler profile (Jobs fill workers before spreading) and starts the service. `check` requires 7 Ready nodes and a working observer. Continuum installs Prometheus.
- **FNS's own handoff notes** (`.development/OPENDT_HANDOFF.md`) say fresh provisioning and a complete teaching run were not yet tested end to end. Budget time for setup problems and report them to the supervisors early.
- **Capacity convention:** a worker with C cores offers **C − 1 one-CPU Job slots**, so **4 slots per worker and 24 with all six accepting**. Jobs request 1 CPU and 512 Mi (`job_submitter.py`). Each request is a batch of 4 images, processed as one Kubernetes Job of roughly 20–40 s. Container startup also occupies a slot.
- **Scaling actions** use Kubernetes **cordon** (worker stops accepting new Jobs; running Jobs finish) and **uncordon**. VMs stay powered on; Kubernetes cordon alone does not turn off a VM.
- **Observer** (`src/opendt_observer.py`, container `opendt-observer` in the adapter Pod) writes to `/var/lib/opendt/`:
  - `workload.jsonl`: OpenDT-compatible task records for completed Jobs.
  - `cluster-state.jsonl`: cluster snapshots (Jobs, Pods, nodes).
  - `resource-snapshots.jsonl`: Prometheus CPU samples (15 s rate window).
  - `observer-events.jsonl`: diagnostics.

  This storage is ephemeral: replacing the Pod discards it.
- **Workload generator** (`src/endpoint.py`): `--arrival-pattern constant|periodic` only. Periodic is a cosine-shaped rate between `--minimum-rate` and `--peak-rate`, in batches per second, with `--period-seconds` and `--arrival-cycles`. **There is no burst or step pattern** (see section 10, Scenario B).
- **Capture tool** (`demo capture`, `src/capture_run.py`): `--control-arm none|fixed|reactive|forecast` (default `none`). With `none`, FNS's own controller does not act. The capture sets the initial cordons from `--active-workers`, runs the endpoint, collects evidence into the output directory, then **restores the original cordons**. It fails if a node's *identity* changes, not its cordon state, so our actuator should be able to steer during a `none` capture. **Verify this in a short run first.** Each capture uses its own namespace (`--namespace`) and requires no other active Jobs in the cluster.
- **Teaching settings** from the FNS README: `--seed 42 --admission-mode fifo --period-seconds 600 --cycles 4 --warmup-cycles 2 --minimum-rate 0.02 --peak-rate 0.18 --minimum-workers 1 --maximum-workers 6`, with FNS's own arms using fixed = 5 workers, reactive = 4 and forecast = 4. `--preview` checks arguments without touching the cluster.
- **FNS's reference closed loop** (`closed_loop_*.py`, `opendc_*.py`) is a full implementation inside Continuum. The README says "Their implementation belongs in OpenDT": study it, but **do not import its controller**. If you adapt any of its logic, follow section 4.

## 6. Architecture (Design 1, approved)

Data flow:

1. FNS cluster → **Sampler** (observer files and the Kubernetes API).
2. Sampler → `dc.workload`, `dc.topology` → **Shadow twin** (the existing OpenDT simulator and Grafana, unchanged).
3. Sampler → `dc.state`, `dc.events` → **Decision loop**.
4. Decision loop ↔ **Workload estimator** + **What-if evaluator** (OpenDC), with the same snapshot and arrivals for every candidate.
5. Decision loop → `ctl.recommendation` → **Actuator** → cordon or uncordon one worker on the FNS cluster.
6. Actuator → `ctl.action`, plus the new topology on `dc.topology` and `sim.topology`.
7. **Recorder** ← all topics → `runs/<run-id>/` → analysis scripts.

New services live in `services/<name>/` with their own Dockerfile and `tests/`. Reusable logic lives in `libs/common/odt_common/`. Owners (one person each) are recorded in `docs/OWNERS.md`. Since 2026-12-04 there are six roles: **A** cluster lead, **B** actuator + cluster operations, **C** integration (fork, Docker/Kafka, sampler, recorder), **D** policy + simulation (decision loop, estimator, evaluator), **E** experiments + analysis, **F** report + coordination. Re-planning and its reasons: `docs/decisions/2026-12-04-replanning.md`.

### 6.1 Sampler (`services/sampler/`, replaces `dc-mock`)

- **Push-based:**
  - Job events are sent as they happen: `job_created` when a new Job appears in a cluster snapshot, `job_completed` with its task record when it appears in `workload.jsonl`.
  - Measurements are sent periodically: a `dc.state` snapshot every 5 s, and CPU/memory from `resource-snapshots.jsonl` or metrics-server.
- **Publishes:**
  - Completed tasks on `dc.workload`, in `dc-mock`'s exact format.
  - Heartbeats delayed by `heartbeat_lag_s` (default 120 s), because a task is only known once it finishes. Count tasks that arrive after their window closed and log that count as a metric.
  - The real topology on `dc.topology` whenever accepting workers change.
  - `dc.state` snapshots and `dc.events` Job events (section 7).
- **Modes:** `live` reads from the cluster, for example `kubectl exec -n <run-namespace> deployment/image-batch-adapter -c opendt-observer -- tail -n +1 -F /var/lib/opendt/workload.jsonl`. A capture runs in its own namespace, so check where the adapter Pod lives during a capture before relying on this command. `replay` reads a recorded run from disk at a chosen speed. Replay mode is what lets everyone else develop without the cluster.

### 6.2 Twin state

The decision service keeps the latest state in memory and updates it on every `dc.state` and event message. It does **not** re-run OpenDC on each update; simulations run only on the decision cadence.

### 6.3 Workload estimator (`libs/common/odt_common/whatif/estimator.py`)

The 2026-12-08 extension adds `forecast.method: periodic` with automatic FFT detection from past runtime arrivals, nonnegative harmonic fitting, NHPP thinning and rolling fallback. Rolling average remains the default. See [periodic forecasting](docs/PERIODIC_FORECASTING.md) for design, limits and matched experiment commands. No workload generator or Kafka contract changes.

- Arrival rate λ = Jobs created in the last `window_s` (default 300 s) ÷ `window_s`. Example: 54 Jobs in 300 s gives λ = 0.18 Jobs/s, so about 108 Jobs expected in the next 600 s.
- Generate Poisson arrivals at rate λ over `horizon_s` (default 600 s) with a **fixed seed per decision**. Use the **same sampled arrivals for every candidate**.
- **Job profile:** take duration and fragments from the median of recently completed Jobs. Before any Job has completed, use a profile recorded during setup and stored with the run's configuration.

### 6.4 What-if evaluator (`libs/common/odt_common/whatif/evaluator.py`)

- A pure function: `(snapshot, arrivals, candidate_worker_counts) -> predictions`. It must work offline on a recorded run.
- **OpenDC input:**
  - Hosts are the accepting workers, each with `coreCount = 4` (C − 1 rule) and `coreSpeed` equal to the Job profile's `cpu_capacity`, so task and host speeds match.
  - Queued Jobs are submitted at t = 0.
  - Running Jobs are submitted at t = 0 with their **remaining** duration (profile duration minus elapsed time, at least 1 s).
  - Then come the future arrivals.
  - Workers that are cordoned (draining) and their running Jobs are left out of every candidate. This is a deliberate simplification of FNS's "native cordon"; document it in the report.
- **Candidates:** keep, +1 and −1 workers, limited to `[min_workers, max_workers]` (default 1–6). All candidates use the **same snapshot and the same arrivals**. Run them in parallel.
- **Output per candidate:** a time series of predicted busy slots (sum of `tasks_running` over hosts), the p95 busy fraction over the horizon, and the predicted wait times from `future/task.parquet`.
- **Required test:** 5 one-core tasks on one 4-core host. The fifth must wait. This confirms OpenDC enforces the slot limit we assume.

### 6.5 Decision loop (`services/decision/`)

- **Cadence:** every `decision_period_s` (default 90 s) for the twin policy. The threshold policy checks every 10 s.
- **State check before each simulation:** read accepting workers, running Jobs and waiting Jobs fresh from the Kubernetes API (read-only) and compare them with the twin state.
  - If any count differs, or the twin state is older than `freshness_s` (default 120 s), **skip the decision** and log a `state_mismatch` record.
  - These comparisons are also the "state accuracy" metric.
- **Policies** (selected by config), all sending through the same actuator path so the comparison is fair:
  - `twin`: choose the fewest workers whose predicted p95 busy fraction is ≤ 0.80 (at least 20% of slots free). If no candidate qualifies, add one worker (if below `max_workers`).
  - `threshold` (cite `Autoscaling_approaches`): add a worker if more than 80% of slots have been busy for 60 s; remove one if fewer than 40% have been busy for 180 s; cooldown 180 s after any action; respect min/max workers.
  - `static`: never changes the starting number of workers (default 5, like FNS's fixed arm).
- **Output:** publish `ctl.recommendation` (section 7) with a one-sentence `reason`.

### 6.6 Actuator (`services/actuator/`)

- **Modes:** `manual` (prints the recommendation and waits for y/n on the command line; used in the demo) and `auto` (applies and logs; used in experiments).
- **Safety:**
  - Ignore recommendations older than `freshness_s` (120 s).
  - Only one change in flight at a time.
  - Re-check the cluster immediately before acting.
- **Scale out:** wait `boot_delay_s` (default 120 s, which imitates VM boot time), then uncordon a cordoned worker (lowest name first).
- **Scale in:** cordon the accepting worker with the fewest running Jobs (ties broken by name).
- **After acting:** confirm the change in the next `dc.state`, then publish `ctl.action`, plus the new topology on `dc.topology` and `sim.topology`.
- **Cluster access:** use the Kubernetes Python client with a kubeconfig mounted from a gitignored path. Decide in Phase 0 whether our stack runs on the first physical host (needs a route to the API server) or on the control-plane VM (only 5 vCPUs). Record the choice in `docs/HANDOFF.md`.

### 6.7 Recorder (`services/recorder/`)

Writes every message on our topics (and `dc.workload`) to `runs/<run-id>/*.jsonl`. It also writes `runs/<run-id>/metadata.json`: git commit, config, seed, policy, scenario, start and end times, and package versions. Large raw data stays out of git; record where it is stored.

## 7. Message formats (the contract between parts)

Define these as pydantic models in `libs/common/odt_common/models/control.py`. Add the topics to `TOPICS` in `config.py`. Put one example file per message in `libs/common/tests/fixtures/`. **Changing a format requires team agreement, an update here, and a line in `docs/DECISIONS.md`.**

`dc.state` (sampler → decision, actuator, recorder):
```json
{"schema": 1, "time": "2026-12-01T10:15:00Z",
 "workers": [{"name": "cloud1", "accepting": true, "slots": 4, "busy": 3, "cpu_util": 0.71}],
 "queued_jobs": [{"id": 912, "created": "2026-12-01T10:14:41Z"}],
 "running_jobs": [{"id": 881, "worker": "cloud1", "elapsed_s": 12.0}]}
```

Job events on `dc.events` (sampler → decision, recorder):
```json
{"schema": 1, "time": "2026-12-01T10:14:41Z", "event": "job_created", "job_id": 912}
```

`ctl.recommendation` (decision → actuator, recorder):
```json
{"schema": 1, "id": "rec-0042", "time": "2026-12-01T10:15:00Z",
 "state_time": "2026-12-01T10:14:58Z", "policy": "twin",
 "action": "scale_out", "from_workers": 4, "to_workers": 5,
 "predicted_p95_busy": {"keep": 0.94, "add": 0.75, "remove": 1.0},
 "state_checked": true,
 "reason": "Adding a worker (4 to 5): 94% of slots predicted busy with 4 workers, 75% with 5 (limit 80%)."}
```
`action` is one of `scale_out`, `scale_in` or `hold`. Publish `hold` too, so every decision is recorded. `state_time` is the time of the `dc.state` snapshot the decision used (not later than `time`); with `ctl.action.applied_at` it gives the decision latency (section 10.2). Optional `state_check` (team to confirm) records the state check of every cycle, skipped ones included, for the state accuracy metric:
```json
"state_check": {"age_s": 2.0, "twin": {"workers": 4, "running": 13, "queued": 2},
                "actual": {"workers": 4, "running": 13, "queued": 2}, "passed": true}
```
In `dc.state`, `busy` counts the slots *taken* on a worker: running Jobs plus Jobs whose container is starting there (the observer lists those as queued).

`ctl.action` (actuator → everyone):
```json
{"schema": 1, "recommendation_id": "rec-0042", "mode": "auto", "approved": true,
 "worker": "cloud5", "requested_at": "2026-12-01T10:15:02Z",
 "applied_at": "2026-12-01T10:17:02Z", "confirmed": true}
```

Existing topics (`dc.workload`, `dc.topology`, `sim.topology`) keep their current OpenDT formats exactly.

## 8. Parameters and defaults

Keep all of these in `config/closed-loop.yaml`, never hard-coded.

| Parameter | Default | Reason |
|---|---|---|
| Slots per worker | 4 | FNS C − 1 rule |
| SLO (steering) | p95 predicted busy fraction ≤ 0.80 | "keep 20% of slots free" |
| Deadline (measured only) | 120 s | FNS service target, used for "% of Jobs within deadline" |
| `decision_period_s` | 90 | FNS forecast arm cadence |
| `horizon_s` / `window_s` | 600 / 300 | |
| `warmup_s` | 600 | First cycle: policies observe only |
| `heartbeat_lag_s` | 120 | Jobs only known once finished |
| `freshness_s` | 120 | Freshness check |
| `boot_delay_s` | 120 | Imitates VM boot; makes predicting ahead matter |
| min / max workers | 1 / 6 | FNS teaching settings |
| Starting workers | twin 4, threshold 4, static 5 | Same as FNS arms |
| Threshold rule | up > 80% for 60 s; down < 40% for 180 s; cooldown 180 s | Lorido-Botran rule form |

## 9. Build plan

Work in this order. Each phase ends with its acceptance check passing.

| Phase | Work | Done when |
|---|---|---|
| 0. Environment | Fork OpenDT; `make setup`, `make up` with the default config. FNS cluster provisioned by the team (`SETUP.md`), `demo check` passes. Record one run with `demo capture --control-arm none` and save the observer files outside git. | Default OpenDT runs locally; one recorded FNS run is available to the team |
| 1. Contracts + skeleton | Models and fixtures (section 7). Walking skeleton: sampler in replay mode, decision loop always `hold`, actuator dry-run that only prints, recorder. Start everything with `make up-closed-loop` (new target; must **not** start `dc-mock` or the calibrator). | Messages flow end to end on the recording |
| 2. Components | Sampler live mode; estimator + evaluator offline on the recording (including the 5-tasks test); policies; actuator in manual mode on the cluster; recorder metadata | Each service's unit tests pass on its own |
| 3. Integration | On the cluster: shadow twin first, then the full loop in manual mode, then auto mode during a `--control-arm none` capture | One full closed-loop run recorded, all actions confirmed |
| 4. Experiments | Run the experiment matrix (section 10); analysis script and figures | Metrics table and figures generated from `runs/` |
| 5. Demo | `scripts/demo.sh` for a short manual-mode run; dry run by 3 December | Demo works start to finish |

## 10. Experiments and performance analysis

### 10.1 Matrix

- **Scenario A, cyclic:** FNS periodic pattern; period 600 s, 3 cycles, rates 0.02–0.18 batches/s. The first cycle is warm-up (policies only observe).
- **Scenario B, burst:** low rate (0.02) for 10 minutes, a sudden step to peak (0.18) for 10 minutes, then low again for 10 minutes. FNS's endpoint has no step pattern, so:
  - **Default:** add a small `step` arrival pattern to `endpoint.py` and pass its flags through `capture_run.py`, in our fork of Continuum. Follow that repository's `AGENTS.md` (Black and Pylint, line length 100) and list the change in `THIRD_PARTY.md` as a modification of MIT code. First check how the capture tool deploys endpoint code to the endpoint VM.
  - **Fallback:** a single long periodic cycle. Note that a cosine gives a ramp, not a burst, so say so in the report.
- **Policies:** twin, threshold, static.
- **Repetitions:** 3 per scenario and policy, with seed `42 + repetition` shared across policies so runs are matched.
- **Cluster time:** about 40 minutes per run (30 minutes of arrivals plus draining), so 18 runs ≈ 12 hours, unattended. If time runs short, use 2 repetitions and record that in `docs/DECISIONS.md`.

### 10.2 Metrics

These names must match the report's Performance analysis section. Report each metric as the mean and min–max range over repetitions.

| Category | Metric | Definition |
|---|---|---|
| Performance | Response time | Completion − creation, per Job; median and p95 |
| | Waiting time | Start − creation; median and p95 |
| | Throughput | Completed Jobs per minute |
| | Deadline satisfaction | % of Jobs with response time ≤ 120 s |
| Scalability | Twin decision time vs. Jobs in the snapshot | Offline on recordings; no cluster time needed |
| | Decision latency | Time from the sample a decision used to the applied action: `ctl.action.applied_at` − `ctl.recommendation.state_time`, split into deciding (`time` − `state_time`) and acting (includes `boot_delay_s` and, in manual mode, human approval); median and p95, scale actions only. "Decision time" in the design document's Table 1 |
| | *Optional:* strong/weak scaling | Fixed batch of 240 Jobs (strong) or 40 Jobs per worker (weak) on 2, 4 and 6 static workers; makespan and speedup. Only if cluster time allows |
| Elasticity | A_U, A_O, T_U, T_O | Demand d_t = running + waiting Jobs; supply s_t = slots on accepting workers. A_U = (1/N)·Σ max(d_t − s_t, 0); T_U = share of samples with d_t > s_t; A_O and T_O likewise with s_t − d_t |
| Efficiency | CPU utilization | Used CPU ÷ allocated CPU of accepting workers |
| | Average workers | Accepting plus draining workers over time |
| | Estimated energy | Topology power model (idle/max) applied to measured CPU utilization, integrated over time. There are no power meters; say so in the report |
| | Scaling actions | Number of actions (oscillation) |
| Twin accuracy | State accuracy | % of decision cycles where the twin state matched the fresh Kubernetes read, plus the mean absolute difference per field |
| | Prediction accuracy | MAPE of predicted vs. observed busy slots over the following horizon |
| | Late tasks | Tasks that reached the shadow twin after their window closed |

Figures: demand vs. supply over time for each policy; box plots of response times; a metrics table per scenario.

## 11. Testing and quality

- `pytest` for every new service and library module; add the folders to `make test`. Run `make lint` (Ruff) before committing.
- Unit tests use small hand-checkable numbers. Examples:
  - Estimator: 54 Jobs in 300 s gives λ = 0.18.
  - Elasticity: 4 Jobs short in 3 of 10 samples gives T_U = 0.3 and A_U = 1.2.
  - Threshold: the cooldown blocks a second action.
- Integration tests run on the recorded FNS run with the actuator in dry-run mode. **No test may touch the live cluster.**
- Experiment evidence: never edit raw run data; keep configs, seeds and git commits with every run.

## 12. Git workflow

- One branch per component (`feat/sampler`, `feat/evaluator`, …), with small pull requests into our fork's `main`.
- Commit messages: imperative and short, plus `Adapted-from:` lines (section 4) when external code is introduced.
- Do not reformat files you did not change. Do not overwrite a teammate's uncommitted work.

## 13. Documentation to maintain

- `docs/HANDOFF.md`: current state, what works, what is broken, next steps, where data lives. Update it at the end of every session; replace old status rather than appending a diary.
- `docs/DECISIONS.md`: dated decisions and their reasons (formats, parameters, scope).
- `docs/OWNERS.md`: who owns which component.
- `THIRD_PARTY.md`, `REFERENCES.md`, `LICENSES/`: section 4.

## 14. Supervisor feedback that affects implementation

The design was approved. These comments matter for the code and experiments:

- **Comment 5.2, actuator vs. physical orchestrator:** in OpenDT, the physical orchestrator is `dc-mock`. In our design, the **sampler + actuator replace it** and together form the new physical orchestrator. Name things consistently in code and docs.
- **Comment 5.4, non-observable telemetry:** in OpenDT these are metrics derived from simulation. For us, energy is non-observable, since the cluster has no power meters.
- **Comment 5.5, twinning log:** OpenDT's timestamped simulation results. Our recorder output plus the shadow twin's results play this role, and they feed the accuracy metrics.
- **Comment 4, twin vs. proactive:** a twin is a what-if tool. It becomes proactive because the estimator feeds it predicted arrivals. Keep these as separate modules.
- **Comment 7:** the workload is a service with a request rate that changes over time, which is exactly the FNS image-batch workload. The video game was only an analogy.
- **Architecture comments, and where we follow them:**
  - FNS → OpenDT communication is push-based: Job events as they occur, CPU and memory periodically → section 6.1.
  - Update the twin's state whenever telemetry arrives → section 6.2.
  - Before every OpenDC cycle, verify the twin's state against the real FNS state; discrepancies are a twin-accuracy metric → section 6.5 (state check), section 10.2 (state accuracy).
  - Use the same snapshot for all candidate simulations → sections 6.3 and 6.4.
- **Performance analysis in five categories,** each mapped in section 10.2:
  - Performance: response time, waiting time, throughput, % of Jobs within the deadline.
  - Scalability: strong and weak scaling speedup, if feasible, reusing the same workload and arrival schedule.
  - Elasticity: the under- and over-provisioning definitions of the design document.
  - Efficiency: CPU utilization, resource allocation, estimated energy.
  - Twin accuracy: state synchronization (twin vs. FNS) and prediction accuracy (MAPE).

## 15. Open questions (ask the supervisors; working assumption in brackets)

1. Does feeding OpenDT from the FNS observer count as integrating the FNS in-vivo version? (Yes.)
2. Is steering on free slots, while measuring response times, acceptable? (Yes.)
3. Is command-line approval plus an automatic mode for experiments acceptable as steering? (Yes.)
4. May our actuator change cordons during a `--control-arm none` capture? (Yes; verify in a short run.)
5. Is a modified FNS endpoint with a step pattern acceptable for the burst scenario? (Yes.)
