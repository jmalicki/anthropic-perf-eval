# Compare exports with different variable names

Use `compare_aligned_models` when two exports use different names for the same decisions.
Supply one map per export, with each semantic name as a key and the exact exported
variable name as its value. The maps must declare the same nonempty set of semantic
names. Establish the correspondence and common value scale from the model generators.

```python
from cpsat_lab.alignment import compare_aligned_models

result = compare_aligned_models(
    "baseline.pb",
    "candidate.pb",
    baseline_names={"served": "served_count_v1", "enabled": "selection_19"},
    candidate_names={"served": "served_total_v2", "enabled": "rule_active"},
    project="served",
    fix={"enabled": 1},
    deterministic_budget=2,
    retain_domains=True,
)
```

Like [`compare_models`](design.md), the adapter accepts live `CpModel` objects,
wire-format `CpModelProto` objects, binary bytes, and paths. Use semantic names
in full-match projection patterns, equality fixes, and inclusive upper bounds.
Include all projected and probed variables in both maps. Auxiliary names may
remain as exported if they fall outside the projection and semantic name set.

Each mapped export name must identify exactly one variable and be used at most
once per arm. Semantic names may reuse export names of mapped variables because
renames happen simultaneously. An unmapped variable with a semantic name or
matching a projection causes the adapter to reject the input.

The adapter changes only variable names on private copies and keeps every
variable at its original index. The usual [feasibility conversion and probe
settings](design.md#preparing-each-arm) then apply. Reports and retained domains
use semantic names. In the report, `alignment.baseline` and `alignment.candidate`
each record `names` and `source_sha256` for the input snapshot. The ordinary
`baseline.sha256` and `candidate.sha256` identify the aligned snapshots passed
to `compare_models`.
