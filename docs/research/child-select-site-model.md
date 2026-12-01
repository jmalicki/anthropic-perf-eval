# NW-A site choice as Stage 1 constraints

User ruling: options exist for ablation, and the choice belongs to CP-SAT. The NW-A site lists and the windowed chooser in [child-select-consumer.md](child-select-consumer.md) are therefore **ablation data and a hypothesis**. The deliverable is Stage 1 choosing, for each child-select site, among:
- `dual`: pack-XOR, today's form;
- `overlap`: demanded packet select;
- `route`: bit-addressed memory route.

[`scripts/research/child_select_site_model.py`](../../scripts/research/child_select_site_model.py) exports what the model needs from a control calendar and checks the constraints against the measured arms. W2 owns the Stage 1 integration.

## Alternatives and costs per site

| Form | Lanes | FLOW | LOAD | STORE | Latency after the hash | Eligible |
|---|---:|---:|---:|---:|---:|---|
| dual | 0 | 0 | 0 | 0 | 0 | every pack-XOR site |
| overlap | −8 | +1 | 0 | 0 | +1 op | two-level child-first packets (R4, R15 on the 895 plan); needs the plan-wide child-first literal (+1 cycle on its own at 16 rounds) |
| route | −8 | 0 | +1 | +16 | +1 to 2 ops | any pack-XOR site (R4, R6, R15) |

## Greedy-achievable estimate, not model rows

The coordinator's rule for Stage 1: the model may contain only exact calibrated costs and rows that are valid for every schedule of the chosen op graph. (W) and (S) below are measured on one control calendar. They predict what the greedy achieves, not what every schedule can do. So they do **not** belong in the model as constraints. Use them as a separate estimate that ranks or warns, and never excludes.

W2's Stage 1 model uses valid head/tail FLOW rows instead (`feat:overlap:<r>:<g>`, `feat:child_first`), and its own one-site probes for the deltas.

## Estimate rows, over the control calendar's bundles

- **(W) FLOW per window:** in every window of W = 32 bundles, the overlap sites whose child select issues in the window must not exceed the FLOW slots the control leaves idle there.
- **(S) STORE per window:** in every window of W bundles, 16 × route sites must not exceed the idle STORE slots there.
- **(B) Memory leases:** route sites use at most 4 (bank, sink) pairs. Each pair takes 16 words of the Indices + Values span and 16 scratch words for its address vectors while in use. The pairs belong in the span's lease model (#259).

## Calibration against the measured arms (16 rounds, 895 control)

| Arm | Measured min | Worst (W) overload at W = 32 | Admitted by (W) | Paid |
|---|---:|---:|---|---|
| least-contended-8 | 894 | −2 | yes | yes |
| least-contended-16 | 894 | +1 | **no** | **yes**: the one known miss |
| r4-8 | 895 | +1 | no | no |
| r4-16 | 895 | +5 | no | no |
| budget-34 | 903 | +5 | no | no |

A whole-kernel FLOW budget, the same rule with W = 895, admits every arm. That is exactly why budget-34 lost.

## Reference solve (not the choice)

`reference` maximises lanes saved under (W) and (S) with one CP-SAT worker:

- **Overlap only:** OPTIMAL, 16 sites, 128 lanes:
  - R4 groups 29, 30, 31;
  - R15 groups 7, 16, 17, 21, 22 and 24–31.
  It differs from the hand-run windowed chooser's 16 by R15 group 7 in place of R4 group 21. Neither has been built.
- **Overlap and route:** OPTIMAL, 29 sites, 232 lanes, 14 of them routed. This is not trustworthy yet:
  - the measured route arms lost (932/933/988), and the cause was bank serialisation;
  - (B) needs the rotation of #277, which is not measured;
  - the route's latency and scratch costs are not in this reference model.

The route alternative should stay off in Stage 1 until rotation is measured.
