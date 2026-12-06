# Independent typed gather-origin controls

Both fixtures start with a single-use VLOAD whose safe original window
covers memory words 0–7. The scratch fixture uses lane 0, so narrowing
requires no literal edit. The pressure fixture uses lane 5 and shifts
the original literal from 0 to 5. The scalar replacement writes the
original lane alias in both fixtures. Both inputs have an immutable
scratch prefix initialized by a declared live-in address map.

| Fixture | Original | Forced narrowing | Open physical choice |
| --- | --- | --- | --- |
| Scratch | 3 cycles, 9 words | 3 cycles, 2 words | 3 cycles, 2 words; narrowed |
| LOAD pressure | 3 cycles, 16 words | 4 cycles, 9 words | 3 cycles, 16 words; original |

Each physical query minimizes cycles and then scratch addresses on the same
two-arm model, with one worker, seed 0 and a one-unit deterministic budget.
Fixed arms pin only the selector. Clock variables are shared
by SSA issue ID. The model includes native engine capacities, producer
precedence, contiguous vector destination addresses and per-word physical
lifetimes. Two-phase lifetimes permit an old-value read and a new write on
the same bundle, and account for every vector write lane at issue even if
only one lane remains live. Read and write regions are disjoint in both
fixtures, and the store addresses are distinct. The immutable ingress
scratch prefix is included in each reported footprint.

The pressure fixture adds three independent scalar LOAD/STORE pairs. The
original pointer literal 0 can issue as one ALU XOR of the same live-in
word with itself, leaving four LOADs. The shifted literal 5 deletes that
specific old recipe and requires a LOAD issue. The resulting five LOADs
must all precede an observing STORE, directly or through the gather.
At three total cycles that leaves only the first two ticks, which have
four LOAD slots. The forced four-cycle result follows from a native
capacity bound and a physical witness.

In the three-cycle original schedule the gather must issue on tick one,
alongside another LOAD. Their simultaneous writes require nine distinct
scratch words beyond the seven ingress words. The narrowed four-cycle
schedule needs at least two simultaneous scratch writes because there are
five LOADs in the three ticks before the final stores. These witnesses
meet both scratch bounds. In the scratch fixture the gather write alone
requires eight words originally and one after narrowing, alongside one
reserved ingress word.

The synthetic constant recipe is deliberately limited to direct LOAD
and the old zero-producing XOR. Other ways to generate 5 are outside
the offered instruction choices. The standalone origin pass maximizes
narrowings in both fixtures. In the pressure fixture the downstream
selector needs access to the original form to recover the faster schedule.

Both Machines check every memory word and the modeled cycle count on
four seeds for each selected schedule. See `receipt.json` for the
calendars, native instructions, issue counts and selected encodings.

From the repository root:

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S \
  --who gather-origin-controls --minutes 6 --purpose 'Verify reduced controls' -- \
  python docs/research/gather-origin-controls/run.py
```
