# Address instructions in four fast programs and the current native tape

The 861, 864, and 865 programs perform the same 40,960 hash arithmetic lanes,
768 hash-correction lanes, and 4,096 node-mixing XORs as the 883-cycle native
tape. Their choices of address representation differ. The measurements below
use instructions actually issued by the frozen machine on seeds 123 and 9241,
including the 861 program's indirect jumps. All ten runs produced the reference
Values. The [public program manifest](../public-kernels/manifest.json) pins the
source and emitted instruction digests.

| Program | R5 address lanes | R7 | R9 | Total address lanes | Broadcast issues | LOAD / STORE / FLOW issues | Changed header or tree words |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| Ordinary native 883 | 448 | 512 | 512 | 2,256 | 30 | 1,655 / 95 / 861 | 0 |
| rosadelmar 861 | 256 | 0 | 256 | 1,248 | 6 | 1,684 / 1,434 / 849 | 518 |
| txdywy 864 | 256 | 256 | 256 | 1,536 | 6 | 1,688 / 530 / 851 | 518 |
| Kiet1308 865 | 256 | 256 | 256 | 1,536 | 5 | 1,680 / 474 / 850 | 512 |
| Sakauma 880 | 472 | 0 | 256 | 2,008 | 13 | 1,724 / 1,591 / 843 | 256 |

R5, R7 and R9 are round numbers from data-flow attribution. The 880 also pays
512 address lanes in R8. Its zero in R7 alone overstates its saving.

## How far the issued instructions are from 860

The machine can issue 12 scalar ALU operations and 6 eight-lane VALU
operations per cycle. At 860 cycles the pooled arithmetic capacity is
51,600 lanes. The traces give the following signed differences from that
capacity. A positive value is work that must go away or move to another engine.

| Program | Issued arithmetic lanes | Lanes above 860 capacity |
| --- | ---: | ---: |
| Ordinary native 883 | 52,655 | +1,055 |
| rosadelmar 861 | 51,499 | −101 |
| txdywy 864 | 51,665 | +65 |
| Kiet1308 865 | 51,704 | +104 |
| Sakauma 880 | 52,330 | +730 |

Even before pooling ALU and VALU, the 861 trace fits each individual engine's
860-cycle issue budget. It has room for 13 more ALU, 11 VALU, 36 LOAD, 286
STORE and 11 FLOW instructions in aggregate. Whether those instructions can
be scheduled in 860 cycles depends on their dependencies, ordering and scratch
allocation. The 861 uses 1,156 fewer arithmetic lanes than native. Its 960-lane
difference in R5, R7 and R9 accounts for 83% of that arithmetic difference.

## What feeds the address

**R5 combines a signed digit with a selected factor.** All 256 address lanes in
each of the three fastest programs issue a multiply-add. Its inputs come
from an OR, a vector select and an earlier multiply-add. In the native trace,
192 of the 448 multiply-add lanes also consume a parity AND and another
multiply-add. This makes 192 lanes the measured R5 difference. Realizing it
requires a layout whose record offsets the signed digit can encode.

**R7 carries an address field through a load.** The native tape uses 512
multiply-add lanes. In both the 864 and 865, all 256 addends of the R7
multiply-add come from 32 vector loads. Each of the 256 words was written
by a scalar store whose payload came from an earlier vector load of stored
data. Both programs obtain the first multiply operand from 32 vector selects.
The 864 obtains the second operand for all 256 lanes with a single vector load
after eight scalar stores. The 865 uses the result of a single addition.
Shared setup and private per-lane stores have different costs even when they
feed identical multiply-add instructions.

**The 861 moves the carry across R7 and into R9.** Its 256 R9 subtractions
combine a selected value and a reloaded word. For 128 operands the most recent
writer was a scalar store and for 128 it was a vector store. In each case the
stored payload itself came from a vector load of stored data. The 864 and 865
also use 256 subtractions, but the second operand comes from their R7
multiply-add. Both strategies replace the native tape's 512 R9 multiply-add
lanes. The compiler can compare keeping a computed address live with storing
and retrieving a carried field.

These observations motivate choosing an address representation across its
producer **and** its later users. The native-to-861 difference across R5, R7
and R9 is 960 address lanes. The same comparison against the 864 or 865 gives
704. Port use and the exact memory frame constrain which part transfers to
the native compiler. The difference in total arithmetic work between 883 and
861 is 1,156 lanes; changes in other roles and idle slots also matter.

## Reproduce

Generate the ordinary 883-cycle native scalar tape with the
[native gather study](https://github.com/jmalicki/anthropic-perf-eval/pull/759).
Populate the four [local reference artifacts](../public-kernels/README.md).
The driver verifies all five instruction digests, follows actual reaching
definitions, and records counts for each operand position and both inputs.
A writer or load may supply multiple consumer groups; the per-group counts
describe reaching operations and cannot be added as marginal costs.

```sh
PYTHONPATH=. python docs/research/reference-stage-gap/instruction_families.py \
  "$native_tape" "$public_kernel_cache"
```

[Machine-readable result](instruction-families.json)
