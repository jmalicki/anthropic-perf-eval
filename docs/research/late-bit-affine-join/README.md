# Late-bit affine join on a compiler-generated program

The stock graded plan supplies the affine palette. The reduced input uses height 7, batch 64 and seven rounds, keeps group 0 and groups 8–14, and enables value leasing for the depth-five packet table. The checked-in options record the exact input. The matcher first ran on production commit `21b6fde2`; the CLI test at `d2ae1d5f` used the same production source. See the [matcher contract](../affine-bit-join-861.md).

No-shift compilation admitted seven implementation choices. With shifting enabled, an admission-only control also found seven choices. All four measured optimizer arms disabled shifting, fixed constant and select lowering to LOAD and VSELECT, retained the original makespan objective, and allowed every issue date to vary. CP-SAT used one worker, seed zero, linearization level two and a three-unit deterministic budget per arm.

| Arm | Selected alternates | Solver status | Objective | Lower bound | Deterministic units | Branches |
|---|---:|---|---:|---:|---:|---:|
| Raw compiler with offer disabled | — | FEASIBLE | 134 | 117 | 3.000489 | 12,723 |
| Offered model, all original | 0 | FEASIBLE | 134 | 116 | 3.000691 | 8,095 |
| Offered model, all alternate | — | UNKNOWN | — | 116 | 3.008810 | 7,244 |
| Offered model, all open | 0 | FEASIBLE | 134 | 116 | 3.000626 | 7,484 |

The two forced arms each appended seven literal equalities to the same offered bytes used for open search. Raw and offered are separate compiler exports. Raw has 3,347 variables and 12,753 rows. Offered has 3,552 variables and 13,238 rows. It adds seven exactly-one rows and increases the counts of linear, interval and lin-max rows by 392, 42 and 44 respectively. Both have six cumulatives and one no-overlap row. The initial makespan domains are [117, 1412] and [116, 1433]. All 1,412 original SSA issue names survive, and each has a wider domain in the offered export.

Both 134-cycle calendars transferred across models. Fixing all 1,412 original issue times from raw into offered with the seven original choices gave a complete native-model assignment at cap 134, zero branches and 0.00000630 deterministic units. The reverse test also completed at 134, zero branches and 0.00000336 units. These are two witnessed calendar transfers. Equivalence for every possible original calendar remains unproved. Each of the three matched incumbents lowered to 134 physical cycles. The open search supplied no lower cycle count.

A separate feasibility test forced all seven rewrites. Keeping the 1,398 compulsory engine issue times at their forced-original dates was infeasible at cap 135. Doubling just those dates admitted a complete assignment at makespan coordinate 267. Native lowering produced a 149-cycle physical tape. Feasibility here concerns this separate completion query. The original matched all-alternate arm exhausted its budget without an incumbent. Each of the four physically replayed tapes passed symbolic stored-value verification for zero initial indices on both supported header layouts and four sampled whole-machine runs (two layouts, seeds 123 and 9241).

## Reproduce

Use the ordinary native extension built with CP-SAT enabled and the project's Python environment. Run these commands from the repository root with a fresh output directory `$out`. Set `nativepath` to the directory containing the tested extension. Run optimizer commands under the scheduling machine's solver lease. Each Python invocation loads only the native or the Python OR-Tools runtime.

```sh
study=docs/research/late-bit-affine-join
PYTHONPATH="$nativepath:." python "$study/native.py" export "$out/raw"
PYTHONPATH="$nativepath:." python "$study/native.py" export "$out/open" --offer
for arm in source original forced open; do
  model="$out/open/model.pb"
  if test "$arm" = source; then model="$out/raw/model.pb"; fi
  PYTHONPATH=packages/cpsat_lab:. python "$study/compare.py" "$model" "$out/result-$arm" "$arm"
done
PYTHONPATH=packages/cpsat_lab:. python "$study/project.py" "$out"
PYTHONPATH="$nativepath:." python "$study/native.py" lower "$out/result-source"
for arm in result-original result-open forced-scale-2; do
  PYTHONPATH="$nativepath:." python "$study/native.py" lower "$out/$arm" --offer
done
```

The compressed raw/open protocol buffers preserve the measured exports. The compressed assignment dictionary uses output directory names as keys. Each value is the complete native variable array accepted as `solution.json` alongside the matching decompressed `model.pb` for physical replay. `receipt.json` records source model digests, row types, per-arm optimizer statistics, completion results and physical replay results.
