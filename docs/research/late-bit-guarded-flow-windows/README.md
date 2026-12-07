# Guarded FLOW windows on free LOAD calendars

This study extends the [iterative VALU separator](../late-bit-iterative-valu-windows/README.md)
at H123. Both arms keep all 128 late LOAD ranks free, with their checked
choice-cover lags, the previously learned VALU windows, and all seven source
mode choices. The source FLOW-price bound limits them to four alternates
at H123. Both use the order of the native-replayed 127-cycle donor as a
hint. One arm separates VALU windows and the other separates FLOW before
VALU. Both include conditional source clock-difference checks.

## Compulsory demand follows active paths in both directions

For proposed LOAD dates and choices, the separator traces source clock
inequalities forward to releases and backward to latest dates. An optional
interval contributes only when its presence guard holds. To charge one
issue to a window, the checker records the conjunction of the required
mode literals, LOAD lower thresholds and LOAD upper thresholds. The cut
counts distinct source intervals and applies to every order satisfying
those conditions.

For example, with `alt_0_1=true`, `c621≥44`, and `c1018≤68`, the source
places optional FLOW issue `c1412` in ticks 55–65 and requires the next
optional FLOW issue `c1413` at tick 66. The archived checker independently
verifies one of these bidirectional charges. The presence guard matters
because the corresponding source issue is optional.

## Matched experiment

Both arms use one worker, seed zero, linearization level two and an
aggregate budget of four deterministic units.

| Checked resource windows | Learned cuts | Final status | Consumed deterministic units |
| --- | --- | --- | ---: |
| Bidirectional VALU | Four | UNKNOWN | 4.001064 |
| Bidirectional FLOW and VALU | Four | UNKNOWN | 4.001089 |

The FLOW arm finds 36 compulsory issues for 35 slots in ticks 13–47, then
28 for 27 slots in ticks 13–39. It encounters each window twice on
different orders. Its first four proposed mode vectors use the original
choices. These particular FLOW conflicts use ordinary release dates and
LOAD upper thresholds. The VALU-only arm also learns charges with a mode
guard and both LOAD directions. Repeated windows show the scope of these
cuts: they count one proved conjunction per issue and can miss other
source paths that force the same window.

The runs establish valid conditional exclusions for the tested LOAD
orders. The open lower bound remains 123. The donor's physically replayed
127-cycle result supplies the incumbent. Neither arm produced a new
native assignment.

## Reproduction

Use OR-Tools 9.15.6755 from the repository root. The checker reads both the
[gzip receipt](receipt.json.gz) and freshly generated JSON. It replays all
source-path proofs and overloads without invoking the solver in verification
mode. Set `OUT` to a fresh output directory.

```sh
study=docs/research/late-bit-guarded-flow-windows
mkdir "$OUT"
git show 8a2e7f49c5735106bbaf949d5627507c6416c9af:docs/research/native-calendar-hints/assignments.json.gz \
  > "$OUT/hint129.json.gz"
git show 1e6040760b4beeb1dac179c43a6585ffe21d040f:docs/research/native-load-order-repair/assignments.json.gz \
  > "$OUT/hint127.json.gz"
PYTHONPATH=. python "$study/flow.py" docs/research "$OUT/hint129.json.gz" "$OUT/hint127.json.gz" \
  "$study/receipt.json.gz" --verify
PYTHONPATH=. python -m scripts.build_slot run --slot S --who late-bit-guarded-flow --minutes 6 \
  --purpose 'Matched guarded FLOW separation' -- \
  python "$study/flow.py" docs/research "$OUT/hint129.json.gz" "$OUT/hint127.json.gz" "$OUT/ablation.json"
```
