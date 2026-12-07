# Native compact-child arithmetic service

The full open compact-child model has a verified 885-cycle incumbent and a certified lower bound of **883**. The native model keeps independent scalar lane clocks, 3,817 shift choices, 32 constant choices, 256 VSELECT/FMA choices, and the original scratch cumulative. The certificate keeps every encoding and clock assignment represented by the native source.

| Cutoff | Startup ticks and upper service | Terminal ticks and upper service | Total possible lane service | Required lanes |
|---|---|---|---:|---:|
| 882 | 0–1, 40 | 880–881, 16 | 52,736 | 52,737 |
| 883 | 0–2, 74 | 881–882, 16 | 52,770 | 52,737 |

The proof counts the source ALU issues as one lane each and VALU issues as eight. It charges unconditional intervals and balanced pairs. In a balanced pair, both polarities of one source Boolean have the same total demand, even when the encoded issues run at different clocks. Unbalanced optional work can only add to this compulsory demand. The two endpoint projections retain source difference rows under their original guards and the source Boolean encoding rows. Reversing time converts precedence deadlines to the same issue-window calculation at the terminal end. The middle receives all 60 arithmetic lane slots on every tick. Scratch capacity and other engine limits can only further restrict this projected result.

The H883 room of 33 lanes also gives an integer row at makespan at most 883. The sum of the 256 selected FMA flags and the 67 shared-subtraction flags is at most four. Each flag adds a distinct charged vector issue within the middle window. That row alone leaves H883 open.

The source export contains 71,129 variables and 345,234 constraints. The SHA-256 of its exact protobuf is `7d2f4c5744f1cd86799472967b648f412ed5504719a60c600ab6bbd123ad68ea`. The paid physical tape is `cb397d1f149313ec4d13ac9afc0515e680edbe91f8919c035963e5a8f04a56b9`. It passes the value and frame checks on frozen7 and local8.

## Reproduction

Use the compact direct-arm compiler from [#893](https://github.com/jmalicki/anthropic-perf-eval/pull/893), with the measured native module built from the compact validation tree at `52a8d5e0`. Run the exporter from the compact fixture's checkout. Give it the solver-study script's path and a fresh output directory. The exporter pins the tape, emitted SSA, and final native proto hashes.

```sh
PYTHONPATH=/path/to/native-module:. python \
  /path/to/service-study/docs/research/joint-packet-payload/export_compact_interval_study.py out
```

In the solver-study checkout, use the project Python OR-Tools environment in a separate process. Supply the native export's path.

```sh
PYTHONPATH=.:packages/cpsat_lab python docs/research/joint-packet-payload/native_interval_work.py \
  out/open.pb out/strong.pb
PYTHONPATH=.:packages/cpsat_lab python docs/research/joint-packet-payload/compare_native_interval_work.py \
  out/open.pb out/strong.pb out/comparison 883
```

The comparison uses one worker and two requested deterministic units in every arm. It independently validates the complete hint and every returned assignment against the original variable domains and all original constraints. All returned assignments matched the checked physical 885 witness coordinate for coordinate.

| Exact native model | Incumbent | Lower bound | Deterministic units consumed |
|---|---:|---:|---:|
| Source | 885 | 879 | 2.038596 |
| Certified scalar floor | 885 | 883 | 2.038538 |
| Certified floor and guarded work row | 885 | 883 | 2.023990 |

At the measured budget the additional row left the incumbent and bound unchanged. The two-cycle gap from the lower bound to the paid schedule remains open.

Two direct runs also added separate `makespan ≤ 883` and `makespan ≤ 884` constraints to the strengthened native model. Both returned UNKNOWN with no incumbent, after 2.023454 and 2.100759 deterministic units respectively.

## Wider forced FMA on main

At compiler commit `2d520c29` the same compact entry finds 70 parallel mux sites. Their FMA representation is already fixed when the scheduler receives the graph. Its native model now has 70,992 variables and 344,699 constraints. The scheduler retains 3,817 scalar/vector issue choices, 30 constant choices, 256 optional selects and scratch capacity.

The certificate independently excludes 890 cycles on this graph. The endpoint windows leave capacity for 53,190 lanes against 53,223 compulsory lanes. At 891, capacity rises to 53,250. Both source and strengthened solves retain the checked 894-cycle greedy assignment. The source returns a bound of 888 after 2.081053 deterministic units, the scalar floor returns 891 after 2.080992, and the floor plus conditional work row returns 891 after 2.008622. The request was two deterministic units in each case. Physical replay and the all-input induction pass on both headers. The original 885/883 result above concerns the separately hashed earlier model. [Integrated receipt](integrated-compact-interval.json)

The pre-#888 compiler at `849e104c0` emits the identical native model and physical tape. Its SSA JSON omits the later disabled packet-choice option from metadata. Use the integrated compiler checkout for the exporter, then the study checkout for the checker as above.

```sh
PYTHONPATH=/path/to/native-module:. python /path/to/study/export_compact_interval_study.py out --integrated
PYTHONPATH=.:packages/cpsat_lab python docs/research/joint-packet-payload/native_interval_work.py \
  out/open.pb out/strong.pb --window 890 3 2 --window 891 3 2
PYTHONPATH=.:packages/cpsat_lab python docs/research/joint-packet-payload/compare_native_interval_work.py \
  out/open.pb out/strong.pb out/comparison 891
```
