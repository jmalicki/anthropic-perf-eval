# A two-FLOW-issue suffix raises the LOAD window bound

The [late-bit affine fixture](../late-bit-affine-join/README.md) requires
at least **123 cycles** in both the raw export and the open export with all
seven implementation choices available. The source-only checker recovers
this bound from eight pairs of mandatory FLOW issues and a single LOAD
capacity window. No search is needed for the proof.

Consider the first anchor, `c1228`. Its two compulsory FLOW descendants
`c1236` and `c1241` each issue at least one tick later and at least 11
ticks before makespan. FLOW capacity is one, so the later descendant must
issue at least two ticks after the anchor. Therefore makespan is at least
13 ticks after the anchor. The checker establishes the same constraint for
each of the eight anchors using unconditional source edges. Each anchor
comes at least ten ticks after two late LOADs. Their certified finishing
lag rises from 22 to 23 ticks.

The same cohort of 128 compulsory LOAD issues is released no earlier than
tick 37 and now has a finishing lag of at least 23. The open proof checks
both arms of each of the seven unconditional exactly-one rows independently
to verify those common endpoint facts. At makespan 122 the 128 issues would
have to fit in ticks 37–99, which have only 126 LOAD slots. The raw proof
uses the same FLOW pairs and needs no case splits. The [receipt](receipt.json)
identifies the source intervals, clocks, measured path lags and model hashes.

## Why LOAD precedence alone cannot supply the extra tick

The [122-cycle LOAD calendar](load-122.json) assigns all 175 compulsory LOAD
issues. Exactly two cohort issues occupy each tick from 37 to 100. The
remaining 47 issues fit in ticks 0–23. The checker verifies an extension of
these dates to every clock in the source difference relaxation for raw and
for the original implementation arm of open. That relaxation retains
domain hulls, unary and difference inequalities, and the inequalities from
maximum equalities, with the source LOAD capacity enforced for each model. It omits
other resource constraints and enforcement conditions unresolved by the
chosen arm. The LOAD calendar is a counterexample to proving 123 from
mandatory LOADs and their implied pairwise precedence lags alone. The witness
covers the projected scheduling constraints only.

## Optimizer comparison

The eight anchor rows can also be appended without restricting
implementations or issue clocks. In a matched three-deterministic-unit
comparison, OR-Tools 9.15.6755 used one worker, seed zero, and linearization
level two.

| Open optimizer input | Incumbent | Reported lower bound | Consumed deterministic units | Branches |
| --- | ---: | ---: | ---: | ---: |
| Archived source | 134 | 116 | 3.000626 | 7,484 |
| Eight proved FLOW lag rows | 134 | 116 | 3.000679 | 7,917 |

The row-only arm returned the same complete 3,552-value assignment as the
previously replayed open source. The standalone 123 proof uses the LOAD
window across all 128 jobs. The row-only solver did not rediscover that
aggregate bound in this budget.

## Reproduction

Run from the project root using the archived compressed protobufs and
OR-Tools 9.15.6755. Each checker prints a JSON receipt. Only the last command
uses a solver. Set `OUT` to an existing writable directory. Both
`open-anchors.pb` and `open-anchors-results` must be fresh paths.

```sh
study=docs/research/late-bit-load-precedence
source=docs/research/late-bit-affine-join
python "$study/check.py" raw
python "$study/check.py" open --export-anchors "$OUT/open-anchors.pb"
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who late-bit-flow-pairs --minutes 3 --purpose 'Matched open anchor rows' -- \
  python "$source/compare.py" "$OUT/open-anchors.pb" "$OUT/open-anchors-results" open
```
