# Owner-free arithmetic availability counts at 882

The [32-event Hall obstruction](central-windows.md) excludes one set of
observed startup circumstances. This follow-up tests a broader launch
class and generates resource cuts that apply with all original dates and
instruction choices free.

## Occupancy alone

The first-eight-tick source projection requires all LOAD and FLOW slots
on ticks 0–5 to be occupied, two shared subtracts to issue at tick 5
and all ALU slots on tick 6 to be occupied. No operation identity is
specified. The two subtracts imply at least four optional vector issues.
The certified source budget allows at most five.

At equal four-unit deterministic budgets, both values of the optional
count remain UNKNOWN. The matched guided comparison adds exact producer
counts, the proved optional release dates and the vector-vacancy allowance
to the candidate. The same W7 soft hint is available in both arms. All
four queries remain UNKNOWN. Thus the broader occupancy class remains
open. [Matched projection receipt](aggregate-startup-count-receipt.jsonl)

The source release audit identifies three potential early subtract
producers. The earliest FMA release is tick 14. In any window ending
before that release, the optional portion of actual arithmetic service
is exactly eight lanes per subtract that issues in the window.

## Count rows for an arbitrary schedule

For a half-open interval inside the middle band, count each ALU or VALU
issue as available when it satisfies the following necessary conditions.

- Its original presence literal is true, if it has one.
- It has not already issued before the interval.
- Each retained original predecessor clock is at or before the last date
  that can permit the issue to fit in the interval.

A possibly available issue may still miss the interval. Counting it
loosens the upper bound. Fixed source release and deadline bounds omit
issues that have no date in the interval at horizon 882. The checker
builds exact Boolean channels for the tests used, so every original
assignment has one extension to those new coordinates.

Let `A` count the eligible ALU issues, `V` the eligible VALU issues,
`w` the interval width and `K` the original count of optional
arithmetic vector issues. At horizon 882 the [source work ledger](../native-proof-strength/middle-vacancies.md)
allows at most `43 - 8*K` counted vacancies across the entire middle
band. Thus a necessary condition for each chosen interval is

```text
min(A, 12*w) + 8*min(V, 6*w) >= 60*w - 43 + 8*K
```

Taking the minimum in each engine separately yields four linear lower
bounds. The capacity-only bound follows from the existing K limit.
The exporter writes the other three for [7,8), [7,9) and [7,10).
They use original optional counts and source deadline predicates in
place of a conjunction pinned to one archived calendar. The nine rows
are guarded by an exact horizon indicator. A complete original
883-cycle assignment extends to and replays against the new model.

A separate full-model query retains the 32 observed events and their
19 required mode values. Both arms define the same availability flags.
The baseline returned UNKNOWN at 2.055927 deterministic units and
8,256 branches. With the nine new rows, the candidate returned UNKNOWN
at 2.003151 units and zero branches. There is no demonstrated search
improvement from these rows at that budget. The positive 883 hint
replayed on the full availability model. [Full-model receipt](window-availability-receipt.jsonl)

A smaller matched probe uses only the [7,8) availability count and gives
both arms exact per-tick LOAD/FLOW rows for ticks 0–5 and an exact ALU
slot row for tick 6. Both arms still return UNKNOWN at the requested one
deterministic unit, consuming 1.001441 and 1.001418 units respectively.
Both stop before branching. The explicit slot rows do not recover the
original Hall exclusion at that budget. [One-window and slot receipt](window-availability-slots-receipt.jsonl)

The exporter retains the original objective and every original model
row, variable domain and mode choice. The three-window model adds 8,623
auxiliary coordinates and 32,109 rows, including the nine service rows.
The serialized [export digest](window-availability-export.jsonl) was
checked against the unchanged source columns and rows. Exporting the model leaves the
unrestricted certified interval at **882–883 cycles**.

## Reproduction

```sh
study=docs/research/native-suffix-projection
export PYTHONPATH=packages/cpsat_lab:.
python "$study/window_service_counts.py" --check
scratch=$(mktemp -d)
python "$study/window_service_counts.py" --write-model "$scratch/availability.pb"
python -m scripts.build_slot run --slot S --who aggregate-startup-counts --minutes 10 \
  --purpose 'Match the two owner-free startup projections' -- \
  python "$study/aggregate_launch.py" --hint --budget 4 --output "$scratch/control"
python -m scripts.build_slot run --slot S --who aggregate-startup-counts --minutes 10 \
  --purpose 'Add source producer and vacancy counts' -- \
  python "$study/aggregate_launch.py" --hint --strengthen --budget 4 --output "$scratch/counts"
python -m scripts.build_slot run --slot S --who availability-counts --minutes 10 \
  --purpose 'Compare source availability rows on the native branch' -- \
  python "$study/window_service_counts.py" --budget 2
python -m scripts.build_slot run --slot S --who availability-slot-counts --minutes 6 \
  --purpose 'Compare one window with explicit early slots' -- \
  python "$study/window_service_counts.py" --budget 1 --first-window-only --explicit-slots
```
