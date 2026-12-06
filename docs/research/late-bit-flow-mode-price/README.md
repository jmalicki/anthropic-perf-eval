# FLOW capacity prices the seven late-bit implementation choices

For the [open late-bit model](../late-bit-affine-join/README.md), let `k` count
the selected affine alternatives and `M` be makespan. A checked FLOW window
gives **M ≥ 114 + 2k**. The [123-cycle bound](../late-bit-load-precedence/README.md)
still applies across all choices. Together they limit a 123-cycle solution
to four alternate sites and prove **128** for the all-alternate implementation.
The archived native calendars supply incumbents at 129 with the original
choices and 133 with all alternatives.

Between tick 13 and `M − 28`, the checker finds 67 compulsory FLOW issues
without assuming any alternative. For each of the seven sites, proving
both arms of its unconditional exactly-one row adds one common compulsory
issue to the window. The alternate arm also adds its two optional FLOW
issues. Their presence follows from the same alternate literal. The checker
verifies every interval, guard, release and tail through source constraints
and the eight proved FLOW suffix inequalities. All 88 charged intervals
and their clocks are distinct. With capacity one, `74 + 2k` issues need at
least that many ticks in an interval of length `M − 40`.

## Contracting the 123-cycle terminal window

At 123, the 128 late LOADs fill ticks 37–100. Only 16 LOADs can occupy the
last tick, two associated with each of the eight proved suffix anchors.
A last-tick LOAD makes its anchor issue at 110 and forces two compulsory
FLOW descendants into ticks 111 and 112. If the two final LOADs belonged
to different anchors, four distinct FLOW jobs would share those two slots.
They therefore belong to the same anchor. Choosing the anchor leaves two
possible orders of its FLOW pair.

An exact cutoff query retained the source LOAD and FLOW cumulatives, all
non-resource rows, the mode price, and the terminal disjunction. It dropped
the other four cumulatives and the redundant FLOW no-overlap row. It used the
complete 129-coordinate original hint and kept every mode free. With one
worker, seed zero, linearization level two, and 1.5 configured deterministic
units, OR-Tools 9.15.6755 reported **UNKNOWN** after 1.501532 units, 5,506
branches and 425 conflicts. The query yielded no stronger bound or new
assignment. The checked mode price remains valid separately.

## Reproduction

Run from the repository root. The checker verifies the mode price and
terminal contraction without using a solver. The optional exporter uses a
fresh output file and the hint archive from [revision `8a2e7f49`](https://github.com/jmalicki/anthropic-perf-eval/commit/8a2e7f49c5735106bbaf949d5627507c6416c9af).
The [receipt](receipt.json) records exact resource charges, terminal groups,
and the cutoff run. Set `OUT` to a fresh study output directory.

```sh
study=docs/research/late-bit-flow-mode-price
mkdir "$OUT"
python "$study/check.py"
git show 8a2e7f49c5735106bbaf949d5627507c6416c9af:docs/research/native-calendar-hints/assignments.json.gz \
  > "$OUT/hints.json.gz"
python "$study/check.py" --hint-archive "$OUT/hints.json.gz" \
  --export-terminal "$OUT/terminal.pb"
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who late-bit-terminal --minutes 3 --purpose 'Terminal LOAD and FLOW cutoff' -- \
  python "$study/solve.py" "$OUT/terminal.pb"
```
