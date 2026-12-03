# Full-batch eight-round public donor control

The straight-line public 864 tape runs 16 rounds over a height-10 tree and 256 values. Its public ABI permits writing the tree and index staging memory. To compare its first eight rounds with a native eight-round program, the prefix reducer finds the eight-round values for all 256 items in the donor's scratch registers. It follows the selected per-word producers, including both select arms, and retains their complete machine instructions. The closure stabilized after eleven inputs. All 256 outputs of the executable slice matched the frozen reference on seeds 20,000 through 20,063. The native 468 program also preserves its stronger protected frame. [Exact native 481/468 receipts](https://github.com/jmalicki/anthropic-perf-eval/blob/acdaa25b/docs/research/raw-tree-anchor-fixed-controls.json)

| Instruction source | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Retained donor instructions | 5,239 | 2,539 | 878 | 418 | 433 |
| Added output adapter | 136 | 20 | 35 | 32 | 0 |
| Executable comparison | 5,375 | 2,559 | 913 | 450 | 433 |

The pointer and XOR restore constant must survive donor execution. The adapter reads the destination header before running the slice. Only 28 aligned eight-word blocks are globally untouched. For 32 output captures and one restore block, the allocator claims 19 previously touched blocks after their last donor or live-out capture read. This choice avoids spills. The adapter writes the final vectors after the donor finishes using memory for staging. Its original order takes 982 cycles. The exact instruction SHA-256 is `182fdf7b12eb0d334e19d469f24b51110eebd4a16ba14fbad77217d9f7771225`.

On this executable adapter, fixed-instruction CP-SAT returned **691 cycles with lower bound 672**. The result was FEASIBLE. The solver used one worker, seed zero and 3.488435 deterministic units against a requested two. It stopped on deterministic time. The scheduled instruction multiset and full dependence graph were checked. All 64 frozen inputs returned the expected 256 values. The schedule SHA-256 is `a4fb3350d9ca7a8fa70836c2eb308f220e40cd2ce1fab379dee62c61b031c367`.

Across retained donor slots, the full-tape operand signature trace on seeds 123 and 9241 identified 2,560 core hash lanes and 256 node XORs at each of rounds 0 through 7. It found 256 parity producers per round through round 6. No matched arithmetic anchor belonged to rounds 8 through 15. Counts refer to sampled labeled arithmetic. Shared setup and routing instructions have no unique source round. The 9,507-slot closure takes original donor ticks 0 through 758 and has instruction SHA-256 `19f5e7d107a4f30aca27ef01056bb6c658afb061e79b4dd8b00f8995df68da50`. [Operand signature trace](../../scripts/lane_role_attribution.py)

## Bounds before adding the output adapter

| Fixed instructions and dependency model | Critical path | Strongest one-sided capacity bound |
| --- | ---: | ---: |
| Symbolic memory aliases plus fixed scratch | 665 | 668 |
| Fixed scratch only | 658 | 661 |
| Scratch reads from their original producers, using freely renamed scratch | 351 | 440 |

The scratch-only witness spans 490 read-after-write and 167 write-after-write edges of one cycle each, plus 28 zero-latency write-after-read edges. After 598 cycles of tail reservation, 373 VALU instructions need 63 issue cycles. This accounts for the 661 floor independently of every main-memory edge and every adapter operation. An independent scratch reconstruction plus concrete memory conflicts for seeds 123 and 9241 gives the same floor. All induced edges fit the original donor calendar. The symbolic lift checks pairs of potentially overlapping addresses using value sets and Z3. An unknown solver result raises an error. One 665-cycle path contains 478 scratch RAW, 178 scratch WAW and eight memory RAW edges of latency one. It also contains 35 scratch WAR and seven memory WAR edges of latency zero. Scratch edge labels can overlap and each edge is counted once on this path. The symbolic lift includes 91,719 memory edges. The 668 witness reserves 605 tail cycles before issuing the same 373 VALUs.

The native 468 schedule is 193 cycles below the donor's bare fixed-scratch floor. This compares the actual induced donor instructions and physical register reuse. Changing register assignment, removing dead lanes, altering boundary layout or replacing instructions can change the result. The 440 relaxed floor leaves the renamed case open.

## Reproduction

Obtain the [public tape](public-kernels/README.md), then run the following from the repository root.

```sh
python -m scripts.build_slot run --slot S --who full-donor-r8 --minutes 12 --purpose 'fixed public full-batch prefix control' -- python -m scripts.research.full_batch_prefix_control artifacts/public-kernels/864.kernel.json --groups 32 --rounds 8 --deterministic-time 2
```

The harness uses seed zero and one CP-SAT worker. It checks instruction identity and observed values for returned schedules, and verifies all bare fixed-graph edges against original issue order.
