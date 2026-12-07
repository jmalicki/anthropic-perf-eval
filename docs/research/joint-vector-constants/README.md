# Shared producers for constants

The native vector-constant pass has a fixed recipe for nine uniform words. With all nine demanded, its dependency depth is six cycles and it issues nine vector instructions. A shared graph can pay for an intermediate once and feed several outputs. [Native recipes](../../../scheduler_rs/src/kernel_builder/transform/vector_constants.rs)

## A deadline decision

The reduced model starts with one lane-wise equality that produces ones in cycle one. It has six vector slots per cycle, one-cycle producer latency, and unsigned 32-bit addition, subtraction, multiplication, XOR, AND, OR, left shift by 0–31, and multiply-add. There are no literal loads. The finite decision model offers six optional intermediate words, 0, −1, 4, 5, 6 and 8. Each target or helper issues at most once. Each selected issue needs one recipe whose parents were issued in earlier cycles. Multiple parents can name an already computed word, and multiple children can consume it. Scratch availability and the surrounding kernel are outside this reduced timing model.

| Deadline | Minimum instructions in the candidate pool | Deterministic units for feasible decision |
| --- | ---: | ---: |
| 6 cycles | 9 | 0.001273 |
| 5 cycles | 10 | 0.000429 |
| 4 cycles | 11 | 0.000186 |

The limits 5/9 and 4/10 are infeasible. Nine is the unrestricted instruction lower bound under the one-output ISA for nine distinct words. Four is the unrestricted depth lower bound for this grammar and seed. Even ignoring all capacity limits and allowing arbitrary intermediate words, the full closure after three cycles is {−2, −1, 0, 1, 2, 3, 4, 5, 6, 8}, which excludes the target 33. One worker, seed zero, OR-Tools 9.15.6755, requested two deterministic units per decision. [Decision model and closure](palette.py)

## Full benchmark consumers

The ordinary 883 build uses eight of the nine fixed recipes. The first consumer outside the recipe for each output occurs at these zero-based issue ticks.

| Vector word | 1 | 2 | 3 | 9 | 16 | 19 | 33 | −3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Producer | 0 | 1 | 2 | 3 | 3 | 4 | 4 | 5 |
| First external SSA consumer | 12 | 27 | 27 | 9 | 10 | 5 | 7 | 37 |

The tightest consumer is a right shift using 19. Its data operand is a multiply-add issued at tick 4. Accelerating just 19 leaves this shift at tick 5 on the existing calendar. Conversely, the last recipe result, −3, can move many cycles without delaying its first consumer. The isolated four-cycle construction alone gives no full makespan improvement.

A complete single-use scalar literal followed by a broadcast can sometimes become one vector instruction using other resident constants. The [physical diagnostic](broadcasts.py) checks every broadcast using the source tape's dual-layout symbolic scratch values before that bundle. Both inputs and results are machine words. It requires that the new vector inputs have intact vector writers and the scalar producer has exactly one physical consumer. The program then verifies structural equality of the written set and every final written value against the original on both layouts. This is a discovery and validation tool for SSA instruction selection.

| Replayed full source | Replacement words | Retired scalar issues | Result cycles |
| --- | --- | --- | ---: |
| Ordinary compiler 883 | 16896 = 33 << 9, 4 = 1 << 2, −1 = 1 − 2 | 2 LOAD, 1 FLOW | 883 |
| Packed 880 | 16896 = 33 << 9 | 1 LOAD | 880 |

Each replacement occupies the original broadcast's vector issue slot. Both resulting tapes passed the strict frozen tests and eight full memory-frame and reference replays per tape across the two layouts. The packed graph still prices at 52,534 against 52,512 units at horizon 879. Even after removing scratch reuse and memory ordering and permitting independent vector lane clocks, weighted demand is 52,517 against 52,512. The saved tick-5 LOAD has zero direct price in this certificate. The result closes the makespan gap at 880 for that fixed choice of producers with the covered issue encodings. These bounds do not cover other choices of producers. [Price certificate](../packed-pooled-880/target-879.json)

From the project root with the project Python environment:

```sh
study=docs/research/joint-vector-constants
python "$study/palette.py"
PYTHONPATH=. python "$study/broadcasts.py" docs/research/target860-resource/native.kernel.json.gz
PYTHONPATH=. python "$study/broadcasts.py" docs/research/packed-pooled-880/kernel.json.gz --write "$OUT/packed.json"
python -m scripts.research.retiming_price_certificate "$OUT/packed.json" docs/research/packed-pooled-880/target-879.json --independent-lanes --dependency-scope scratch-dataflow
sh scripts/check_upstream.sh --strict --kernel "$OUT/packed.json"
```

Set OUT to an existing scratch directory. The ordinary and packed input instruction digests start with 4e516339 and 98fd3b71. [Ordinary source](../target860-resource/README.md) · [Packed source](../packed-pooled-880/README.md)
