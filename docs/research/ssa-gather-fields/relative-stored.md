# Choosing a digit representation before scheduling FLOW

The ordinary full compiler can use the R3 pointer as the addend of a signed R5 address, read a stored R7 anchor from that packet, and carry the resulting R7 pointer into R9. On a three-word R7 table this takes **887 cycles**. Giving the R7 table four words per row and preparing the complete R9 suffix for half of the groups takes **885 cycles**. Both tapes were lowered by the native compiler. The graded memory contract permits their Tree writes. The fastest overall verified tape remains on a different graph. [Normal Stage 1 provider](https://github.com/jmalicki/anthropic-perf-eval/pull/848) · [Original layout controls](native-anchor-supply.md) · [Results](relative-stored.json)

## Why placement and instruction selection interact

At R5, eight parent ordinals occupy each of five bands. The middle band holds the R3 records. The other four hold the R5 records. A selected signed step times the late digit moves the R3 pointer to the correct R5 band. This layout changes the order of the R5 addresses. The stored word names the successor independently of that order, so R7 can still reach its table and R9 can reuse the exact R7 address. The driver asks the ordinary relative-record placement routine for the bands and re-emits setup and all readers. The programs were checked against typed dataflow and graded reference Values. Their actual R5, R7 and R9 load addresses matched an independent traversal for every lane on four seeds under both ABIs. [Driver](relative_stored.py) · [Descending pitch control](https://github.com/jmalicki/anthropic-perf-eval/pull/846)

| D7 pitch and R9 full-bias groups | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| 3, none | 887 | 52,757 | 1,715 | 814 | 100 |
| 3, first half | 887 | 52,647 | 1,717 | 846 | 100 |
| 3, all | 888 | 52,511 | 1,716 | 878 | 100 |
| 4, none | 887 | 52,883 | 1,663 | 814 | 116 |
| 4, first half | **885** | 52,773 | 1,666 | 845 | 116 |
| 4, all | 887 | 52,637 | 1,665 | 877 | 116 |

The table uses one stored field and an FMA for the two-bit R7 digit. The pitch-three rows use Tree+119 and change 384 Tree words. The pitch-four rows use Tree+0 and change 511. The final setup store writes the original value back to Tree word 511, which is still available to the raw gather. Every row preserves the header. With a three-word pitch, two stored fields take 893 cycles, four take 905, and routing the single field through one memory bank takes 977. On this bank arm the independent trace additionally checks all 32 pointer-vector reloads against the Values header pointer. The lower arithmetic count of the bank arm comes with 256 extra STOREs and 36 extra LOADs relative to the 887-cycle one-field arm. These are separately compiled full graphs.

## An exact choice optimum at 887 cycles

The three-word, one-field source gives CP-SAT 32 groups that can compute a digit with one vector FMA or two FLOW selects. Two earlier groups have the reverse source spelling. We priced the 32 FMA replacements by maximizing how many fit under the source incumbent at 887. This retains every native constraint, both real select inputs, scratch allocation constraints, live ranges and engine capacities. It fixes clocks for incumbent issues outside the choice neighborhood and fixes their encoding decisions. The two earlier groups keep their original spelling. The count optimum concerns this restricted program and its retained calendar. [Model and search](digit_calendar.py)

| Mobility for existing FLOW issues | Search | Replacement count | Proved upper bound | Consumed deterministic units |
| --- | --- | ---: | ---: | ---: |
| Fixed | Automatic | 0 | 0 | 0.00324 |
| ±1 tick | Automatic | 0 | 0 | 0.00746 |
| Full | Automatic | 1 | 10 | 2.00028 |
| Full, starting from the one-choice assignment | Automatic | 2 | 10 | 8.00044 |
| Full | Implementation variables first | **10** | **10** | **0.26122** |

The final row adds a CP-SAT decision strategy on the implementation variables, trying the alternate spelling first, and sets fixed search. The one-worker comparisons starting from the original full assignment use a two-unit deterministic cap. The unrestricted FLOW window frees 812 existing FLOW clocks. All 814 existing FLOW issues execute in the optimal count witness, with 382 moving and 293 moving by more than one tick. The native tape has 20 new FLOW selects, 10 fewer VALU instructions, and the identical ALU, LOAD and STORE counts. It consumes **52,677 arithmetic lanes** and physically replays in 887 cycles. Its 73 initially unused FLOW ticks gave zero replacements while all old dates were fixed. Allowing resource work to move and exposing program choices early in search both mattered here.

## Unrestricted makespan and lower bounds

All three matched native solves used a two-unit deterministic cap, with one worker and seed zero. The original arm and open choice returned 887 cycles and bound 876. The forced arm reached its budget without a complete assignment. A separate restricted feasibility solve placed all 34 replacements and produced a 953-cycle tape that passed the same physical checks. This gives a feasible upper bound for the forced arm. The three-word open graph has a certified **879–887** interval. The four-word, half-bias graph has a certified **883–885** interval with its native timing and encoding choices free. The original native model reported a lower bound of 880 in 2.10512 deterministic units. Adding the endpoint constraint raised it to 883 in 2.10511, with the same 885-cycle incumbent.

The three-word graph requires 52,501 arithmetic lanes in its unconditional and balanced core. The source permits at most 80 of these issues in the first three ticks. Positive paths to mandatory stores allow at most 64 in the final three ticks for issues with an identified store owner. Ten interval alternatives had no proved store owner. Their combined worst case adds 16, counting complementary guards once. Together these give `60 × makespan ≥ 52,701`. The certificate uses the source domain's maximum horizon for its launch projection. We also proved that 322 additional optional arithmetic intervals, worth eight lanes apiece when selected, lie strictly inside the endpoint windows. Charging them with their actual activation literals preserves all schedules and yields the same open bound of 879 at this budget. Keeping all 32 original R7 digit FMAs alone adds 256 to the right side, implying at least 883 cycles for that smaller menu. [Service proof](digit_service.py)

Applying implementation-first search to the unrestricted makespan objective also returned 887 and bound 876 from the original hint. With the ten-choice hint, both automatic and implementation-first search retained the complete mixed assignment and reported the same unrestricted interval. The staged search changed which implementation we could demonstrate at 887. A makespan improvement from that choice still requires moving other engines or changing the program.

The follow-up splits on a shared R5 consumer and proves an unrestricted **884-cycle** floor for the pitch-four, half-bias export. It also traces the remaining address work on the 885-cycle tape. [Consumer split and instruction comparison](consumer-split.md)

## Reproduction

Build the native extension with CP-SAT from the #841 source. Use separate processes for native lowering and Python OR-Tools. Set `NATIVE` to the native extension directory and use fresh output directories. Run solver commands in the project's S slot, and native compilation or replay in an available build slot.

```sh
study=docs/research/ssa-gather-fields
digit=docs/research/boolean-digit-choice
PYTHONPATH="$NATIVE:." python "$study/relative_stored.py" single export "$OUT/choice" --digit-choice
PYTHONPATH=packages/cpsat_lab:. python "$digit/compare.py" "$OUT/choice" --budget 2
PYTHONPATH=packages/cpsat_lab:. python "$digit/place.py" "$OUT/choice"
for slack in 0 1 887; do
  PYTHONPATH=packages/cpsat_lab:. python "$study/digit_calendar.py" "$OUT/choice" --flow-slack "$slack"
done
PYTHONPATH=packages/cpsat_lab:. python "$study/digit_calendar.py" "$OUT/choice" --flow-slack 887 --warm --budget 8
PYTHONPATH=packages/cpsat_lab:. python "$study/digit_calendar.py" "$OUT/choice" --flow-slack 887 --mode-first
PYTHONPATH=packages/cpsat_lab:. python "$study/digit_service.py" "$OUT/choice"
for arm in original open placed calendar-flow-887-mode-first endpoint charged; do
  PYTHONPATH="$NATIVE:." python "$study/relative_stored.py" single replay "$OUT/choice/$arm" --digit-choice
done
PYTHONPATH="$NATIVE:." python "$study/relative_stored.py" pitch-four-half-bias export "$OUT/best"
PYTHONPATH=packages/cpsat_lab:. python "$study/digit_service.py" "$OUT/best" --baseline
PYTHONPATH="$NATIVE:." python "$study/relative_stored.py" pitch-four-half-bias replay "$OUT/best/charged"
```

The native driver's `greedy` subcommand emits every named standalone layout. The calendar driver's `--release-clocks` option restores unrestricted makespan search. Add `--mixed-hint` to supply the completed ten-choice schedule, or `--mode-first` to set the decision strategy. The tracked receipts include source and assignment digests, issue counts, decision counts, and the scope of physical address checks.
