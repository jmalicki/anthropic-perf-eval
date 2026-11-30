# The public 880-cycle kernel

This page explains what the public 880-cycle kernel does and which parts of it we reproduce. It collects findings from our capture, lift and attribution studies. Every claim links to the study that measured it. Where those studies do not establish something, this page says so.

## Source and credit

The kernel is by **Sakauma**, from `github.com/Sakauma/my_original_performance_takehome`, pinned at commit [`cb2e0554`](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d), file `perf_takehome.py`. Our tools check that the file's SHA-256 is `c955068f8ea8c6180e4c55aea32549137228ec37364d04907370731d0431f710` (`REFERENCE_HASH` in `scripts/attribute_kernel_gap.py`). The same hash is recorded in [PUBLIC_KERNEL_RESCHEDULE.md](PUBLIC_KERNEL_RESCHEDULE.md#sources-and-credit).

None of its code is committed here. `scripts/capture_public_kernel.py` runs the builder once, in a sandbox, next to the unmodified upstream simulator, and keeps only the emitted instruction list. Source links below point at the pinned revision.

A fresh capture reproduces **880 cycles** and passes the strict frozen harness ([934-to-880-attribution.md](studies/934-to-880-attribution.md)).

## What it issues

These are the counts from the capture, over all issued slots ([934-to-880-attribution.md](studies/934-to-880-attribution.md#issued-work), [PUBLIC_KERNEL_RESCHEDULE.md](PUBLIC_KERNEL_RESCHEDULE.md)).

| ALU | VALU | Load | Store | Flow | Arithmetic equivalents |
|---:|---:|---:|---:|---:|---:|
| 10,418 | 5,239 | 1,724 | 1,591 | 843 | 6,541.25 |

One arithmetic equivalent is one VALU slot or eight ALU slots. The capacity floor of these ops is 874 cycles. On the lifted dependency graph, with encodings and addresses fixed, CP-SAT reaches 880 and proves it optimal ([PUBLIC_KERNEL_RESCHEDULE.md](PUBLIC_KERNEL_RESCHEDULE.md#what-this-means)). The kernel's speed therefore comes from what it emits, not from its schedule. It uses the store engine heavily: 1,591 store slots, against 47 to 1,087 in our kernels.

## Round by round

Rounds and groups are zero-based. A group is 8 lanes, and there are 32 groups. The table combines the [reference projection](studies/reference-oracle-projection.md#reference-and-compiler-choices) with the source reading in [BOUND_GAP_ANALYSIS.md §4.4](BOUND_GAP_ANALYSIS.md#44-what-the-880-kernel-does-public-source-read-not-run).

| Rounds | Tree levels | What the kernel does |
|---|---|---|
| 0–2, 11–13 | 0–2 | Cached levels. Selects with flow `vselect`. Round 0 XORs the raw input with the root. |
| 3–4, 14–15 | 3–4 | Three-word packets (a level-3 node and its two children). The producer round loads packets for all 32 groups. The consumer overlaps packet lanes in all 32 round-4 groups and in 24 round-15 groups. |
| 5–7 | 5–7 | Seven-word reversed records for all 32 groups. Round 6 uses 13 scratch selects and 19 fixed-bank reloads. In round 7 every group reloads its grandchild from one of four reused vector banks. |
| 8–10 | 8–10 | Eight-word vector windows read in place. The node is lane 6. One FMA per transition updates a physical pointer from the hash parity. |

### Packet layout

- Early in the kernel, the builder rewrites tree data into packets. These are XOR-adjusted by the deferred hash constant. The depth-3 packets go to absolute words 8–31 and the depth-5 packets to words 32–255. Both regions overwrite memory the kernel has already consumed ([934-to-880-attribution.md](studies/934-to-880-attribution.md#layout-and-memory-frame), [source](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L343-L384)).
- The sizes agree with the source reading of 8 packets of 3 words (24 words) and 32 packets of 7 words (224 words) ([BOUND_GAP_ANALYSIS.md §4.4](BOUND_GAP_ANALYSIS.md#44-what-the-880-kernel-does-public-source-read-not-run)).
- The lift finds 31 vector stores in cycles 31 to 59, read by 771 vector loads ([PUBLIC_KERNEL_RESCHEDULE.md](PUBLIC_KERNEL_RESCHEDULE.md#how-the-880-and-899-kernels-use-main-memory-mid-kernel)).
- One vector load returns a whole packet, so one load slot serves more than one level. The source reading counts 1,536 per-lane packet loads, including the deep windows ([BOUND_GAP_ANALYSIS.md §4.4](BOUND_GAP_ANALYSIS.md#44-what-the-880-kernel-does-public-source-read-not-run)).

### The shallow overlap consumer (rounds 4 and 15)

Each group has two parity streams. Each stream issues four eight-word loads at bases 2 words apart, so they overlap in a 14-word span. The next load overwrites the root (word 2) only after the root XOR has read it, because the machine commits writes at the end of the bundle. Two `vselect`s per group, with shifted vector operands, pick the children. Of the 448 nominal outputs, 446 follow this pattern. Round 15 group 30 takes a different scalar path for lanes 5 and 7. [shallow-overlap-consumer.md](studies/shallow-overlap-consumer.md) works through round 4 group 0 as an example.

### Stores

Two analyses split the 1,591 store slots in different ways. Their rows overlap, so do not add counts across them.

- **By memory pattern** (lift and alias analysis, `scripts/kernel_memory_use.py`, [PUBLIC_KERNEL_RESCHEDULE.md](PUBLIC_KERNEL_RESCHEDULE.md#how-the-880-and-899-kernels-use-main-memory-mid-kernel)):
  - 31 vector stores repack the tree.
  - 464 fixed-address and 976 bit-addressed scalar stores, read by 314 vector loads, select lanes through memory. A fixed store writes a candidate. A second store goes either to the same word or to a dead word, depending on the branch bit. Store order decides which candidate survives.
  - 76 stores, read by 13 vector loads, broadcast constants through memory.
  - 8 stores and one reload permute one group's lanes at the tail.
  - 32 vector stores write the outputs.
  - Treated as disjoint, these account for 1,587 slots. The remaining 4 are unclassified ([EXTRA_STORE_OPPORTUNITIES.md](EXTRA_STORE_OPPORTUNITIES.md#what-the-public-counts-establish)).
- **By source family** ([reference-oracle-projection.md](studies/reference-oracle-projection.md#reference-and-compiler-choices)):
  - Round-7 grandchild routing uses four store families, 1,024 scalar stores in total.
  - The round-6 bank routing of 19 groups uses 304.

The bank sinks are consumed header words. The bank addresses lie in the consumed index array ([934-to-880-attribution.md](studies/934-to-880-attribution.md#layout-and-memory-frame)).

### The deep pointer recurrence (rounds 7 to 10)

Our [deep-pointer study](studies/deep-pointer-chains.md#address-and-memory-proof) writes the pointer as `P = B + i - k`:

- `B` is the tree base.
- `i` is the heap index.
- `k` is the lane of the window that holds the node.
- `b` is the branch parity.

A child step gives `P' = 2*P + (k + 2 - B) - b`. With a fixed layout, `k = B - 1` gives `P = i + 1` and the single FMA `P' = 2*P + (1 - b)`.

The reference uses the fixed-layout form:

- It sets up its first deep pointer in round 7. The pointer derives from the round-5 packet address and later branch offsets.
- In rounds 8 to 10 each window read consumes lane 6.
- For the last two transitions, 64 FMAs carry the preceding pointer directly with the true hash parity. There is no separate index-to-address subtraction.

Sources: [934-to-880-attribution.md](studies/934-to-880-attribution.md#where-the-excess-arithmetic-occurs), [reference deep windows](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1278-L1324).

Our docs record the source docstring ("VLOAD pointer is 511-q8; the desired tree word is lane 6") and that a `vload` at the 1-based index leaves `tree[idx]` in lane 6 on our simulator ([BOUND_GAP_ANALYSIS.md §4.4](BOUND_GAP_ANALYSIS.md#44-what-the-880-kernel-does-public-source-read-not-run)). They do not derive the reference's constants line by line.

The source also computes the branch bit one op early. Z3 proves the identity. It saves latency, not ops ([BOUND_GAP_ANALYSIS.md §4.4](BOUND_GAP_ANALYSIS.md#44-what-the-880-kernel-does-public-source-read-not-run)).

## Frame and portability

The two programs make different assumptions about memory. Results below are at seed 123 ([934-to-880-attribution.md](studies/934-to-880-attribution.md#layout-and-memory-frame), [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md)).

| | Public 880 | Our 902 |
|---|---|---|
| Header layout | Frozen 7-word only. It faults on the local 8-word layout at bundle 68 (an out-of-range `vload` at address 46,220 in a 5,174-word image). | Both the 7-word and the 8-word layout, from one kernel |
| Header words | Writes 644 times. All 7 words change. | Untouched |
| Tree memory | 259 writes. 249 words change. | Untouched |
| Index array | Working memory (873 writes). Final indices are not produced. | Working memory for packet tables. Final indices are not produced (values-only). |
| Bank memory | Consumed header words and parts of the index array | Leased slices that are restored. In the 919 kernel, temporary bank writes to the values array come before the final output ([934-to-880-attribution.md](studies/934-to-880-attribution.md#updated-result-at-919-cycles)). |
| Values | All 256 correct | All 256 correct |
| Root and bases | Reads the root from lane 7 of the initial header load. Relies on the fixed frozen geometry. | Reads the bases from the header |

Both harnesses accept the reference's behaviour ([BOUND_GAP_ANALYSIS.md §6](BOUND_GAP_ANALYSIS.md#6-is-863-comparable-with-our-numbers)). Our compiler keeps a stricter contract: one kernel for both layouts, and no change to memory outside the index array.

## What we reproduce

| Reference mechanism | In our compiler | Evidence |
|---|---|---|
| The capture itself (880 cycles, strict harness) | Yes | [934-to-880-attribution.md](studies/934-to-880-attribution.md) |
| Its schedule, given its ops | CP-SAT reaches 880 and proves it optimal on the lifted graph | [PUBLIC_KERNEL_RESCHEDULE.md](PUBLIC_KERNEL_RESCHEDULE.md) |
| Cached selects at levels 0–2 | Yes | [reference-oracle-projection.md](studies/reference-oracle-projection.md) |
| Shallow packets for all 32 groups on both visits | Yes. We consume them by scratch assembly plus the pack-XOR rewrite, not by overlapping lanes. | same |
| Seven-word three-level packets for all 32 groups | Yes | same |
| Round-7 grandchild banks for all 32 groups | Yes, as restored banks | same, [packet-grandchild-bank.md](studies/packet-grandchild-bank.md) |
| Deep pointer windows from round 8 | Yes, portably. Lane 7, and a flow-selected addend plus an FMA per transition. | [deep-pointer-chains.md](studies/deep-pointer-chains.md) |
| Packet address carried across packet levels | Yes (906 and 902) | [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md) |
| Lane-6 window with the single true-parity FMA | Only as a layout-bound diagnostic (929, not portable) | [deep-pointer-chains.md](studies/deep-pointer-chains.md) |
| Overlapping shallow consumer | Not in a whole kernel. A standalone replay passes on both simulators. A local splice on 2026-11-30 (not in any PR) fit one round-15 group at 902 with no gain, and was proved infeasible for another. | [shallow-overlap-consumer.md](studies/shallow-overlap-consumer.md), [PROGRESS.md](PROGRESS.md#local-experiment-2026-11-30-no-pr-no-checked-in-artifact) |
| Round-6 split of 19 bank and 13 scratch groups | No. A full-width child bank on the 919 baseline regressed to 1,010. | [full-packet-bank-comparison.md](studies/full-packet-bank-comparison.md) |
| Broadcast and lane permutation through memory | No | [EXTRA_STORE_OPPORTUNITIES.md](EXTRA_STORE_OPPORTUNITIES.md) |
| Header words as conditional sinks; fixed-geometry relocation | No, by contract | above |

## Remaining gap

Against the reference, the 902 kernel issues about 149.5 more arithmetic equivalents (6,690.75 against 6,541.25; [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md#remaining-work-toward-880)). It issues 40 fewer loads (1,684 against 1,724) and 504 fewer stores (1,087 against 1,591). [PROGRESS.md](PROGRESS.md#what-stands-between-902-and-880) gives the capacity accounting at 880 cycles.

## What our documents do not establish

- How much of the arithmetic gap is due to portability and frame preservation, and how much to the rest of the representation. The 934 attribution states that its measurement does not isolate these ([934-to-880-attribution.md](studies/934-to-880-attribution.md#layout-and-memory-frame)).
- Whether bank words are reused dynamically, and how the 976 bit-addressed stores relate to the 843 flow slots. Both remain hypotheses ([EXTRA_STORE_OPPORTUNITIES.md](EXTRA_STORE_OPPORTUNITIES.md#what-the-public-counts-establish)).
- What the 863 to 866 leaderboard entries do beyond this kernel ([BOUND_GAP_ANALYSIS.md](BOUND_GAP_ANALYSIS.md)).

## Reproduce

Use a local copy of the pinned builder as `$PUBLIC_BUILDER`, and set `STUDY_DIR` to an output directory. `capture_public_kernel.py` does not check the builder's hash; `scripts/attribute_kernel_gap.py` (`REFERENCE_HASH`) and `scripts/study_reference_oracle.py` do.

```sh
uv run python -I scripts/capture_public_kernel.py "$PUBLIC_BUILDER" --out "$STUDY_DIR/880.kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/880.kernel.json"
```

The attribution against one of our kernels (`scripts/attribute_kernel_gap.py`) and the projection onto our compiler (`scripts/study_reference_oracle.py`) are run as described in [934-to-880-attribution.md](studies/934-to-880-attribution.md#reproduction) and [reference-oracle-projection.md](studies/reference-oracle-projection.md#reproduction).
