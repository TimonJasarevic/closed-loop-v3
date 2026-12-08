# References

Methods implemented in code, with the BibTeX key used in the report (CLAUDE.md section 4.5).

| Method | Cite as | Where in code |
|---|---|---|
| Threshold autoscaling rule (thresholds, durations, cooldown, min/max) | `Autoscaling_approaches` (Lorido-Botran et al. 2014) | `ThresholdRule` in `services/decision/decision/policies.py`; `ThresholdRuleConfig` in `config.py` |
| Elasticity metrics (A_U, A_O, T_U, T_O) | `versluis2018trace`, `ilyushkin2018autoscalers` | `scripts/analyze_runs.py`; `ClusterState.slots()` / `demand()` |
| Prediction error as MAPE | `nicolae2026opendt` | `scripts/analyze_runs.py` |
| OpenDT architecture and services | `OpenDT`, `OpenDT_architecture` | design docs |
| FNS environment, observer, C−1 slot convention, admission-delay idea | `FNS` | `odt_common/fns.py`, `fns_sim.py`, sampler, evaluator (`slots_per_worker`), actuator (`boot_delay_s`) |
| OpenDC simulator | `OpenDC` | `odt_common/whatif/evaluator.py` |
