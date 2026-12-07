# A shifted FLOW window from 34 original VALU clocks

The native source implies a FLOW-capacity row using 34 VALU clock offsets and original mode choices. Let `D = max_i(x_i − u_i)` over the [34 archived clock indices and dates](flow-shifted-window-dates.json). Let C count the original positive FLOW choices for 30 binary constants and three ternary constant encodings. Let F count the 201 source select bits identified by the proof. Then throughout the original makespan domain,

```text
D − C + F ≥ −11
```

Whenever the 34 VALU clocks are no later than their archived dates, `D ≤ 0` and the row gives `C − F ≤ 11`. The stock native hint and the full 905-shift donor both replay at makespan 883 with D=1 and C−F=12, at equality.

## Source proof

The archive uses one tick before each selected VALU clock's issue date in the independently verified S905 donor. The checker fingerprints the exact source and donor bytes and confirms that each clock issues an active VALU in that donor. These dates define offsets on existing clock variables. The native row leaves those clocks and all modes free.

A multi-source shortest-path search traverses unconditional source precedence edges backward from the 34 VALU anchors. The graph includes the unconditional hulls of recognized choice-dependent source rows. It uses no absolute clock bounds or makespan cap as search seeds. Edge costs are nonnegative source-hint slack, which telescopes to recover a strongest lag between each reached FLOW clock and a selected anchor. The verifier follows each recovered path, checks every signed edge, and checks that the selected upper date less the path lag is at most 670.

The resulting 693 eligible FLOW clocks contain 459 compulsory starts, all 33 constant FLOW arms, and 201 FLOW arms present when their select bit is zero. Optional issue modes enter only in counting which certified intervals actually issue. The clock paths remain unconditional. At least `459 + C + (201 − F)` active jobs therefore start by tick `670 + D`. The original FLOW resource permits one issue per tick, every start is nonnegative, and the compulsory jobs make the window nonempty. Its `671 + D` capacity gives the row.

## Matched native root probe

The comparator and candidate both retain the entire original native scheduling model. Both define D with a single exact maximum auxiliary. The candidate adds the one linear capacity row on D and original source bits. For measurement only, both arms also define the same reporting variable `G = C − F`.

The shared feasibility query caps makespan at 882 and D at zero. Every original mode is free. The paired root probe reports the domains of makespan, D and G.

| Arm | Reported G domain | Status | Branches | Deterministic time |
| --- | --- | --- | ---: | ---: |
| Native comparator | [−201,33] | UNKNOWN | 0 | 0.191867 |
| Comparator plus shifted FLOW row | [−201,11] | UNKNOWN | 0 | 0.192512 |

Both probes reported D in [−126,0] and makespan in [880,882]. The measured change is the upper bound on the original FLOW-choice expression at the root. [Source and root replay receipt](flow-shifted-window-receipt.json)

## Replay

Run from the repository root in the project OR-Tools environment.

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who native-flow-shifted-window --minutes 5 \
  --purpose 'matched full FLOW shifted-window root probe' -- \
  python "$study/flow_shifted_window.py" "$study/native-control.pb.gz" \
  docs/research/native-middle-shifts/donor-905.json.gz --root-budget 2 > "$scratch/flow-root.json"
python "$study/flow_shifted_window.py" "$study/native-control.pb.gz" \
  docs/research/native-middle-shifts/donor-905.json.gz --check
```

The second command rebuilds and checks the source paths, both complete native donors and the matched root input digests without solving.
