# One code table for four shallow visits

A generated full kernel can use a single immutable family of XOR-and-jump cases in rounds 3, 4, 14 and 15. It loads 24 adjacent shallow tree words into scratch once. Each case reads the tree word for each visiting lane directly from that cache and XORs it into the lane's hash register. The last case returns through a scratch register. The experiment covers the frozen benchmark's 256 lanes, 16 rounds, height ten and root-start input. The scheduler used for this comparison places operations in round order and packs independent operations by engine capacity.

For two lanes of heap indices (a,b), the target is a family offset plus (16a+b). For three it is the offset plus (256a+16b+c). Within a depth each participating index ranges over at most 16 successive values, so the encoding is injective. The depth-three and depth-four sets are disjoint. The same physical hashes, operands, jump-target vector and relocated family therefore work at all four visits. Each two-lane family has 320 defined instructions in a span of 392 positions. The three-lane form has 4,608 defined instructions per three-lane family in a span of 6,280. Ten cohorts of three vector groups and one cohort of two cover the benchmark.

| Kernel | Executed cycles | Static bundles | Executed case bundles | Arithmetic lanes | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|---:|---:|
| Matched gather | 3,812 | 3,812 | 0 | 69,240 | 4,180 | 64 | 65 |
| Two lanes per case | 3,866 | 53,530 | 512 | 69,240 | 3,291 | 64 | 584 |
| Three lanes, final cohort of two | 3,686 | 508,870 | 352 | 69,240 | 3,251 | 64 | 424 |
| Three lanes with biased heap indices | 3,693 | 508,877 | 352 | 69,240 | 3,251 | 64 | 424 |
| Three lanes with case-produced successor bases | 3,678 | 508,862 | 352 | 68,888 | 3,603 | 64 | 424 |

All counts include target generation, startup, instruction fetch, table cache loads and the final stores of both output arrays. They are invariant across the four tested executions of each variant. The successor variant uses the two LOAD ports in each depth-four case to write the values (2i+1) for up to two participating lanes. The next index update adds the hash parity to that supplied base, which saves 44 vector multiply-adds over both visits in the three-lane version. Biased indices fold the family base into the last lane's index and pay for compensation at ordinary gathers, branch updates, depth wrap and output.

## Comparison with the 883-cycle compiler graph

The standalone gather is a control for this code generator. The existing 883-cycle tape uses packets and a separate allocator. A typed data-use cut at the 1,024 shallow XOR node operands on that graph separates work which could disappear from work still needed by deeper visits.

| Exclusive producer operations | Retain round-5 address inputs | Supply new round-5 address inputs |
|---|---:|---:|
| Packet VLOAD | 512 | 512 |
| Ordinary / demanded vector selects | 96 / 128 | 238 / 128 |
| Vector multiply-add | 32 | 90 |
| Vector bit mask | 64 | 160 |
| Vector broadcast | 0 | 6 |
| Scalar arithmetic | 0 | 6 |

In the first column all 32 eliminated multiply-adds occur in round 14. Early round-3 packet addresses have a live use in the round-5 address recurrence. In the second column the experiment retains the 32 final round-5 multiply-adds and removes their incoming edges. This gives a gross ceiling on a replacement which supplies those operands in a new representation. The additional retired multiply-adds occur in rounds 2 (two), 3 (32), and 5 (24). The five sets of 32 bit masks produce the branch predicates for rounds 2, 3, 4, 13 and 14. Reconstructing those bits charges 1,280 arithmetic lanes against the gross ceiling. After that charge the second column has 774 arithmetic lanes available for the new target generation and setup. Delivering physical packet pointers also requires runtime relocation or a header-specific path. The successor experiment emits relative heap indices, and its 3,678 cycles do not establish a schedule on the 883 graph.

The same checker traces all 256 demanded vector selects in the 883 tape. Each consumes four independent VLOAD outputs. For each of the 1,024 live decisions, the physical select reads words zero and one of a single eight-word load. To pack eight independent decisions into one move-free select, let its arm window starts be A and B. A single VLOAD for each pair requires a separation of at most seven. With separation d from one through seven, the windows overlap in 8−d scratch words and force distinct lane operands to coincide. At separation zero each lane's alternatives coincide. Complementary output masks alone therefore cannot merge these selects for general data. Changing the producer premise, or proving equality of the source nodes, gives a different layout problem.

## CFG region interface

The emitted region consumes heap indices, live hash words, a relocated return PC and a 24-word read-only scratch table. Each case writes the next two or three XOR results and reads a ready next-target operand. A successor-producing case also defines up to two scalar next-index bases. The caller must preserve the target vector until the final indirect jump. It may reuse this scratch for the subsequent hash. The highest occupied address in the emitted benchmark is 1,519 of 1,536 words.

An SSA scheduler can expose those ports as one alternative to its packet selector. Integration needs a proof of the incoming index domains, a register allocation valid across every case and both calls, and a layout that puts every direct target at the emitted relocation. It also needs to account for shared target constants, scratch-table live ranges, case FETCH and the common return. The prototype verifies target collisions while building each domain, traps if execution fetches a hole, and replays full programs. Checking the full program on arbitrary inputs and integrating these obligations with the existing 883 allocator remain open.

## Reproduction

Run the generator with the repository build-slot wrapper. It checks the complete final memory against the official local and frozen implementations at seeds 123 and 9241. The optional output directory receives per-phase issue and fetch counts. The cut checker accepts the placed SSA corresponding to the native 883 pin.

```sh
python scripts/build_slot.py run --slot any-build --who shallow-dispatch --purpose "full-kernel dispatch replay" --minutes 5 -- python -m scripts.research.shared_shallow_dispatch --output-dir /tmp/shared-dispatch-counts
python -m scripts.research.shallow_dispatch_cut /path/to/883.ssa.json
```
