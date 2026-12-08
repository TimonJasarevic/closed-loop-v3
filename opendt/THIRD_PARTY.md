# Third-party code

Every reuse of external code (CLAUDE.md section 4). One row per reuse; link to a specific commit.

## Code reuse

| Our file | Source (URL at commit) | License | Type (copied / adapted / ported / pattern) | What changed |
|---|---|---|---|---|
| `LICENSES/continuum-MIT.txt` | https://github.com/atlarge-research/continuum/blob/0a72e11/LICENSE | MIT, © 2022 @Large Research | copied | None (license text) |
| `LICENSES/opendc-MIT.txt` | `opendc/bin/OpenDCExperimentRunner/LICENSE-OpenDC.txt` in OpenDT at 21da08c | MIT, © 2017 AtLarge Research | copied | None (license text) |
| `libs/common/odt_common/fns_sim.py` (`thinned_arrivals`, `periodic_rate`) | https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/endpoint.py#L139-L189 | MIT, © 2022 @Large Research | pattern | Same thinning method and cosine rate, rewritten as a rate function plus one sampler; adds the step pattern |
| `libs/common/odt_common/fns_sim.py` (`cluster_state_record`, `_workload_record`), `services/sampler/sampler/core.py` (record parsing) | https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/opendt_observer.py#L222-L425 and #L527-L628 | MIT, © 2022 @Large Research | pattern (data format) | Reads and imitates the observer's record format (field names); no code copied |
| `libs/common/odt_common/fns.py` (Job classification, label selector) | https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/opendt_observer.py#L253-L350 and `job_submitter.py#L15-L16` | MIT, © 2022 @Large Research | pattern | Running = Pod running, queued otherwise, as the observer classifies; selector `continuum.atlarge.nl/workload=image-batch` |
| `libs/common/odt_common/odc_runner/runner.py` (Windows launch) | OpenDC launcher script `opendc/bin/OpenDCExperimentRunner/bin/OpenDCExperimentRunner` (main class name) | MIT, © 2017 AtLarge Research | pattern | Calls `java -cp lib/* org.opendc.experiments.base.runner.ExperimentCli` on Windows, as the `.bat` overflows the command line |
| `deploy/local/fns-scheduler.yaml` | https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/manifests/scheduler-packing.yaml | MIT, © 2022 @Large Research | copied | Comment header only; passed to kind's kube-scheduler at cluster creation |
| `deploy/local/load.sh` (endpoint command) | https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/capture_run.py#L370-L406 | MIT, © 2022 @Large Research | adapted | Same endpoint flags (batch size 4, max concurrency 16); runs on kind's Docker network instead of the endpoint VM |
| `deploy/local/up.sh` (metrics-server step) | https://github.com/atlarge-research/continuum/blob/0a72e11/application/image_batch/src/student_demo.py#L22-L24 and #L307-L340 | MIT, © 2022 @Large Research | adapted | Same metrics-server v0.7.2 manifest and `--kubelet-insecure-tls` patch, in Bash. FNS's adapter manifest and Dockerfiles are used from our Continuum checkout, not copied |

Written from scratch, recorded for traceability: `models/control.py` (its job-id design follows how the FNS observer numbers tasks, opendt_observer.py#L1053-L1139), `whatif/`, `service.py`, and the decision, actuator and recorder services. None copies FNS's closed-loop controller (`closed_loop_*.py`, `opendc_*.py`), which we did not read for this code.

### Modifications of Continuum (MIT), branch `feat/step-pattern` of our Continuum copy

| File | Base | Change |
|---|---|---|
| `application/image_batch/src/endpoint.py` | 0a72e11 | Adds `build_step_schedule` and `--arrival-pattern step` (low, peak, low thirds of each cycle; Scenario B). The periodic schedule is unchanged. |
| `application/image_batch/src/capture_run.py` | 0a72e11 | Adds `--arrival-pattern periodic\|step` (default periodic), passed to the endpoint. |
| `application/image_batch/tests/test_step_schedule.py` | new | Tests the step schedule. |

## Dependencies added

| Package | Version | License | Where |
|---|---|---|---|
| kubernetes (Python client) | >=29 (FNS pins 35.0.0) | Apache-2.0 | sampler, decision, actuator Dockerfiles (`odt_common.fns.KubeCluster`, `sampler.sources.LiveSource`) |
| kubectl | v1.30.4 | Apache-2.0 | sampler Dockerfile (follows the observer's files) |
| openjdk-21-jre-headless | Debian package | GPL-2.0 with Classpath Exception | decision Dockerfile (runs OpenDC; used as a program, not linked or copied) |
| matplotlib | as in OpenDT's root `pyproject.toml` | Matplotlib (PSF-based) | `scripts/analyze_runs.py` |
| kind | v0.33.0 | Apache-2.0 | Local development cluster (`deploy/local/`), a tool on the developer's machine, not a code dependency |
| metrics-server | v0.7.2 | Apache-2.0 | Installed on the local cluster by `deploy/local/up.sh`, as FNS's prepare does |

| NumPy | >=1.24, pinned by `constraints.txt` | [BSD-3-Clause](https://numpy.org/doc/stable/license.html) | Direct dependency of odt-common for FFT and least-squares arrival fitting; already an indirect root dependency |
