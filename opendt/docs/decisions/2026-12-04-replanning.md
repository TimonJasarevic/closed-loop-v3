# Re-planning after the 3 December team meeting

Date: 2026-12-04. Author: written in a Claude Code session with Alfonso Gondra Ostos, from the team meeting of 2026-12-03 and the state of the repository. Short entries for each decision are in [`../DECISIONS.md`](../DECISIONS.md); this file holds the full reasoning.

**Status words used below**

- **Decided:** the team or the person responsible agreed.
- **Proposed:** recommended here; the team still has to confirm.
- **Open:** the team or the supervisors must answer.

---

## 1. Where the project stood on 2026-12-04

### 1.1 Deadlines (assignment, `Guidelines/Closed_Loop_Digital_Twin.pdf`, §2.2)

- **Demo to the supervisor with a 7-slide deck: "before December 4".** It decides who is picked for the **pitch session on 10 December**. Demo Day for the selected groups is 11 December.
  - *Open:* the outcome of the demo is not recorded here. Add it, with the supervisors' comments.
- **Final report: 22 December.** That leaves about 18 days.

### 1.2 What exists

All closed-loop components are **written and tested offline**:

| Part | Where | Tested how |
|---|---|---|
| Message formats (`dc.state`, `dc.events`, `ctl.recommendation`, `ctl.action`) | `libs/common/odt_common/models/control.py` | Unit tests and fixtures |
| Sampler (live, replay and stand-in sources) | `services/sampler/` | Unit tests; live mode never run |
| Estimator and what-if evaluator on OpenDC | `libs/common/odt_common/whatif/` | Unit tests, including the 5-tasks test through real OpenDC |
| Decision loop with state check; twin, threshold and static policies | `services/decision/` | Unit tests |
| Actuator (manual, auto and dry-run; boot delay; confirmation) | `services/actuator/`, `odt_common/fns.py` | Unit tests against the stand-in; never run against Kubernetes |
| Recorder | `services/recorder/` | Unit test |
| Offline harness, analysis, demo script | `scripts/` | 18 offline runs, metrics and figures in `runs/analysis/` |
| Scenario B step pattern | Continuum branch `feat/step-pattern` | Unit tests |

### 1.3 What has never run

- **The FNS cluster:** it is not provisioned, and there is no recording of it.
- **Docker, Kafka and the compose stack:** never run. The development laptop has no Docker.
- **GitHub:** there is no fork, and nothing is committed.

### 1.4 Requirement status

Every mandatory requirement is **built but not met**. Each one needs the real cluster:

- The closed loop with the in-vitro system.
- The integration with FNS.
- The experiments with two or more scenarios.
- The demo with all components linked.

No new component is missing. What remains is deployment, testing and running.

### 1.5 What the offline runs told us

The runs used a stand-in cluster, so these are not FNS results.

- **The twin reacts late to a rising load.** Its 300 s rate estimate looks backwards and a new worker takes 120 s to boot. In Scenario A it therefore under-provisions more than the threshold rule (A_U 1.02 vs 0.43) and takes more actions (7.3 vs 3).
- **Prediction error (MAPE) is 30–41%.**
- **State accuracy is 99.6–100%.**
- **The stand-in's load is light:** with 20–40 s Jobs, the peak needs only about 10 slots. Real Job durations must be measured on the cluster.

---

## 2. Decisions

### D1. Feature list of 3 December → mapped onto the existing components

**Status:** Decided by the team (the features); the mapping below is Proposed.

**Context.** The meeting listed four features:

1. A configurable policy that the orchestrator reads.
2. Simulation configurations, such as adding one or two nodes.
3. Analyzing the results, i.e. choosing the best option.
4. Steering the cluster.

The meeting assumed the steering part was "completely lacking".

**Finding.** All four already exist:

| Feature | Existing implementation | Extension needed |
|---|---|---|
| 1 Policy config | `closed_loop` section in `config/closed-loop.yaml`, read by the decision service (our "orchestrator"): policy, SLO (p95 busy ≤ 0.80), cadence, threshold rule, cooldown, min/max/starting workers | Make the candidates and the selection rule configurable too (D3) |
| 2 Simulation configs | `whatif/evaluator.py`: one OpenDC input per candidate, built from the same snapshot and the same arrivals, run in parallel | Configurable candidate set, optionally +2 (D3) |
| 3 Analysis | `decision/policies.py::twin_choice`: fewest workers with predicted p95 busy ≤ 0.80, otherwise add one | Optional energy-based selection rule (D3) |
| 4 Steering | `services/actuator/` + `odt_common/fns.py::KubeCluster`: cordon/uncordon via the Kubernetes API, manual/auto/dry-run, one action at a time, confirmed in the next snapshot | Run it on the real cluster (D6) |

**Why it matters.** Without this mapping, the team would rebuild working code. FNS has no steering API: its own controller also cordons and uncordons, which is what our actuator does.

### D2. Keep the approved design; do not switch to the "Implementation Plan" PDF

**Status:** Proposed. **The team must confirm this explicitly.**

