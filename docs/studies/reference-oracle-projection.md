# Projecting the 880-cycle reference onto Stage 1

The portable projection takes **919 simulator cycles and 917 scheduled**, 15 cycles faster than the 934-cycle Stage 1 winner. It keeps the access rows from 934, covers both shallow visits and the three-level deep visit fully, enables all 32 grandchild banks, and starts 32 flow-selected pointers in round 8. [919 plan](stage1-reference-oracle-919-plan.json) · [Trials and audited reference coverage](stage1-reference-oracle-trials.json)

## Reference and compiler choices

The pinned public builder reproduced 880 cycles and passed the strict frozen harness. Source issue coordinates were checked against the captured bundles by cycle, engine and opcode. Rounds and groups are zero-based. [Pinned reference](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py)

| Rounds | Reference | Available projection |
|---|---|---|
| 0–2, 11–13 | Raw input/root XOR at round 0 and cached selects for all groups at depths 1–2 | The raw round-0 prefix can cover all 32. The 934 rows already select cached nodes at these depths. |
| 3–4, 14–15 | Both producer rounds load packets for all 32 groups. Consumers use overlapping packet lanes in all round-4 groups and 24 round-15 groups. | Both shallow prefixes can be 32. Existing consumers use scratch assembly and the pack-XOR rewrite. |
| 5–6 | All 32 groups load a three-level packet. Round 6 uses 13 scratch selects and 19 fixed-bank reloads in a noncontiguous split. | All 32 groups can load a seven-word packet. Pack-XOR covers round 6. The grandchild bank option applies to round 7. |
| 7 | All 32 groups reload a grandchild from one of four reused vector banks. The deep address derives from the round-5 packet address and later branch offsets. | The grandchild transform can route all 32 groups into restored banks. Portable pointer starts reconstruct the first address from the mirrored index. |
| 8–10 | All 32 groups use eight-word windows with the node at lane 6. A single FMA updates the physical pointer using true hash parity. | The portable flow window uses lane 7 and a flow choice plus FMA per pointer transition. |

Round-7 grandchild routing uses four store families in the reference, which together issue 1,024 scalar stores. The portable rewrite also issues 32 stores per group. The independent round-6 bank routing contributes 304 stores for its 19 groups. [Traversal](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1234-L1324) · [Bank stores and reloads](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1746-L1821)

For seed 123 the captured reference produces the expected 256 values, changes all seven header words and 249 tree words, and raises an out-of-range read on the local eight-word layout. The projection runs on both layouts and preserves memory outside index storage. The reference's exact lane overlap, group split and physical address formulation require additional representations under the compiler contract.

## Scratch allocation and measured controls

Before the allocator fix, the full shallow projection was refused at a reported peak of 1,540 words. Enabling 32 grandchild banks increased that peak to 2,564 at cycle zero, compared with 1,264 in the scheduler's section check. The export contains 320 vector groups with no scheduled definition or use. Each had been assigned a synthetic eight-word interval at cycle zero. Four eliminated lane packs per bank site explain the extra 1,024 words. The allocator now skips dead groups and retains definitions, ordinary and synthetic reads, fixed allocation and reserved zero.

| Projection on the allocator fix | Simulator cycles | Peak words | Arithmetic equivalents | Loads | Issue floor |
|---|---:|---:|---:|---:|---:|
| 934 plan | 934 | 1,497 | 6,922.5 | 1,794 | 923 |
| Root coverage only, all 32 | 934 | 1,521 | 6,921.5 | 1,794 | 923 |
| Full shallow coverage and root, two-level deep packets | 967 | 1,267 | 6,903.125 | 1,886 | 922 |
| Full three levels, bank and pointers off | 944 | 1,177 | 6,999.75 | 1,645 | 934 |
| Full three levels, flow pointers only | 935 | 1,225 | 6,935.625 | 1,643 | 925 |
| Full grandchild bank, pointers off | 928 | 1,301 | 6,880.625 | 1,679 | 918 |
| Full bank and arithmetic window | 927 | 1,413 | 6,879.5 | 1,677 | 918 |
| Full bank and flow window | **919** | 1,373 | 6,816.5 | 1,677 | 909 |
| Captured reference | **880** | | 6,541.25 | 1,724 | |

The 919 plan issues 275.25 more arithmetic equivalents and 47 fewer loads than the actual reference. At 880 cycles it exceeds arithmetic capacity by 216.5 equivalents and has 83 load slots of slack. Its issue floor is 909 before precedence and scratch.

The calibrated bank-and-pointer study previously held shallow and root prefixes fixed and left out bank arms that failed allocation. Measuring the high-coverage projection after removing the false scratch constraint distinguishes that search omission from the remaining missing operations.

Archived 950, 935 and 934 plans retain the same SSA, scheduled identities, cycles, engines, opcodes, peak and slot totals. The 950 physical stream is byte-identical. The 935 and 934 streams have new physical scratch addresses. The earlier studies' hashes document the earlier allocator.

The 919 plan passed strict upstream checks and symbolic machine-to-SSA replay on both headers. Ordered SSA equivalence proved the 919 plan against the matched 935 full-coverage pointer-only control on both layouts, for all output values and the memory frame outside indices.

## Near the full-coverage point

The best of 35 nearby configurations runs in **918 simulator cycles and 916 scheduled**. It increases the affine address quota from 28 to 32, using 1,389 peak live words, 6,808.5 arithmetic equivalents and 1,677 load slots. It replayed byte-identically through ordinary Stage 1, passed the strict frozen harness and both-layout machine replay, and was proved equivalent to the 919 plan for all output values and the outside-index frame on both layouts. The 908-cycle issue floor still exceeds 880, the public reference and intermediate milestone. The actual gap to 880 is 267.25 arithmetic equivalents and 47 fewer loads. Relative to issue capacity, the remaining arithmetic excess is 208.5 equivalents. [918 plan](stage1-reference-oracle-918-plan.json) · [Neighbor trials](stage1-reference-oracle-neighbors.json)

Affine caps 32, 48, 64 and omitted all apply to exactly 32 sites and produce 918 cycles. The final four sites add 12 round-14 flow selects and eliminate four multiply-adds each from rounds 12 and 13. The matcher requires an exclusive positive three-bit packet path. A wider cap does not cover the shared round-3 chain or the five-bit round-5 address. Reducing first-visit shallow coverage to 16–30 groups, reducing the full bank or pointer quotas, and combining lower bank and pointer quotas all failed to beat the full point.

## Reproduction

Use a local copy of the pinned builder. The study checks its SHA-256 and issue stream, then runs each accepted projected kernel on both layouts.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.capture_public_kernel "$PUBLIC_BUILDER" --out "$STUDY_DIR/reference.json"
uv run python -m scripts.study_reference_oracle "$PUBLIC_BUILDER" "$STUDY_DIR/reference.json" "$STUDY_DIR/projection" --neighbors
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/projection/full-bank-flow.kernel.json"
uv run python -m verification.kernel_dataflow \
  --kernel "$STUDY_DIR/projection/full-bank-flow.kernel.json" \
  --scheduler "$STUDY_DIR/projection/full-bank-flow.ssa.json"
```
