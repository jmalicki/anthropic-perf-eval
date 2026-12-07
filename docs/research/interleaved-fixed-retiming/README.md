# Fixed retiming of the interleaved R3/R5/R9 tape

The interleaved packet program has a verified **965-cycle** schedule and a
**901-cycle** lower bound on its fixed physical instruction and scratch
assignment. The matched 883-cycle native reference proves optimal on its own
fixed graph. The interleaved program's earlier bundle-level schedule took
1,144 cycles. Fine-grained greedy scheduling produced 965 directly from the
1,724-cycle [input tape](tape.json.gz).

| Fixed tape | ALU / VALU | LOAD / STORE / FLOW | Fixed path | Verified schedule | Lower bound |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native | 10,471 / 5,273 | 1,655 / 95 / 861 | 882 | 883 | 883 |
| Interleaved | 10,464 / 5,222 | 1,698 / 394 / 848 | 884 | 965 | 901 |

The interleaved tape spends 52,240 pooled arithmetic lanes including its setup,
which is 415 fewer than native. A horizon of 860 exposes at most 51,600
arithmetic lanes even with ideal exchange between scalar and vector
instructions. It therefore still needs at least 640 net lane savings. On the
current encoding the raw capacity floors are 872 ALU, 871 VALU, 849 LOAD, 848
FLOW and 197 STORE.

Both graphs use the same conservative two-ABI address proof and the compact,
source-ordered STORE frontier. The latter independently audits the preserved
memory ordering including strict edges. Both selected schedules preserve the
physical operands and instruction counts, and pass full final-memory and
reference replay at seeds 123 and 9241 under both ABIs. The interleaved form
uses all 1,536 scratch words. The exact graphs have 150,099 and 165,173
precedences respectively.

## Windows at the fixed assignment

| Engine | Lower bound | Rejected makespan | Confined ticks | Issues / slots |
| --- | ---: | ---: | --- | ---: |
| FLOW | 900 | 899 | 17–106 | 91 / 90 |
| ALU | 896 | 895 | 483–745 | 3,160 / 3,156 |
| LOAD | 895 | 894 | 553–780 | 457 / 456 |
| VALU | 893 | 892 | 587–712 | 757 / 756 |
| STORE | 885 | 884 | 99–99 | 3 / 2 |

The FLOW witness contains 74 VSELECT and 17 ADD_IMM issues. The LOAD witness
contains 457 VLOADs. At makespan 900, four early FLOW windows are saturated
including ticks 0–107 with 108 FLOW issues. Propagating those windows through
the unchanged graph confines 26 LOADs to ticks 0–11, with 24 slots. That
certificate proves 901 before CP-SAT. The full [receipts](receipts.json.gz)
contain source-indexed operations, saturated-window membership and the
propagated cutoffs.

Dropping scratch write-after-read and write-after-write constraints while
retaining scratch value dependencies and the same memory frontier is a
relaxation of the fixed graph. In that relaxation the critical path drops
from 884 to 352, the FLOW window bound drops from 900 to 858, and the strongest
direct window proves 875 for ALU. Scratch placement and the early FLOW window
are therefore concrete targets if keeping this program. These lower bounds
give no feasible assignment for the relaxed scratch lifetimes.

## Deterministic settings

Both solves configured OR-Tools 9.15.6755 with 4 deterministic units, one
worker and seed zero. The native proof consumed 0.047772235 deterministic
units. OR-Tools reported 7.741830013 units on the interleaved arm despite the
configured limit, with no wall-clock interruption. The first incumbent reached 965 cycles at 0.017911461 units. The returned
assignment produced the same tape as the greedy schedule.
The solver returned neither a better incumbent nor a stronger bound.
The 965/901 result is independently available from the greedy replay and
window proof.

## Reproduction

Use the same [native archive and retiming driver as #680](../scatter-alias-retiming/README.md)
and the [alias helper at #684 revision 6e3c32eb](https://github.com/jmalicki/anthropic-perf-eval/tree/6e3c32eb62e0bec1e9844421458bdad205d4aceb).
Set `ALIAS_CHECKOUT` to that checkout and `ORIGINAL_883` to the archived
`native.kernel.json`. The tape's framing is gzip and its SHA-256 below is
over the canonical JSON before compression.

```sh
study=docs/research/interleaved-fixed-retiming
driver=docs/research/scatter-alias-retiming
export PYTHONPATH=".${PYTHONPATH:+:$PYTHONPATH}:${ALIAS_CHECKOUT:?}/docs/research/ssa-gather-fields:$driver"
sha=90e4f435e8d74d5f51360a2e0e0227317daf93acd5a12ab4eb931c5e258841ce

python "$study/diagnose.py" "$study/tape.json.gz" "$sha" \
  --receipt "$study/receipts.json.gz"
python "$driver/retime.py" "$ORIGINAL_883" "$study/tape.json.gz" "$OUT/prep" \
  --compact-store-frontier --scatter-label interleaved-joint --scatter-sha "$sha" \
  --prepare-only
python -m scripts.build_slot run --slot S --who interleaved-fixed --minutes 9 \
  --purpose 'Matched fixed retiming of the interleaved tape' -- \
  python "$driver/retime.py" "$ORIGINAL_883" "$study/tape.json.gz" "$OUT/matched" \
    --compact-store-frontier --scatter-label interleaved-joint --scatter-sha "$sha" --dtime 4
```
