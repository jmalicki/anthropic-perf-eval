# Choosing between two FLOW selects and one vector multiply-add

For Boolean vector lanes `h` and `l` and any 32-bit word `d`, the value `h*d+l` is also `select(h, select(l,d+1,d), l)`. The addition wraps independently in each lane. The 864- and 865-cycle reference programs use the select pair with weight two. In both physical tapes all six VALU slots are occupied over every local window in which the corresponding FMA could replace it. [Reference traces](../reference-anchor-readiness/README.md) The native compiler can now offer this identity in **either direction** using the normal whole-kernel `--cpsat-supplied-affine-select` pass. The pass reads SSA definitions and proven values. It requires a supplied consecutive value in the FMA-to-select direction. CP-SAT prices both FLOW issues, their dependence, and the live ranges of the selected operands. If another instruction still reads the inner select in the reverse direction, that instruction retains its input.

The R24 bit-vector proof covers all weights, including wraparound. Duplicated arithmetic facts require matching physical constant encodings. The only scalar-address vector equality accepted by the operand check compares the same scratch window at the reserved zero word with itself. Every lane compares equal regardless of the neighboring values. A new alternate may drop a value dependence only when it preserves required ordering relative to effects, including a division that can fault.

## Reduced native optimization

Each input loads an arbitrary vector weight and computes its successor once. The short input uses a Boolean digit at the end of a value chain. The second adds six independent two-operation vector chains and combines their outputs with the digit. Those chains compete with the FMA for arithmetic slots. All producers, loads, stores and scratch allocation are included. Compiling both source spellings under each pressure setting gives four native exports.

| Input | Source spelling | Source fixed | Alternate fixed | Open | Open choice |
| --- | --- | ---: | ---: | ---: | --- |
| Short | FMA | 15 | 16 | 15 | FMA |
| Short | Select pair | 16 | 15 | 15 | FMA |
| Arithmetic-heavy | FMA | 19 | 18 | 18 | Select pair |
| Arithmetic-heavy | Select pair | 18 | 19 | 18 | Select pair |

All 12 objectives equal their CP-SAT bounds. The deterministic cap was 3 per arm, with one worker and seed zero. Every assignment was allocated and lowered. Replay matched the complete original SSA memory image on both ABIs, including a lane with a weight of 0xffffffff.

## Full benchmark

The graded input exposes two live R1 select pairs. The second input stores one anchor per D5 record in a protected layout and computes its R7 digit with an FMA. This supplies 32 more choices. The inputs use the same graded plan, R3 address forms and native machine. Each set of three solves starts from one exported model. The original arm fixes every group to its inline implementation. The forced arm switches every group. On the protected input this switches the 32 R7 FMAs to select pairs and the two R1 select pairs to FMAs.

| Input | Groups | Original incumbent / bound | Forced incumbent / bound | Open incumbent / bound | Independent open lower bound |
| --- | ---: | --- | --- | --- | ---: |
| Graded | 2 | 883 / 878 | none / 878 | 883 / 878 | 882 |
| Protected D5 anchors | 34 | 888 / 879 | none / 879 | 888 / 879 | 883 |

The full runs had a cap of four deterministic units per arm. Both open searches retained the source implementations. Adding the independently proved makespan floor as a single constraint and repeating open search under the same cap raised the solver bounds to 882 and 883. It returned the same physical incumbents. The three startup subproblems used another 0.0822 and 0.0989 deterministic units in total, respectively. The forced runs reached the cap without an incumbent. The independent bounds cover **all** selections in their respective exports. The certificate combines guaranteed arithmetic lane work with a bound on work in the first and last three machine cycles. It excludes 860 for these two menus even if the scheduler could explore them exhaustively.

In a separate feasibility check, we opened issue slots around the source calendar for every replacement and asked CP-SAT to complete the pinned schedule. It found assignments for all two and all 34 replacements in 0.0131 and 0.00824 deterministic units, respectively. They physically replayed at **885** and **954** cycles on both ABIs and seeds 123 and 9241. These are upper bounds for the forced arms. Retiming and mixing the replacements remain possible.

For comparison, an earlier physical reallocation achieved 880 cycles with the protected frame intact. The 882 and 883 lower bounds above apply to the exported program choices and exclude that different instruction graph. [880-cycle physical record](../packed-pooled-880/README.md) · [Where the 861 reference saves work](../reference-stage-gap/README.md)

## Alternate-heavy warm start

The protected plan's ordinary greedy scheduler can build a 903-cycle donor by choosing the two-FLOW spelling for every R7 digit. The donor retains the source spelling at the two R1 sites. The study reconstructs the native export's choice ownership from guarded issue intervals and matches the donor and target through typed SSA definitions, memory provenance and lane roles. It pins dates for 12,335 of 12,341 active operations. The six ambiguous definitions are duplicate literals and remain free. All 786 vector-to-scalar shifts come from physical lane issues, including 329 same-tick shifts absent from the donor's spread-clock map.

We completed two schedules in the original native choice model with a cap of 903 cycles. The second lets CP-SAT choose which R7 groups to switch back to FMA, with between 26 and 31 FLOW pairs. Dates from the donor remain fixed for matching operations that stay active. Dates for newly selected FMAs are free. Both R1 site choices remain as in the donor during completion.

