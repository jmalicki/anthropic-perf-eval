# Sparse LOAD and FLOW covers on the native 883 model

Two implied capacity rows left the reported root domains unchanged at a makespan cutoff of 882. Both arms reported `makespan ∈ [880, 882]` and equal domains for all 147 selected issue clocks. An equal-budget proof comparison also left 882 unresolved. [Measured receipt](receipt.json)

A restricted startup repair identified the event subsets below. In that repair, incumbent encodings were fixed and issue clocks were constrained near a proposed one-cycle contraction. A schedule for the full model can escape an overload by moving an event outside the window or selecting another encoding.

| Original cumulative row | Window | Selected intervals | Guarded intervals | Available slots |
| --- | --- | ---: | ---: | ---: |
| `cumul_load` at 253724 | `[0, 45)` | 92 | 21 | 90 |
| `cumul_flow` at 255102 | `[1, 55)` | 55 | 38 | 54 |

The replay checks the digest of the [archived native export](../native-proof-strength/native-control.pb.gz) and uses the original interval indices listed in the [experiment](experiment.py). It adds two rows to the original model through CP-SAT Lab. Each term counts a present interval only if its issue clock is inside the window. A full-model assignment must leave at least two LOAD events and one FLOW event absent or outside their respective windows. The original cumulative rows, clocks, encodings, and objective are preserved. [Unit-window construction](../../../packages/cpsat_lab/docs/window-cover.md)

At a budget of one deterministic unit per arm, the root probe consumed 0.195496874 units for the baseline and 0.195752006 for the two-cut candidate. The proof comparison kept the makespan objective and cleared hints in both arms. It returned `UNKNOWN` without a feasible incumbent or bound after 1.018501571 units for the baseline and 1.001683090 for the candidate. These measurements leave the effect on proof effort unresolved. [Measured receipt](receipt.json)

Run from the repository root with a fresh report path.

```sh
uv run --no-project --with-editable ./packages/cpsat_lab --with 'ortools==9.15.6755' \
  python docs/research/cpsat-lab-window-cover/experiment.py --report /tmp/cpsat-window-cover.json
```
