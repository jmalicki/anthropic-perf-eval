# Time-indexed pinned native calendar

The archived seven-group `open.pb.gz` is the ordinary compiler model from
[late-bit affine join](../late-bit-affine-join/README.md), SHA-256
`1aa1e9182d565dd1fcab712c06bdfb73f177169c1d4c13b29c92fd68923f315c`
after decompression. This experiment pins all seven implementation choices to
original and asks whether its makespan can be at most 123. It retains the
source-derived unary, signed-difference and applicable lin-max lower bounds,
including latent clocks, and every active unit issue in the five source engine
cumulatives. It drops scratch capacity, all other source constraint types and
rows guarded by unpinned literals. Thus every source assignment in this mode
maps into either model, but a solution of either model need not extend to the
original. The horizon is a decision cap, not an asserted lower bound.

Both encodings use the same 18,018 difference, domain and fixed-mode edges and
1,412 active clocks: 700 VALU, 422 ALU, 175 LOAD, 23 STORE and 92 FLOW.
The control keeps interval cumulatives. The time-indexed model gives each
in-window clock exactly one tick Boolean and enforces engine capacity per tick.
It has 60,351 issue Booleans; both formulations derive windows from source
closure under the mode and horizon. Source constraints involving other guarded
CSE choices remain omitted rather than accidentally pinning them.

| H123, one worker, seed 0 | Budget | Status | Consumed deterministic units | Branches | Conflicts |
| --- | ---: | --- | ---: | ---: | ---: |
| Interval | 4 | UNKNOWN | 4.000014 | 72,460 | 16,762 |
| Time indexed | 4 | UNKNOWN | 4.037809 | 0 | 0 |
| Interval | 16 | UNKNOWN | 16.000180 | 280,262 | 141,085 |
| Time indexed | 16 | UNKNOWN | 16.001836 | 10,618 | 21 |

No run proved infeasibility or found a projected feasible point, so none
improves the 123 global bound or settles H123 even for this mode. The indexed
model spent the four-unit budget before branching, then reached search in the
longer run. A solver infeasibility here would still need an independently
checkable certificate for a proof claim; this experiment produces none.
The paired runs used OR-Tools 9.15.6755. The receipt transcribes the solver
stdout returned by the leased process; no separate raw transcript was saved.

At H124, a further four-unit pair also returned UNKNOWN: the interval model
used 4.000012 units with 57,252 branches and 8,546 conflicts; the indexed model
used 4.078426 units with no branches or conflicts. Its [raw solver output](h124-4.log)
is retained. These outcomes do not establish H124 feasibility.

As a source-bound sanity check, the archived `result-original` assignment has
objective 134, chooses all seven original implementations, satisfies every
retained difference and computed issue window, and has engine peaks exactly
6/12/2/2/1 for VALU/ALU/LOAD/STORE/FLOW. This is a check of the relaxation
against an existing source assignment, not a new full-native replay.

Run the source and incumbent checks without a solver lease; solver invocations
must run under S. The source models and incumbent archive are repository files.

```sh
python scripts/research/late_bit_time_index.py --export-only --pair
python scripts/research/late_bit_time_index.py --verify-incumbent --horizon 134 --pair
python scripts/build_slot.py run --slot S --who late-bit-time-index --minutes 8 \
  --purpose 'Compare pinned native calendar formulations' -- \
  python scripts/research/late_bit_time_index.py --pair --budget 16
```
