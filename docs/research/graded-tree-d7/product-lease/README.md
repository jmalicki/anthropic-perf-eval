# Can the full program stage four successor pointers per record?

Yes, under the graded Values contract on both headers. Two signed-product addresses can reach eight parent triples and 32 child records. Each child holds the original three data words followed by four D7 pointers. One 400-word layout borrows 80 words from Values. All 80 are read as original input before their stage stores and committed as final output after their last record use. It fits 40 whole eight-word stores without moving an original input read or an output write. The placement is pinned to the #809 source before retiming and includes all physical padding. [Selected layout and 40 store clocks](placement.json)

This addresses one obstacle to matching the 861 reference. Its round-5 address extends the prior cursor with one FMA. Its round-7 lookup selects a pointer already present in the resulting record. On #809 the corresponding computations use 512 and 448 arithmetic lanes. A separate full producer must still compute and select the four fields, assign scratch, schedule the additional instructions and replay the final program. The memory check below uses the existing machine's addressing and word versions to establish when the representation can coexist with the program's data.

## Geometry and memory lifetime

The existing product-layout search gave 18 minimum-span layouts with both factor sets and the base displacement restricted to multiples of eight, three parent fields, seven child fields and a 400-word limit. Each occupies 399 words from first to last live field and reaches an extent of 400 under full-width loads. No layout fits 256 words even when the alignment restriction is removed, within the searched signed-product family. Sparse spaces between records remain untouched.

Let I be the header's Indices pointer. For the source's normalized branch bits b0 through b4, the selected solution has the following address expressions. The native low digits are b2−2 and b4−2, so the last two factors below can be negated to use them directly.

```text
P3 = I - 128 + 8*b0 + select(b1,240,160)*(2-b2)
P5 = P3 + select(b3,16,-16)*(2-b4)
```

For the two remaining bits x and y, define r = 7−4b0−2b1−b2. Field 3+2x+y contains Tree+55+64r−32b3−16b4−8x−4y. On both headers this equals the R7 address computed from the original tagged child and bias. Choosing the field can therefore remove the arithmetic address dependency if the scheduler can afford the routing.

We translated the 18 layouts to all 113 possible integer offsets inside the contiguous 512-word Indices and Values area. Of 2,034 placements, all preserve the scheduled final writes and 506 also respect the original Values reads and admit every stage store. The selected allocation uses 30 VSTORE windows in Indices and ten in Values. A stage can read its operands on the tick of the old setup STORE that captured them. An original input LOAD may issue on the tick of the replacing stage STORE because loads observe the pre-bundle memory. The first consumer of a staged row must issue on a later tick. The two-store issue capacity includes every unaffected STORE.

The independent checker reconstructs the two original memory images and the possible address set at each instruction. It labels each stored lane by its original instruction, tick and lane. For each ABI the relocated accesses preserve 12,288 possible parent field instances and 24,576 possible child field instances. All 32,768 possible outgoing pointer fields agree with the old R7 expression. All 426,084 unaffected read windows see the same reaching words and all 256 final Values words keep their exact output STORE version. The checker does not assume that equal unknown numerical values share a producer.

## What setup would cost

At the chosen stage dates, the original physical scratch binding supplies 10 of the 40 row addresses and 56 of the 128 outgoing pointers. No row has all four pointers in the required contiguous scratch positions. An exact minimum-cost flow assigns each row to any legal stage tick with remaining STORE capacity and defers it if that improves operand availability. Even the best assignment leaves 102 of those 168 operand occurrences without an existing scalar supplier recognized by finite constant propagation on both ABIs. The census counts operand occurrences. A vector operation or a shared producer may supply several occurrences. A different scratch binding changes this accounting.

## Reproduce

First regenerate the exact 1180-bundle source and its associated address audit with the [tagged producer](../signed-parent.md). Its 1080 nonempty bundles have the same operations. Keep the empty bundles when checking coordinates; the audit and these receipts use the original bundle indices. Run from the repository root using the project Python.

