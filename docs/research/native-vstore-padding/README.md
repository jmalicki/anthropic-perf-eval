# Dead VSTORE lane producers in native SSA

`--transform dead-vstore-padding` can remove a scalar producer when its only
consumer is one lane of a full-width VSTORE and the stored word is unobserved.
The rewrite retains the store address, all eight words of its footprint, and
the original memory effect annotation. The allocator still allocates a
readable eight-word scratch interval. A masked lane can therefore contain any
machine word.

The pass starts with the final memory contract and walks scratch dataflow
backward to identify which load results can affect outputs or faults. This
includes all memory addresses, even when the loaded value is unused. A
demanded packet VSELECT uses only the two specified packet fields. Each candidate is
checked at its physical address in both header layouts. An earlier read that
could see the affected word is allowed only when the original memory
annotations impose a WAR edge. Any potentially observing later or unordered
read keeps the producer.

Affine interval bounds handle most addresses. A bounded finite evaluation
handles arithmetic with disjoint alternatives, such as the signed R5
product, and follows stored pointer fields through statically addressed
stores. It requires a known earlier writer for every possible word and order
against every writer that could hit it. The final-frame rule applies only on
normal return. A later fault could expose an earlier partially changed Tree
or Index frame. The pass therefore requires
an in-range proof of the full access width of every memory operation on both
ABIs, even for undemanded load results. It declines programs with division or
remainder operations. Memory instructions remain in the program. The pass
requires a lane to be dead without relying on a later covering overwrite.

Constant encodings can select a different tagged supplier after dead-code
elimination. The pass authenticates every tagged producer, including later
duplicates, before relying on literal values for address proofs. Tagged
broadcasts are checked for the same word in each lane.

Symbolic lowering accepts an unspecified padding word only for an assembled
store lane with no SSA producer, implicit vector writer, or live-in. It still
checks the store binding and the entire physical scratch window.

## Matched full native run

The Values-only five-field source uses the graded memory contract and the
linear packet carry fix from #841. The study uses native greedy scheduling on the source at `5334c2b4` with all
32 R9 suffix biases.

| Arm | Cycles | ALU | VALU | LOAD | FLOW | STORE | Weighted arithmetic |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 888 | 10,304 | 5,291 | 1,664 | 878 | 116 | 52,632 |
| Dead VSTORE padding | 888 | 10,217 | 5,285 | 1,664 | 878 | 116 | 52,497 |

The source loses 135 scalar producers. Scheduling redistributes arithmetic
between ALU and VALU, so the two issued columns differ by 87 scalar slots and
6 vector slots. Weighted arithmetic counts each VALU as eight lanes. Peak
allocated live scratch fell from 1,264 to 1,250 words. The maximum scratch
address fell from 1,307 to 1,287. The earlier #841-based run also removed 135
lanes and kept both arms at 887 cycles.

Symbolic comparison identifies the changed words on both ABIs as the 127
Tree words at offsets 3, 7, …, 507 and eight Index words. Tree offset 511 is
retained because a later raw load can observe it. Both SSA graphs have the same
store footprint and the same symbolic terms for all 256 final Values on
both benchmark headers, with zero initial Indices as in the benchmark.
The usual symbolic lowering check and physical replay pass for each arm.
Physical replay covers seeds 123 and 9241 on each ABI.

From the project root with the native extension built:

```sh
PYTHONPATH=. uv run python docs/research/native-vstore-padding/measure.py /tmp/native-vstore-padding
```

The output directory must be new. The checked-in receipt records compact
ordered tape digests and the matched arithmetic and replay counts.
