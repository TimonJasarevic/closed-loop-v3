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

| FFT for real-valued arrival counts | `numpy_fft` ([NumPy rfft](https://numpy.org/doc/stable/reference/generated/numpy.fft.rfft.html)) | `whatif/periodic.py` |
| Harmonic least-squares rate fitting | `numpy_lstsq` ([NumPy lstsq](https://numpy.org/doc/stable/reference/generated/numpy.linalg.lstsq.html)) | `whatif/periodic.py` |
| NHPP sampling by thinning a dominating Poisson process | `lewis1979simulation`, Lewis and Shedler (1979), [Simulation of nonhomogeneous Poisson processes by thinning](https://doi.org/10.1002/nav.3800260304), Naval Research Logistics Quarterly 26(3), 403–413 | `PeriodicRate.sample` in `whatif/periodic.py`; original implementation, no copied code |
