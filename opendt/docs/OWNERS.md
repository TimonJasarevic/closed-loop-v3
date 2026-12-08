# Component owners

One person per role. Six roles, accepted on 2026-12-04; see [`decisions/2026-12-04-replanning.md`](decisions/2026-12-04-replanning.md) (D7) for the reasoning. **Names to be filled in by the team.** Record work done by someone other than the owner truthfully in the "Done by" notes.

| Role | Responsibility | Code and files | Owner |
|---|---|---|---|
| A | **Cluster lead:** provisioning (Continuum), `prepare`/`check`, kubeconfig, recordings, real Job durations | Continuum fork, `secrets/` (never committed), `recordings/` | TBD |
| B | **Actuator + cluster operations:** cluster reads, cordon/uncordon, manual mode, steering during a capture | `services/actuator/`, `libs/common/odt_common/fns.py` | TBD |
| C | **Integration:** GitHub fork, Docker/Kafka stack, sampler (live and replay), recorder, shadow twin | `services/sampler/`, `services/recorder/`, `docker-compose.closed-loop.yml`, `Makefile` | TBD |
| D | **Policy + simulation:** configurable policy, candidates, selection rule, twin tuning | `services/decision/`, `libs/common/odt_common/whatif/`, `config/closed-loop.yaml` | TBD |
| E | **Experiments + analysis:** baselines, experiment runner, metrics and figures | `scripts/`, `runs/` | TBD |
| F | **Report, pitch, coordination:** report, deck, docs, contact with the supervisors | `docs/`, report LaTeX | TBD |

**Shared:** the message contracts (`libs/common/odt_common/models/control.py`). Change them only with team agreement (CLAUDE.md section 7).

## Order of work per role

- **A:**
  1. Get the course logins and assigned values.
  2. Provision the cluster, run `prepare`, pass `check`.
  3. Record one `--control-arm none` capture and measure Job durations.
  4. Share the kubeconfig path and the recordings.
- **B:** after A, step 2:
  1. Read-only check: our counts match `kubectl`.
  2. One manual cordon/uncordon.
  3. A short steering test during a capture (open question 4).
- **C:**
  1. Create the fork and push.
  2. Get `make up-closed-loop` working on a Docker machine.
  3. Replay the fake recording, then the real one.
  4. Run the sampler live; run the shadow twin.
- **D:**
  1. Configurable candidates and selection rule.
  2. Twin tuning for the boot delay; offline reruns.
- **E:**
  1. Accuracy baselines (NFR1 target, naive predictor).
  2. Experiment runner script.
  3. The real matrix, then `make analyze`.
- **F:**
  1. Report skeleton.
  2. Pitch deck if selected (10 December).
  3. Keep `docs/` current; send the supervisor questions.

## History

| Date | Roles | Why |
|---|---|---|
| Design document (§5.1) | Four roles for three authors: A sampler, B what-if, C decision loop + actuator, D experiments | Original plan |
| 2026-11-27 | Five roles: A sampler + recorder, B estimator + evaluator, C decision loop + policies, D actuator + cluster operations, E experiments + analysis | Five team members (CLAUDE.md section 6) |
| 2026-12-04 | Six roles A–F as above. The letters changed meaning: the cluster is now split over A and B, integration is C, and report/coordination is new | Six team members; the cluster is the bottleneck, so two people work on it |

Team (CLAUDE.md lists five; add the sixth member): Max Wong, Swapnil Dalela, Alfonso Gondra Ostos, Wessel, Timon.