**Context.** A document called *Closed-Loop Digital Twin Implementation Plan* (7 pages) was shared. It describes:

- An HTTP web app, with a configurable CPU-bound endpoint and k6/Locust load.
- A p95 response-time SLO.
- Lowest predicted energy as the objective.
- Candidate deltas −1/0/+1/+2, with at most 4 workers.
- Scale-in by draining nodes and shutting down VMs.
- Its own message formats (`ClusterSnapshot`, `PolicyConfig`, `SteeringDecision`) and folder layout (`contracts/`, `infra/`, `workload/`, …) for 5 developers.

**Options.**

- **(a)** Follow the PDF and rewrite.
- **(b)** Keep our design and take a few ideas from the PDF.

**Decision.** Option (b).

**Reasons.**

1. **The supervisors approved our design document,** and every change from it must be justified in the report (CLAUDE.md §3.1). The PDF is essentially "Experiment 2" of the design document, which we parked on 2026-11-27 for these reasons:
   - HPA scales Deployments, not Jobs.
   - Karpenter needs a cloud provider or Cluster API.
   - Response-time *prediction* is out of scope: OpenDC predicts CPU use and slots, not HTTP latency. The PDF itself needs a hand-calibrated bridge for this ("CPU% where p95 crosses 200 ms").
2. **The assignment asks to integrate with the FNS in-vivo version.** FNS's workload is the image-batch Job service, and the supervisors' comment 7 says this is exactly the intended workload. A new HTTP app would mean building and validating a second workload.
3. **Shutting down VMs** is out of scope (CLAUDE.md §3). FNS cordons workers, and Continuum provisioning is a rebuild operation.
4. **Time.** A rewrite would use the remaining ~18 days on work that already exists, and leave no time for the cluster, which is the actual blocker.

**Ideas taken from the PDF** (cheap, and compatible with our design):

- Configurable `candidate_deltas` and `selection_objective` (see D3).
- A "telemetry healthy" signal. Our state check and freshness rule already cover most of this; we could make it explicit.
- A flat per-run CSV for easy plotting. This would be derived from the recorder output, not replace it.
- Single-node calibration. For us, this means measuring real Job durations first (D6).

### D3. Extend the policy features through configuration

**Status:** Proposed. Implementation planned for today.

- **Candidates** become configurable (e.g. `candidate_deltas: [-1, 0, 1]`); the default stays keep/±1.
  - **+2 is optional and off by default.** Allowing it breaks rule P1 ("one worker more or fewer") and the contract validation (`scale_out` means `to = from + 1`).
  - If the team turns it on, that is a format change. It needs agreement, a CLAUDE.md §7 update and a line in DECISIONS.md.
- **Selection rule** becomes configurable:
  - `fewest_workers_within_slo` (the current rule, the default).
  - `min_energy_within_slo`: estimated energy from the power model (idle/max power), since there are no power meters.
- **Reason:** the team's features 1–3 ask for exactly this, and the core logic does not change.

### D4. Fix the twin's late reaction, and compare before and after

**Status:** Proposed.

**Problem.** The twin under-provisions on a rising load (see §1.5).

**Options.**

- **(a)** `min_workers: 2`, so the twin never shrinks to one worker in a trough.
- **(b)** Make the twin aware of the boot delay: judge each candidate on the part of the horizon after a new worker would be ready, or keep a margin.
- **(c)** Accept the lag and report it as a finding.

**Plan.** Implement (b), try (a), and rerun the offline matrix to compare both with the current version.

**How to choose.**

- Keep the change only if it lowers under-provisioning (A_U, T_U) without much more over-provisioning or more actions.
- In every case, report the original behaviour as a finding. A twin is only as good as its arrival estimate (supervisor comment 4: proactivity comes from the estimator).

### D5. Baselines

**Status:** Proposed. This answers the team's discussion of "how to set a baseline".

"Baseline" means two different things. Keep them apart.

**For decisions** (is the twin a better autoscaler?):

- **Static, 5 workers:** the same as FNS's fixed arm. Over-provisions on purpose.
- **Threshold:** the Lorido-Botran rule (`Autoscaling_approaches`). The classic reactive baseline.
- *Optional:* **FNS's own forecast arm.** It is already implemented in Continuum's capture tool (`--control-arm forecast`), so it is a published-style baseline that costs us no code. Add it only if cluster time allows.

**For twin accuracy** (are the predictions good?):

- **The OpenDT paper's target (NFR1,** `nicolae2026opendt`**):** error below 10% for at least 90% of the time. We apply it to busy-slot predictions instead of power.
  - We expect not to meet it at first: offline MAPE is 30–41%.
  - Reporting this honestly is still useful.
- **A naive "nothing changes" predictor:** the busy slots over the next horizon equal the busy slots now. If OpenDC cannot beat this, the twin adds no value. It is cheap to compute from the recorded messages.

**Not a baseline for us:** the paper's experiments E1 (power-draw replay of SURF, MAPE 5.13% vs FootPrinter's 7.86%) and E2 (self-calibration, 4.39%).

