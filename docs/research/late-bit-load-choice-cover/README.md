# LOAD lags implied by either implementation arm

The [free LOAD-order projection](../late-bit-free-load-order/README.md)
enforces the exact 128-issue LOAD calendar at H123 and counts the distinct
VALU jobs it forces into ticks 3–43. Its first 246-charge order violated a
source LOAD-to-LOAD dependency because that dependency used guarded edges.
This study adds lags that hold across each implementation choice.

For each exactly-one group, the checker closes the ordinary difference
graph with the active source edges of each arm in turn. Suppose the same
pair of clocks has implied lower lags `a` and `b`. Since one arm must hold,
the clock difference is at least `min(a,b)` under the H123 cap. The
projection keeps the strongest such lower bound over groups and ordinary
paths. Other implementation groups and CSE guards stay open. This works
on any pair of selected clocks and never uses dates from the hint to derive
a lag. A reverse-path incremental closure reuses the ordinary graph for
both arms. The receipt records 448 improved pairs, including
`c1020−c623 ≥ 23` from the original lag 23 and alternate lag 24.
The optional one-tick arm surplus is recorded without being imposed in the
projection.

## Matched prefix ablation

The two models have the same choice-cover lags and archived 129-cycle hint.
Only the row limiting distinct VALU prefix charges to 246 differs. Both use
one worker, seed zero, linearization level two and 1.5 configured
deterministic units.

| H123 projection | Forced VALU charges | LOAD dates changed | Consumed deterministic units |
| --- | ---: | ---: | ---: |
| Choice-cover lags, prefix capacity omitted | 247 | 0 | 0.373138 |
| Choice-cover lags with the prefix capacity row | 246 | 4 | 0.609661 |

The second order swaps `c702/c704` from tick 64 to 63 and `c711/c713` from
tick 63 to 64. Every LOAD slot in ticks 37–100 remains full. For both orders,
the checker finds complete H123 assignments in the source difference system
under each of the 128 implementation vectors. This completion retains
difference inequalities and resolved guarded rows, while leaving unresolved
CSE conditions and the other resource constraints out of the check.
The four-date repair passes the first VALU window. Eight deadlines in
that order still force 271 compulsory VALU issues into ticks 3–47, which
have 270 slots. That second overload follows from ordinary source paths
under the H123 cap with all choices open. The
[receipt](receipt.json.gz) records both orders and the later window proof.

## Reproduction

Use OR-Tools 9.15.6755 and the
[archived native hint at revision 8a2e7f49](https://github.com/jmalicki/anthropic-perf-eval/commit/8a2e7f49c5735106bbaf949d5627507c6416c9af).
The first Python command verifies the recorded calendars without a solver.

```sh
study=docs/research/late-bit-load-choice-cover
mkdir "$OUT"
git show 8a2e7f49c5735106bbaf949d5627507c6416c9af:docs/research/native-calendar-hints/assignments.json.gz \
  > "$OUT/hints.json.gz"
python "$study/run.py" docs/research "$OUT/hints.json.gz" "$study/receipt.json.gz" --verify
python -m scripts.build_slot run --slot S --who late-bit-cover-ranks --minutes 5 \
  --purpose 'Matched LOAD choice-cover VALU ablation' -- \
  python "$study/run.py" docs/research "$OUT/hints.json.gz" "$OUT/ablation.json"
```