| Completion | R7 FLOW pairs | R7 FMAs | Deterministic time | Physical cycles |
| --- | ---: | ---: | ---: | ---: |
| Donor selection fixed | 32 | 0 | 0.03649 | 903 |
| Mixed selection | 27 | 5 | 0.03725 | 903 |

Both assignments pass native scratch allocation and lowered-to-SSA dataflow validation. Both replay all words outside Indices, with reference Values and preserved header and Tree, for seeds 123 and 9241 on both ABIs. The mixed witness meets the necessary choice-count condition at the 883 bound. Its witnessed schedule is 903 cycles. [Necessary choice counts at 883](https://github.com/jmalicki/anthropic-perf-eval/blob/fd38f2e20c438e29567e0bb4c3bec49e347957f4/docs/research/boolean-digit-choice/choice-service.md) · [Warm-start measurements](transport-receipt.json)

The matched search controls use one worker and seed zero. In the range-restricted model, only the 26–31 R7 FLOW-pair count is added. The open model keeps all 34 choices and every original constraint. Both arms optimize makespan without a new cycle cap.

| Model | Budget | Export hint incumbent / bound | Mixed hint incumbent / bound | First incumbent deterministic time, export / mixed |
| --- | ---: | ---: | ---: | ---: |
| R7 count 26–31 | 2 | none / 879 | 903 / 879 | none / 1.47136 |
| Open | 4 | 888 / 879 | 903 / 879 | 1.47128 / 1.47128 |

The mixed hint provides a feasible incumbent at the requested choice count. Open search retains the incumbent supplied by each hint. The 903 assignments exactly match the physically replayed mixed completion, and the 888 assignment exactly matches the original open-run replay.

A first-incumbent diagnostic with presolve disabled, a 903-cycle cap and the same R7 count admits the complete mixed hint before CP-SAT records any deterministic work or branches. The export hint finds no assignment within 0.25 deterministic units under those same settings. The returned mixed assignment is byte-for-byte the earlier replay.

## Reproduce

Use separate Python processes for the native extension and Python OR-Tools. Build the native extension with the `cpsat` feature and run from the checkout root with fresh output directories. Set `NATIVE` to the directory containing that extension.

```sh
./scripts/test.sh rust-shallow -- supplied_affine_select --include-ignored --nocapture
study=docs/research/boolean-digit-choice
PYTHONPATH="$NATIVE:." python "$study/native.py" export "$OUT/full"
PYTHONPATH="$NATIVE:." python "$study/native.py" export "$OUT/protected" --protected
PYTHONPATH=packages/cpsat_lab:. python "$study/compare.py" "$OUT/full"
PYTHONPATH=packages/cpsat_lab:. python "$study/compare.py" "$OUT/protected"
for kind in full protected; do
  PYTHONPATH=packages/cpsat_lab:. python "$study/compare.py" "$OUT/$kind" --with-floor "$kind"
  PYTHONPATH=packages/cpsat_lab:. python "$study/place.py" "$OUT/$kind"
done
for arm in original open open-floor placed; do
  PYTHONPATH="$NATIVE:." python "$study/native.py" replay "$OUT/full/$arm"
  PYTHONPATH="$NATIVE:." python "$study/native.py" replay "$OUT/protected/$arm" --protected
done
```

After the earlier replay commands generate the original and placed SSA schedules, compile the donor from the same ordinary plan and project its clocks into the protected export.

```sh
PYTHONPATH="$NATIVE:." python "$study/native.py" donor "$OUT/donor"
PYTHONPATH=packages/cpsat_lab:. python "$study/transport.py" \
  "$OUT/protected" "$OUT/donor/result.ssa.json" "$OUT/transport-fixed"
PYTHONPATH=packages/cpsat_lab:. python "$study/transport.py" \
  "$OUT/protected" "$OUT/donor/result.ssa.json" "$OUT/transport-mixed" --mix 26 31
for arm in transport-fixed transport-mixed; do
  PYTHONPATH="$NATIVE:." python "$study/native.py" replay "$OUT/$arm" --protected
done
PYTHONPATH=packages/cpsat_lab:. python "$study/transport_search.py" \
  "$OUT/protected/model.pb" "$OUT/transport-mixed" "$OUT/mixed-search" --count 26 31 --budget 2 --optimize
PYTHONPATH=packages/cpsat_lab:. python "$study/transport_search.py" \
  "$OUT/protected/model.pb" "$OUT/transport-mixed" "$OUT/open-search" --budget 4 --optimize
PYTHONPATH=packages/cpsat_lab:. python "$study/transport_search.py" \
  "$OUT/protected/model.pb" "$OUT/transport-mixed" "$OUT/no-presolve-first" \
  --count 26 31 --cap 903 --budget 0.25 --without-presolve
```

[Bounds by number of retained R7 multiply-adds](choice-service.md) · [Endpoint proof and reproduction](endpoint-floor.md) · [Full and reduced measurements](receipt.json) · [Earlier single-select matcher](../../studies/supplied-affine-select.md)