```sh
s=docs/research/graded-tree-d7/product-lease
PYTHONPATH=. python -m scripts.research.product_record_layout --parent-words 3 --child-words 7 --alignment 1 --limit 256
PYTHONPATH=. python "$s/study.py" "$out/source.json" "$out/audit.json" > "$out/placement.json"
cmp "$s/placement.json" "$out/placement.json"
PYTHONPATH=. python "$s/check.py" "$out/source.json" "$out/audit.json" "$out/placement.json"
PYTHONPATH=. python "$s/suppliers.py" "$out/source.json" "$out/audit.json" "$out/placement.json" > "$out/retimed-stage.json"
```

## Physical producer and path-correlated checks

[PR #815](https://github.com/jmalicki/anthropic-perf-eval/pull/815) materializes all 40 records and consumes their four outgoing pointer fields. The best of its original emitted calendars takes 1,354 cycles. Reapplying the first-use scheduler and scratch allocator gives **998 cycles**, with a peak of 1,158 live scratch words. It checks 147,456 reaching reads and preserves the producer's written memory on both ABIs. All eight machine replays and all nine vendored tests pass at 998. With the same two-unit deterministic budget used on the 886 control, CP-SAT returned 998 with a lower bound of 996 on this fixed physical graph, consuming 2.819272 deterministic units. The first incumbent appeared at 0.016196.

The four-field implementation removes the arithmetic used to reconstruct each R7 address. It also copies four scalar fields from each of 256 independent D5 loads into contiguous vector operands, charging 1,024 scalar copies. Across the complete program it executes 11,898 ALU and 5,146 VALU issues, or 53,066 arithmetic lanes. This is 624 more than the 886 control. Its current scalar encoding alone needs at least 992 cycles, even with scratch rebinding. Between these two complete programs the 886 control therefore wins regardless of the remaining two cycles of fixed-graph search on the 998 tape. The choice of how to move the loaded fields to the next vector consumer changes that conclusion.

The physical verifier follows actual instructions, bundle read/write timing and possible memory origins. At each mapped load it proves that the candidate's address is the prescribed function of the source address **on the same input**. It compares every demanded payload to the source at that address. Only then can both runs use a shared symbolic result for that read. For a stored pointer the checker additionally proves its actual memory word equals the header-relative continuation on every admitted D5 row. Fresh independent values stand in for unobserved padding. The paired branch proof uses 32-bit Z3 bit-vectors with arbitrary words standing in for shared hash expressions. It checks all 256 final Values and prohibits writes to the header or the protected Tree suffix. A negative control swaps the last R7 select's data arms. The possible addresses remain the same; the correlated check produces a counterexample.

On each ABI the vector and compacted vector tapes use nine distinct UNSAT queries for 1,536 address obligations after renaming equivalent variables. The scalar and hybrid tapes use 36. All four have 256 structurally equal final Values terms per ABI. The independent earlier lifetime receipts can also be reproduced without the full producer. [Physical digests and solver receipt](physical-proof.json)

Set `consumer` to the output directory of the [physical producer at d90ce84c](https://github.com/jmalicki/anthropic-perf-eval/blob/d90ce84c10218e5604b7f2d294b9c100407d5975/docs/research/graded-tree-d7/product-lease/consumer.md). Use the following checks on its packed tape and the original tagged source. Run the final CP-SAT command under the repository solver slot.

```sh
PYTHONPATH=. python "$s/verify_tape.py" "$out/source.json" "$out/audit.json" "$s/placement.json" "$consumer/packed.json" "$consumer/packed-provenance.json"
PYTHONPATH=. python "$s/reject_swapped_route.py" "$out/source.json" "$out/audit.json" "$s/placement.json" "$consumer/packed.json" "$consumer/packed-provenance.json"
study="$PWD/docs/research/graded-tree-d7"
(cd "$retimer" && PYTHONPATH=.:docs/research/vectorize-scalar-users python "$study/first_use_retime.py" "$consumer/packed.json" "$out/998.json")
PYTHONPATH=. python "$study/pure_replay.py" "$out/998.json"
PYTHONPATH=. python "$study/pure_replay.py" "$out/998.json" --grader
(cd "$retimer" && PYTHONPATH=. python docs/research/vectorize-scalar-users/full.py "$out/998.json" "$out/fixed-998" --arms original --budget 2)
```
