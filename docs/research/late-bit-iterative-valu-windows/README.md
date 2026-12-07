# Iterative VALU window separation for free LOAD orders

The [choice-cover rank model](../late-bit-load-choice-cover/README.md) keeps
the 128 mandatory LOADs free in their exact two-slot calendar at H123. Both
arms here start with that model and the static VALU capacity row for ticks
3–43. Each gets up to three deterministic units, one worker, seed zero,
and linearization level two.

For a proposed LOAD calendar, the separator takes each compulsory VALU
issue's unconditional source release and tightens its latest tick through
all ordinary paths to the selected LOADs. Earliest-deadline scheduling
either fits those unit jobs into their resulting windows or returns a
capacity witness. The iterative arm lifts that window to a valid row for
all LOAD orders. Each VALU contributes at most once, triggered by its
source deadline or any of the LOAD thresholds that imply it. The
separator derives each new window from the candidate and stops at the
first candidate with no violated window or at the aggregate budget.

| Arm | New windows learned | Last projected order | Deterministic units |
| --- | --- | --- | ---: |
| Static VALU row | — | 271 issues in ticks 3–47, 270 slots | 0.609661 |
| Iterative separation | 3–47, 3–50, 3–52 | Passes the compulsory VALU window checks | 2.738051 |

The three learned windows reject their proposed orders by one slot each.
The last iterative order changes 18 LOAD dates relative to the static arm.
It extends through the source clock-difference system at H123 for 64 of
the 128 implementation vectors. These checks leave full scheduling
feasibility open. The exact LOAD order, compared with those mode-by-mode
difference constraints, is a potential scheduling seed.

A separate two-sided check shows why exact completion still fails. When
the LOAD dates of that final order are fixed, ordinary source paths confine
36 compulsory FLOW issues to ticks 13–46. Only 34 FLOW slots are available.
The same conflict holds with makespan caps of 123, 124, and 125. Using the
order as a scheduling preference keeps clocks adjustable. The experiment
supplies no new native incumbent or stronger global bound.

## Reproduction

Use OR-Tools 9.15.6755 and the
[archived native hint at revision 8a2e7f49](https://github.com/jmalicki/anthropic-perf-eval/commit/8a2e7f49c5735106bbaf949d5627507c6416c9af).
Run from the repository root with a fresh output directory `OUT`. The
[receipt](receipt.json.gz) records the two final orders, learned windows,
source difference mode coverage, and fixed-order FLOW certificates. The
first Python command rechecks the receipt without invoking CP-SAT.

```sh
study=docs/research/late-bit-iterative-valu-windows
mkdir "$OUT"
git show 8a2e7f49c5735106bbaf949d5627507c6416c9af:docs/research/native-calendar-hints/assignments.json.gz \
  > "$OUT/hints.json.gz"
PYTHONPATH=. python "$study/separate.py" docs/research "$OUT/hints.json.gz" "$study/receipt.json.gz" --verify
PYTHONPATH=. python -m scripts.build_slot run --slot S --who late-bit-window-separation --minutes 5 \
  --purpose 'Matched static versus iterative VALU windows' -- \
  python "$study/separate.py" docs/research "$OUT/hints.json.gz" "$OUT/ablation.json"
```
