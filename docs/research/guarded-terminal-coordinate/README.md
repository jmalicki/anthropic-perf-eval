# Guarded terminal gather coordinates

One native program removes all 32 round-10 address selects. A startup guard dispatches on the runtime tree base, and each arm uses one FMA per vector to form the next address. Relative to the straight-line 883 control, the resulting program uses 16 fewer arithmetic lanes and 32 fewer FLOW issues on the seven-word ABI or 31 fewer on the eight-word ABI. Both paths replay at **924 cycles**. The work reduction survives physical allocation, though the measured calendar is slower than the control.

| Physical program | Cycles | ALU | VALU | LOAD | STORE | FLOW | ALU + 8 × VALU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Straight-line control, either ABI | 883 | 10,471 | 5,273 | 1,655 | 95 | 861 | 52,655 |
| Specialized arm alone, either ABI | 923 | 10,470 | 5,271 | 1,655 | 95 | 828 | 52,638 |
| Guarded path, seven header words | 924 | 10,471 | 5,271 | 1,655 | 95 | 829 | 52,639 |
| Guarded path, eight header words | 924 | 10,471 | 5,271 | 1,655 | 95 | 830 | 52,639 |

The control is the ordinary, frame-preserving, values-only height-10 tape produced at `65d011daf608`. The witness uses only this native tape. The full matching run options and raw capture hash are saved in [native-source.json](native-source.json). The [receipt](receipt.json) records instruction digests, per-layout counts, and the runs on seeds 0, 1, 2, 7, 17, 42, 123, 9241, and 2026. Replays compare all final Values, the header and tree, and memory after the Values array. The contract permits overwriting Indices.

## Coordinate and load legality

Let `B` be the physical tree base, `i` the round-9 heap index, and `t` the low bit of the true round-9 hash. The next heap index is `2*i+1+t`. In the portable control, the round-9 load starts at `P=B+i-7`. Its round-10 successor starts at `2*P+(9-B)-b`, where `b=1-t` is the low bit of the lazy hash. One VSELECT per group picks the appropriate addend.

Choose a round-9 payload lane `k` and use its window start `P=B+i-k` as the carry. The terminal address is `2*P+t`. A terminal payload lane `l` is legal when `l=1-B+2*k`. The lane parity differs between the two ABIs, even if each ABI can choose its own integer `k`. A single fixed terminal lane has no solution in this coordinate family. The Z3 checks prove the identities in wrapping 32-bit arithmetic and refute the shared-lane equations at that width.

| ABI tree base | Round-9 payload lane `k` | Carry `P` | Round-10 payload |
| --- | ---: | --- | --- |
| 7 | 3 | `i+4` | Scalar LOAD at `2*P+t` |
| 8 | 4 | `i+4` | Lane 1 of VLOAD at `2*P+t` |

Every round-9 window is inside the tree. The eight-word terminal arm can read up to six padding words from the start of Indices, while its sole demanded lane is the original selected tree word. The scalar arm removes 1,792 unused scratch writes without changing LOAD issue count. The source option that only changes the terminal access width retains the address selects. [Existing scalar endpoint](../terminal-scalar-payload.md)

## Construction and receipt

The dependence trace locates all 256 terminal address lanes and both coordinate readers. Each selected round-9 carry reaches only its gather and terminal FMA. The program follows both round-9 affine intercepts to two exclusive scalar literals and adds 4 or 3 to the literals for the respective ABI. It retargets the existing payload XORs to the equivalent lane of the rebased round-9 window. Reusing the existing D9 true-state restoration as input to the existing parity AND preserves its issue count. The original restored value preceded that AND for only 34 of 256 lanes, so this changes the schedule. One old parity lane also reaches a scratch lane of a later VSELECT with zero readers.

The 32 terminal VSELECTs and four exclusive bias producers retire. The guard reuses the tree base and one from the first four shared bundles. It adds one coissued ALU AND and a branch bundle. The eight-word arm coissues a jump with its last store. The static image has 1,843 bundles, while each path executes 924.

The calendar builder keeps original symbolic memory dependencies, orders overlapping scratch versions and recolors each arm. The two recorded memory edge sets are for the original layout-specific control. The changed load windows demand the same original payload words and the new padding has no downstream use, so their original memory edges suffice for the demanding reads. The guarded image includes only native-derived code. The physical checker independently decodes 145,528 scratch operand versions per arm and verifies each against the rewritten graph. Both arms use 1,102 scratch words, with word 1535 reserved separately for the guard. The checked guarded and control binaries are stored alongside the construction inputs.

```sh
uv run python -m scripts.research.guarded_terminal_coordinate --verify-committed
```

Pass `--out` with a new gzip file path to materialize the rebuilt image. The reproduction checks the pinned calendars and receipt and does not run CP-SAT.

## SSA and CP-SAT integration

A source pass would identify an affine carry shared by a one-demand gather and its binary-child successor. It would prove the affine bias can be absorbed in exclusive shared intercepts, identify the true-bit producer, and check all crossing register and memory uses. For each ABI it can solve the integer lane equation, choose the legal load width, and emit the matching memory footprint. The original straight-line lowering remains an alternative. If several groups use different layouts, their ABI-dependent choices share one guard. CP-SAT must charge the guard and rejoin, shared setup, path precedence, padded reads, and peak scratch together. This witness implements those choices for the pinned native calendar in Python. The Rust emitter and solver do not offer the choice yet.

The guarded tape still needs 52,639 arithmetic lanes, giving a pooled floor of 878 cycles even with free issue rebalancing. It needs a further 1,039 lanes of net credit to meet 860.