- They are easy to replicate, since our OpenDT copy ships `workload/SURF/consumption.parquet` and the calibrator.
- But they are open-loop, power-based, and use a trace instead of FNS.
- Replicating E1 is an optional sanity check of the OpenDT setup only.
- Useful for the report: the paper calls automated steering future work ("beyond the scope of this work"), and that is exactly our contribution.

### D6. Work on the cluster first; nothing real happens before it

**Status:** Decided (follows from §1.3).

**Order of steps** (details in CLAUDE.md §5.2 and the setup walkthrough):

1. **Course logins and the team's assigned values** (`base_path`, `prefixIP`, `middleIP`, `middleIP_base`). Course access is how we used to connect with MobaXterm; VS Code Remote-SSH or plain `ssh` work too.
2. **Provision the cluster:** `python continuum.py logs/student-demo/cluster.cfg` on the first physical host.
3. **Prepare and check:** `student_demo.sh prepare`, a manual batch, then `student_demo.sh check`.
4. **One `--control-arm none` capture:** share its observer files outside git, and **measure real Job durations** (they set `default_job_s`).
5. **Kubeconfig:** `student_demo.sh kubectl config view --raw > secrets/kubeconfig`. Never commit it.
6. **Where our stack runs:**
   - **Proposed:** the first physical host. It has 20 cores and Docker is already used there by FNS.
   - **Fallback:** the control-plane VM, which has only 5 vCPUs.
7. **Careful tests, in this order:**
   1. Sampler read-only.
   2. Decisions with the actuator in dry-run.
   3. One manual cordon.
   4. Steering during a capture (open question 4).

**Reason.** Every unmet requirement depends on these steps, and FNS's own notes say fresh provisioning was not tested end to end.

### D7. Six roles instead of five

**Status:** Decided (task split accepted on 2026-12-04). **Names are open.**

The team now has six members. The roles, and the order of work for each, are in [`../OWNERS.md`](../OWNERS.md). Role F (report, pitch and coordination) is new; the rest follows CLAUDE.md §6. Role A takes provisioning, and the Docker/Kafka integration (`make up-closed-loop`) gets its own role.

**Reason for this split.** Two people work on the cluster, because it is the bottleneck. The other four take work that needs no cluster, so nobody waits.

### D8. Demo strategy: plan B as the base, plan A only if the cluster works

**Status:** Decided for the 3–4 December demo. Kept here for Demo Day on 11 December.

- **Plan A:** live on the FNS cluster. Not possible while the cluster is not provisioned.
- **Plan B:** `scripts/demo.sh offline`.
  - It shows the real decision loop, real OpenDC, the recommendations and the actuator against the stand-in cluster.
  - It also shows OpenDT itself and the offline figures.
- **Rule from the assignment:** "any feature that you claim it has must be demonstrated". So with plan B we present FNS integration as built-but-untested, with a dated plan, and never as working.

### D9. Today's offline work, and its order

**Status:** Decided by Alfonso, 2026-12-04.

**Not done in this session:**

- **The Docker/Kafka stack:** it needs a machine with Docker. It stays with its role owner (role C in `OWNERS.md`) and should be done by them.
- **The email to the supervisors:** skipped by choice.

**The report** is written as a LaTeX file in this repository and uploaded to Overleaf by hand.

**Order, chosen by how much each item unblocks others:**

1. Commit (needs explicit approval).
2. A fake FNS recording from the stand-in, plus a replay-mode test. This lets the Docker owner and everyone else test without the cluster.
3. Policy features (D3), then the twin fix (D4) and offline reruns.
4. Accuracy baselines (D5).
5. Docs.
6. Cluster preparation files: a `cluster.cfg` template, a read-only smoke-test script and a setup checklist.
7. Report skeleton.
8. Experiment runner script (testable only on the cluster).

### D10. GitHub fork

**Status:** Open. Urgent.

- The assignment requires the code to be "engineered in a GitHub repository shared with the supervisor, forked from the OpenDT repository".
- Until the fork exists, teammates cannot use anything done on this laptop.
- **Owner:** role C (integration), or whoever has time first.
- Also ask the supervisors whether "a feature is implemented when a pull request is merged in the core OpenDT repository" applies to the mandatory part or only to the bonus features.

---

## 3. Open questions (who answers)

| # | Question | Who |
|---|---|---|
| 1 | Do we confirm D2 (keep the design, do not follow the Implementation Plan PDF)? | Team |
| 2 | Is the +2 candidate wanted (D3)? It is a format change. | Team |
| 3 | Names for roles A–F | Team |
| 4 | Who has the course logins and assigned values? | Team, otherwise ask Matthijs Jansen |
| 5 | What was the outcome of the demo, and what did the supervisors comment? | Team |
| 6 | CLAUDE.md §15, questions 1–5 (integration counts, slot SLO, CLI approval, cordons during a capture, step pattern) | Supervisors |
| 7 | Does the "merged PR" rule apply to the mandatory features? | Supervisors |
| 8 | May the fork be public (OpenDT has no license)? | Supervisors |
