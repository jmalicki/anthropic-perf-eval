# The 877-cycle load window follows from demanded stage data

Both Values-only tapes have 1,711 LOAD issues with at least 21 ticks of work after issue. With two LOAD slots, an 876-cycle schedule gives them only 1,710 slots. The bound is already implied by 48 memory RAW edges on the 885-cycle tape and 47 on its 884-cycle retime. Every edge was witnessed on both unmodified Machines. The witness records a demanded read lane, its last committed store lane, and the memory word whose value the store changed. The scheduling claim fixes these reaching versions and the physical instruction inventory, while relaxing scratch locations and excluding memory anti- and output dependencies.

## Where the 63 tails come from

The 63 VLOADs read 504 contiguous original words at Tree offsets `[7,511)`. Each VLOAD has a statically proved single address of the form `Tree+7+8k`. All eight output lanes of each load are transitively demanded. The raw 924-cycle producer reads them at ticks 27–140. The 885-cycle descendant reads them at ticks 18–99. In both retimes their scratch-only tails are two ticks. Their payload arithmetic feeds setup VSTOREs, and conditional-address packet gathers consume those stored words before the traversal continues. In the sparse proof the first memory crossing of 3, 13 and 47 of the loads goes through the D3, D5 and D7 staging tables respectively. The chosen paths use no transfer-bank edge.

For each of the 504 words, the straight-line provenance interpreter tracks exact `original_word XOR mask` into staging destinations. Each original word reaches at least one later demanded lane on each ABI across seeds 1, 67, 123 and 9241. There are 24 witnessed D3 placements, 97 D5 placements and 384 D7 placements. Tree word 15 has one demanded placement in both D3 and D5. The larger static write census also sees table padding and unrelated staged copies. Each receipt records the payload origins, masked values, physical store IDs and which placement/lane pairs had concrete demanded witnesses. The two retimed kernels each have 13,528 VLOAD output lanes overall, of which only 5,286 survive transitive demand.

## Edge controls on the exact 885 tape

| Graph | Memory edges | LOAD window bound | Target loads still have ≥21 trailing ticks |
| --- | ---: | ---: | ---: |
| All possible memory footprints | 33,426 | 877 | 63 |
| Directly read LOAD lanes only | 31,184 | 877 | 63 |
| Transitively demanded LOAD lanes, memory RAW only | 25,552 | 877 | 63 |
| Singleton-address memory RAW only | 464 | 858 | 0 |
| Witnessed changed-store RAW and transitively demanded scratch RAW | 4,422 | 877 | 63 |
| Sparse witnessed RAW and transitively demanded scratch RAW | 48 | 877 | 63 |

The abstract full-memory graph has 33,426 edges on the seven-word ABI and 33,425 on the eight-word ABI. The demanded RAW and concrete witness edge sets agree on both layouts. With the same tail measure, keeping only WAR and WAW returns all 63 targets to two ticks. In the transitive witnessed graph they still have 104–150 trailing ticks. Equality of the opcode counts and demand between 884 and 885 lets both certify 877 with individually enumerated slot IDs. The raw producer also certifies the 877 LOAD bound. It has more ALU issues and a separate stronger arithmetic constraint.

The sparse certificate picks one path of length 21 from each of the 1,711 LOADs, preferring paths with fewer memory crossings. All distinct memory edges on those paths are retained. There are 36 D7-stage, nine D5-stage and three D3-stage edges on 885. The 884 tape requires 34, 11 and two respectively with the same selector. Each concrete pair has a strict one-tick RAW requirement under fixed versions because bundle loads see pre-commit memory. A single clock must satisfy all such observed pairs regardless of which sampled input witnessed each pair.

Physical instructions with unused destinations still occupy a slot, although a rewrite may delete a dead operation. The five fully dead LOAD issues in each tape are already outside the charged 1,711. Removing them alone leaves this window unchanged. Changing table producers, changing reaching values, or replacing a counted LOAD opens a different scheduling problem.

## Reproduce

Generate the 924-cycle producer with the `--bank-alu --no-deferred-copies` arm from the native Tree staging study at `325be82b`. For the exact certificate inputs, start with `table-885.json.gz` from the cross-tick retiming study at `8f1813a1`. Run its `fuse.py --limit 20` command to produce the balanced 885 tape, then its `reallocate.py` command for the 884 tape. Each receipt pins the ordered instruction SHA-256 and uses operation IDs in physical bundle order. Empty bundle dictionaries are omitted before assigning IDs. [Native Tree staging and producer commands](https://github.com/jmalicki/anthropic-perf-eval/pull/801) · [Cross-tick retiming inputs and commands](https://github.com/jmalicki/anthropic-perf-eval/pull/803)

```sh
study=docs/research/staged-load-tail
PYTHONPATH=. python "$study/census.py" "$BALANCED_885" "$OUT/abstract-885.json"
PYTHONPATH=. python "$study/witness.py" "$BALANCED_885" "$OUT/885.json"
PYTHONPATH=. python "$study/witness.py" "$BALANCED_884" "$OUT/884.json"
PYTHONPATH=. python "$study/witness.py" "$PRODUCER_924" "$OUT/producer.json"
```

The witness runs use no CP-SAT solve. The abstract trace passes through both header arrangements. Each concrete trace independently checks the 256 final Values against the reference. The certificates and per-lane witnesses are in `885.json.gz`, `884.json.gz` and `producer.json.gz`.
