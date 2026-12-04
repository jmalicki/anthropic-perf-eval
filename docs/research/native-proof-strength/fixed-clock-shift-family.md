# Fixed-clock native donors with 904–912 shifts

The full native 883-cycle schedule admits **8,064 distinct fixed-clock assignments**, including **180 with 912 scalar shifts**. Each assignment changes only selected `shift_*` values from zero to one and the exact `total_shifted_ops` count. All original issue clocks, including the inactive representations, and all scratch, completion, and other auxiliary coordinates stay at the incumbent values.

The [native compiler export](native-control.pb.gz) comes from the [shallow address study](../factored-shallow-addresses.md). The checker validates its uncompressed SHA-256, `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`, and replays the complete 883-cycle, 904-shift hint against every original row.

## Source issue opportunities

The checker reads the actual unit engine intervals and their original signed guards. For each of the 2,912 initially unselected `shift_*` bits, it finds one VALU interval under the negative literal and eight ALU intervals under the positive literal. The interval clocks match the operation's original vector clock and its eight original lane clocks. The eight dormant lane dates already equal the vector date in every unselected mode, and 2,892 such flips require more ALU slots than are free at that date.

| Tick | Original ALU issues | Eligible operations |
| ---: | ---: | --- |
| 0 | 0 | 10 |
| 1 | 0 | 11 |
| 2 | 0 | 12 |
| 3 | 0 | 13, 14, 876 |
| 4 | 4 | 15 |
| 8 | 1 | 878, 879, 943, 944, 1038 |
| 880 | 0 | 11929, 11930, 11988, 11990, 11991, 11993 |
| 881 | 0 | 11992, 11994 |

Each flip adds eight slots of ALU demand at its date. The ALU capacity is 12, so a date can accept one of its eligible flips or none. The product of the eight group sizes including the no-flip choices is `2 × 2 × 2 × 4 × 2 × 6 × 7 × 3 = 8064`. The product with every group selected is `1 × 1 × 1 × 3 × 1 × 5 × 6 × 2 = 180`. For this family, a generating factor `1 + n·x` for each date with `n` choices gives the counts by number of additional shifts.

| Total shifts | 904 | 905 | 906 | 907 | 908 | 909 | 910 | 911 | 912 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Source-valid assignments | 1 | 20 | 161 | 680 | 1,655 | 2,396 | 2,035 | 936 | 180 |

## Full-source certification

For each affected linear row, the checker intersects the permissible choices at each date with every enforcement literal. It substitutes `904 + sum(selected shifts)` into the row and computes its exact reachable linear values by adding the possible increments across dates. Each value must belong to the original row's integer domain. The checker also handles source assumptions, Boolean rows and interval identities. It checks that maximum expressions and the objective are independent of the changed coordinates. It examines 24,042 affected linear rows and 180 affected interval identities.

For each cumulative or disjunction, the checker sweeps the invariant start and end dates. Each affected interval's original presence depends on one date group. At every tick it adds the fixed occupancy and the largest occupancy contribution allowed by each independent group. This proves the exact per-tick maximum over the family. The VALU and ALU peaks are six and twelve. LOAD, STORE, FLOW and scratch have identical occupancy in every member. Scratch holds its original peak of 1,469 of 1,535 words. The [receipt](fixed-clock-shift-family.json) includes the source interval coordinates, counts and resource envelopes.

Selecting only operation 878 exactly reproduces the [S905 donor](../native-middle-shifts/donor-905.json.gz) used for the full native warm-start control in [the matched partial-hint experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/603). Selecting the first operation in each group yields the [S912 donor](fixed-clock-donor-912.json.gz), with uncompressed SHA-256 `aad33c6efd935bc14e7e72ee84939117555c974f828b9c3792690ab0befa1679`. Both specific assignments pass full-source replay. All 8,064 members have makespan 883. The separate 882-cycle neighborhood certificate identifies a seven-issues-for-six-slots VALU obstruction even with all twenty of these shifts free, under its other mode and date assumptions. Thus donor shift count alone does not resolve that neighborhood. [882 neighborhood certificate](https://github.com/jmalicki/anthropic-perf-eval/blob/ae718157/docs/research/native-proof-strength/one-tick-retiming.md)

## Reproduce

Run from the repository root. The checker uses the original model and archived witness without invoking a solver.

```sh
PYTHONPATH=.:packages/cpsat_lab python docs/research/native-proof-strength/fixed_clock_shift_family.py
PYTHONPATH=.:packages/cpsat_lab python docs/research/native-proof-strength/fixed_clock_shift_family.py \
  --export-s912 /tmp/native-fixed-clock-s912.json
```
