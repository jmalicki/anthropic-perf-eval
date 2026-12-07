# Free LOAD order with a mandatory VALU prefix

At H123, the certified 128 LOADs fill ticks 37–100 with exactly two issues
per tick. The projection uses a Boolean for each in-domain `LOAD ≤ t`.
Monotonicity gives a single issue date. At each of the 63 interior cutoffs,
the number of true literals equals twice the number of elapsed LOAD ticks.
This leaves the order free. The clock domains incorporate weaker-arm
bounds for the seven choices, and the rank model retains the strongest
ordinary LOAD-to-LOAD path distances after removing transitive rows.

For each compulsory VALU issue released at or after tick 3, a LOAD
threshold can imply that it must finish by tick 43. A path of length
`d` from its VALU clock to a LOAD gives this implication when the LOAD
issues by `43 + d`. The checker counts each forced VALU issue once,
regardless of how many paths require it. The treatment adds a single
capacity row limiting these charges to 246.

| H123 projection | Forced VALU issues | LOAD dates changed from compact 129 | Deterministic units |
| --- | ---: | ---: | ---: |
| Exact LOAD ranks and ancestry, without prefix capacity | 247 | 0 | 0.280077 |
| Same projection with the 246-slot VALU prefix limit | 246 | 128 | 0.543036 |

Both arms found a feasible projected order. They used the same compacted
129-cycle hint, one worker, seed zero, linearization level two, and 1.5
configured deterministic units. An initial integer-rank encoding spent
both matched budgets in presolve and returned UNKNOWN. The Boolean runs
and both checked orders are in the [receipt](receipt.json.gz).

## Source guard paths still constrain this order

The prefix-feasible order has `c623 = 57` and `c1020 = 63`. On the source
model, both arms of the first exactly-one row entail a much longer path.
The original arm gives lag 23. The alternate arm gives lag 24. Their
shared unconditional consequence is

```text
c1020 − c623 ≥ 23 + alt_0_1
```

The receipt stores one verified source path per arm. It shows why the
candidate cannot be completed in the native model even though its LOAD
counts and VALU prefix demand pass. The experiment maintains the 123-cycle
lower bound. A native witness needs guard-dependent path constraints and
the full scheduling resources.

## Reproduction

Use OR-Tools 9.15.6755 from the repository root, a fresh output directory,
and the [archived native hint at revision 8a2e7f49](https://github.com/jmalicki/anthropic-perf-eval/commit/8a2e7f49c5735106bbaf949d5627507c6416c9af).
The verification command checks source paths and calendars without solving.

```sh
study=docs/research/late-bit-free-load-order
mkdir "$OUT"
git show 8a2e7f49c5735106bbaf949d5627507c6416c9af:docs/research/native-calendar-hints/assignments.json.gz \
  > "$OUT/hints.json.gz"
python "$study/rank.py" docs/research "$OUT/hints.json.gz" \
  --verify-receipt "$study/receipt.json.gz"
python -m scripts.build_slot run --slot S --who late-bit-prefix-load-order --minutes 4 \
  --purpose 'Matched LOAD threshold and VALU capacity ablation' -- \
  python "$study/rank.py" docs/research "$OUT/hints.json.gz" "$OUT/ablation.json"
```
