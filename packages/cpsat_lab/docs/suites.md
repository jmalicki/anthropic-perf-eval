# Paired probe suites

A suite runs an ordered list of named probes against one baseline and one candidate. Use the same manifest to repeat a corpus of partial assignments, cutoffs, or stopping stages. Both arms of each probe receive the same conditions and deterministic budget. The runner snapshots each model once and preserves the original comparison report for every probe.

## Run the service-capacity suite

From the installed package's source directory, create a fresh `models` directory and run the checked-in manifest.

```sh
python examples/service_capacity.py --export models
python -m cpsat_lab.suite_cli models/baseline.pb models/candidate.pb \
  examples/service_capacity_suite.json --details suite.json.gz
```

On OR-Tools 9.15.6755, the candidate reports tighter `served` domains on `unrestricted` and `job-zero-accepted`. For `require-three-jobs`, the candidate proves infeasibility and the baseline reports `UNKNOWN`. The summary counts two observations of tighter candidate domains. Its overall domain conclusion is `inconclusive` because one probe lacks a paired domain observation. [Example manifest](../examples/service_capacity_suite.json)

## Supply probes

A manifest requires a suite `name` and a `probes` array. Set `deterministic_budget` to specify the default per arm. It defaults to 8 deterministic time units. Each probe requires a distinct `name` and a `project` full-match regular expression or array of patterns. Optional `fix` and `upper` objects specify shared equalities and inclusive upper bounds. The shared `stage` defaults to `presolve` and also accepts `root`. A probe may override `deterministic_budget` for both arms.

```python
from cpsat_lab.suites import Probe, run_suite

result = run_suite(
    "models/baseline.pb",
    "models/candidate.pb",
    name="capacity-under-assignment",
    probes=[
        Probe("unrestricted", "served"),
        Probe("job-zero-accepted", "served", fix={"accepted_0": 1}, stage="root"),
    ],
    deterministic_budget=1,
    retain_domains=True,
)

print(result.report["summary"])
result.write_details("capacity-details.json.gz")
```

The Python API accepts the same model sources as `compare_models`. Use `retain_domains=True` or the CLI's `--details` option to save every input and reported interval by probe name. The writer requires a fresh output path.

## Interpret the report

Each entry in `probes` preserves the underlying report, including each arm's status, input digest, solver version, parameters and consumed deterministic time. The suite assigns one of these outcomes.

| Outcome | Meaning |
| --- | --- |
| `comparable` | Both arms returned aligned domains and neither arm explicitly reached its deterministic budget. An intentional early stop can report `UNKNOWN` with usable domains. |
| `both_infeasible` | Both arms proved the probe infeasible. |
| `feasibility_disagreement` | One arm proved infeasibility and the other found a feasible assignment. |
| `inconclusive` | One arm proved infeasibility without a feasible witness from the other, an arm reached its deterministic budget, or paired reported domains are missing. The `reason` field identifies the applicable condition. |

The suite counts equal, tighter, wider and mixed reported domains across comparable probes. `projections_by_stage` groups comparable-probe counts, per-variable relation counts and marginal values removed or added by stage and projection pattern. A variable can appear under multiple patterns, and repeated probes contribute repeated observations.

`domain_conclusion` describes the reported domains across the chosen probes when every probe is comparable. `candidate_tighter` means at least one domain strictly shrank and none widened. `candidate_wider` means at least one grew and none shrank. `mixed` means some marginal values were removed and others were added, possibly in the same variable. `equal` means all reported domains matched. Any probe without a comparable domain observation leaves the overall domain conclusion `inconclusive`. Use the raw reports for proof outcomes and budget-limited observations.

The conclusions apply to the observed domains in these models, probes, solver settings and budgets. Budget consumption below the cap can coexist with an early-stop `UNKNOWN` status. Establish equivalence and measure optimization or proof speed under a separate matched experiment. [Comparison contract](design.md)
