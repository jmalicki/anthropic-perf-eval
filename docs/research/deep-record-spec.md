# Deep region D5–D9: public record layouts, per-group vectors, first rungs

The 864 and 865 serve depths 3–8 from **4-word records**: `[child_r ^ C5, child_l ^ C5, self ^ C5, pointer]`. Each lane reads its record with its own VLOAD (8 words, so two records), and the pointer word names the next record two levels down. Our 895 serves D5–D7 from a **3-level packed record** (D5 node, both D6 children, four D7 grandchildren) and gathers D8, D9 and D10 from the raw tree. On the warm D5–D9 cone, one tracer on all four tapes gives the 895 **+512 arithmetic lanes against 864 at the same LOAD count (800)**. Those 512 are exactly two ops per group: a second address FMA at D5, and the extra SUB that the raw D8 address needs. Both D10-inclusive warm cones load 800 words. The recorded D5–D9 LOAD deficit is against the 860 woven budget, not against 864.

Labels: [M] measured on executed tapes, seeds 123 and 9241 unless stated; [I] my inference from the measured words.

## 1. Record layouts [M words, I roles]

`scripts/research/record_layout_trace.py` labels every loaded and stored word against the sampled input: raw tree node `T{d}.{k}`, encoded `E{d}.{k} = node ^ C5`, tree address `A{d}.{k}`, other address `@n`. The memory image is header 7, tree `[7, 2054)`, Indices `[2054, 2310)`, Values `[2310, 2566)`, with no extra room.

| Tape | D3/D4 | D5/D6 | D7/D8 | D9 | D10 |
|---|---|---|---|---|---|
| 864 | record `[E4.2k+1, E4.2k, E3.k, ptr]` in Values `[2338, 2558)`; per-lane VLOAD | record `[E6.2k+1, E6.2k, E5.k, ptr→D7 record]` in Values; per-lane VLOAD | record `[E8.2k+1, E8.2k, E7.k, ·]` written **into the tree area**; per-lane VLOAD | raw tree VLOAD per lane (250 of 256 lanes) | raw scalar LOAD (256) |
| 865 | same 4-word form, Values | same | same, tree area | raw VLOAD | raw scalar LOAD |
| 861 | same 4-word form, Values | same, plus an 8-word E6 bank | same, tree area | raw VLOAD | raw scalar LOAD |
| 895 | (shallow packets) | packed 7-word `[E5, E6, E6, E7, E7, E7, E7]` in Values; per-lane VLOAD (246 + 10) | D7: an 8-word E7 bank (32 VLOADs); D8: **raw tree VLOAD** (248) | raw VLOAD (253) | raw VLOAD (254) |

The 864's records are built in setup by VSTOREs at cycles 32–75 for D3/D5, and by D7-record stores into the tree. During the traversal it stores 8 scalar pointer words per group at D7, a bank that one VLOAD transposes into a lane vector. The 864 and 865 leave tree words dirty (`frame_dirty.tree` in `public_d5_d9_cone`), so their D7 records are a **graded-only** technique.

### Checked against the 864 author's research source

These notes come from txdywy/aopt `codex/stride4_family.py` and `research_sub864.py` at `c375ba9d`, relayed by the coordinator. Each item was checked against the lifted tape.

**Matches the tape [M]:**
- The record words are `(2n+2)^C5, (2n+1)^C5, n^C5, ptr`. The pointer is present in the D5 records only; it is the D7 anchor.
- The D7 records are two per 8-word block, stored over tree memory `[6, 518)`.
- The D7 address is `p7 = FMA(digit, 4, anchor)`. Lane 0 shows `FMA(0, 4, 102)`.
- The D5 address is `p5 = FMA(sel(b3, V1, V0), lazy4 | ~1, p3)`.
- The anchors pass through a bank: 8 scalar stores per group, then one VLOAD.

**The shipped tape uses the `shared` layout, not the stride-4 default [M]:**
- Constants are `V = (4, 16)`, `Y = (2310, 2430)` and `X = (-60, -40)`, so the D3/D5 image sits in the Values array. Lane 0's D5 base is `2370 + 16·(−2) = 2338`.
- The default layout instead puts the image at Indices `[2086, 2310)` with `V = (-4, 4)`.

**Source only, not yet checked on the tape [I]:**
- The D9 address `p9 = k − p7` with `k = 1028 − 2·b7 + parity`.
- The D10 address `p10 = 2·p9 + parity`, read through word 6 of a per-lane VLOAD.

## 2. Per-group resource vectors, warm cone [M]

`scripts/research/public_d5_d9_cone.py` builds each group's warm cone. Depth d is the issues its round-d hash heads need that earlier depths and the stops (R4 egress, setup, records already in memory) do not pay. All four tapes were run through the same tool, seed 123, mean over 32 groups. Arithmetic lanes are ALU + 8 × VALU.

| Per group | 895 | 864 | 865 | 861 |
|---|---|---|---|---|
| D5 | 8 VLOAD, **2 FMA**, 8 ALU XOR, 1 VSELECT — 24 lanes | 8 VLOAD, 1 FMA, 8 XOR, 1 VSELECT — 16 | same as 864 | same as 864 |
| D6 | AND, 8 XOR, 1 VSELECT — 16 | AND, 8 XOR, 2 VSELECT — 16 | `%`, 8 XOR, 2 VSELECT — 16 | 6 ALU AND, 4+4 stores, 1 VLOAD — 13.7 |
| D7 | 1 VLOAD (bank), 8 STORE, AND, vector XOR, 2 VSELECT — 14.5 | 9 VLOAD, 8 STORE, AND, FMA, 8 XOR, 2 VSELECT — 24 | as 864 — 24 | 9 VLOAD, 8 stores, 8 XOR — 12.1 |
| D8 | 8 VLOAD, AND, **FMA + SUB**, 8 XOR, 3 VSELECT — 33.5 | AND, 8 XOR, 2 VSELECT — 16 | as 864 — 16 | 16 |
| D9 | 8 VLOAD, AND, FMA, 8 XOR, 1 VSELECT — 24 | 8 VLOAD, 8 ALU AND, 8 ALU SUB, 8 XOR, 3 VSELECT — 24 | 24 | 24 |
| **D5–D9 + D10 starts, whole** | ALU 1,504, VALU 324, LOAD 800, STORE 256, FLOW 317, **4,096 lanes** | 1,880 / 213 / 800 / 256 / 319, **3,584** | 1,544 / 255 / 801 / 261 / 319, **3,584** | 1,514 / 202 / 832 / 512 / 279, **3,130** |
| Charged (setup candidates included) | 4,489 lanes, LOAD 837, STORE 284 | 4,012, LOAD 868, STORE 381 | 4,042, 862, 354 | 3,638, 898, 635 |

Against 864 the 895 spends 8 more lanes per group at D5 (two FMAs instead of one) and 8 more at D7+D8 (FMA + SUB instead of one FMA). That is +16 lanes per group, +512 in total. Lane-0 operands, from `scripts/research/deep_cone_ops.py --values`:

- **864 D5**: `p5 = FMA(sel(b3, 16, 4), lazy4 | ~1, base)`. The stride is chosen by the D3 bit, and the signed offset `-(1+b4)` comes from the lazy D4 word. This is the bilinear two-bit step that #244 proves (R29).
- **895 D5**: `FMA(2296, 0xaaaaaab4, sel(·))`, then `FMA(bit, −7, ·)`. A modular-inverse rescale into the packed layout, then a one-bit step.
- **864 D7**: `p7 = FMA(b6, 4, ptr7)`, with `ptr7` read from word 3 of the lane's D5 record. D8 needs no address arithmetic: it selects from the same D7 record.
- **895 D8**: `FMA(·, 0xb6db6db8, ·)` and `SUB` give the raw tree address of the D8 node, because the packed record carries no D8 children and no pointer.

The raw D8 gather is also why the 895 restores C5 at the end of round 7: 256 lanes, which the 864 pays as 256 D8 encodes instead ([hash-tail-fold](hash-tail-fold.md)).

## 3. First rungs (one group = latency) [M executed; bounds per fixed op graph]

`scripts/research/deep_cone_rung.py` lifts the warm cone of groups `[0, G)` out of a tape. Live-ins are the scratch and memory values each lifted op read in the full run. It schedules the fragment with CP-SAT (1 worker, ≤ 10 s) over exact per-word scratch edges and memory edges between ops whose words overlap on a sampled seed. It executes the result on the frozen simulator and requires every op to write exactly what it wrote in the full run, on both seeds. "Foreign" issues are a neighbouring group's writers that the fragment must include because their values cannot be live-ins, for example overlapped VLOAD windows.

| Window, G = 1 | 895 | 864 | 865 | 861 |
|---|---:|---:|---:|---:|
| D5→D7 cycles (OPTIMAL = bound) | 17 | 16 | **15** | 20 (2 foreign) |
| D7→D9 cycles | **20** (8 foreign ALU) | 23 (11 foreign) | 24 (4 foreign) | 55 (137 foreign; not comparable) |

Verdicts:
- **D5→D7: native LOSES by 1 to 864 and by 2 to 865.** The 895's D5 address takes two dependent FMAs where the public kernels take one, which is one level on the latency chain.
- **D7→D9: native BEATS 864 by 3 and 865 by 4** at one group. Its D7 bank feeds a vector XOR directly.

For G = 4, every tape's fixed scratch allocation serializes groups that share VLOAD windows, and the foreign issues grow to 24–243. Those numbers (895 46 / 67, 864 63 / 71, 865 56 / 57) are not a fair capacity comparison yet. A capacity rung needs a lowering with free allocation, which is next.

## 3a. Hand-written native D5→D7 fragment on 4-word records [M]

`scripts/research/record_fragment.py` uses only ops our compiler already emits (per-lane VLOADs into two overlapped 2-word-stride streams, as the native demanded-select allocator places them; ALU XORs; VSELECTs over shifted views; a scalar-store bank). It runs on the shared table above, with the D7 records at the D5 records' pointers. The interface is the same as the lifted public cones: live-in R4 egress and lazy round-5/6 hash words. Every round-5/6/7 mixed word of every lane is checked against the frozen reference traversal (seeds 123 and 9241). Scratch is not reused across groups (free allocation).

| Groups | Digit `2·b5 + b6` as | Cycles | Bound | Arithmetic lanes | ALU / VALU / LOAD / STORE / FLOW | Scratch words |
|---:|---|---:|---|---:|---|---:|
| 1 | one FMA | **14** | 14, CP-SAT OPTIMAL | 64 | 24 / 5 / 17 / 8 / 3 | 282 |
| 1 | two VSELECTs (864 form) | **15** | 15, OPTIMAL | 56 | 24 / 4 / 17 / 8 / 5 | 290 |
| 2 | either | 20 | 20, OPTIMAL | 128 / 112 | | ~520 |
| 4 | either | 37 | **37**, load bound | 256 / 224 | | ~1,000 |
| 8 | either | 71 | **71**, load bound | 512 / 448 | | ~1,950 (relaxed: more than 1,536) |

With the per-group temporaries (addresses, bits, the four VLOAD streams, the selects) reused across `--slots` blocks, and only the interface words kept per group, **G = 8 fits the real 1,536-word scratch**. The exact WAR/WAW edges order the groups that share a block.

| G = 8, two-VSELECT digit | Temporary blocks | Cycles | Scratch words |
|---|---:|---:|---:|
| | 1 | 72 | 921 |
| | 2 | **71** (the load bound) | 1,081 |
| | 4 | 71 | 1,401 |
| | one per group (no reuse) | 71 | 2,041 (relaxed) |

Without reuse, free allocation stops fitting 1,536 words at G = 6.

The load bound: every record VLOAD waits for the VSELECT and the FMA of its address (2 cycles), the last one feeds an XOR (1 cycle), and 17 loads per group go through 2 LOAD slots, so cycles ≥ `ceil(17·G / 2) + 3`. The 864's own D5→D7 also loads 17 per group, so the same bound applies to it.

**Verdict: native on 4-word records MATCHES or BEATS the public slices.** At one group it takes 14 cycles against 16 for the 864 and 15 for the 865 (15 in the 864's own digit form). Loaded, it sits on the LOAD bound. The 864 and 865 lifted G = 4 cones (63 and 56 cycles) are slower than that bound, because of their fixed allocations, and are not a fair comparison.

## 4. Memory for the records [M sizes, I pricing]

Disposable space is 256 Indices words, plus 256 Values words until the final stores. Records are 4 words per node:
- D3: 8 nodes, 32 words.
- D5: 32 nodes, 128 words.
- D7: 128 nodes, **512 words**.

- **Graded-only (864, 865, 861):** D3 and D5 records go in Values, D7 records overwrite the tree. Setup stores and loads are in the "charged" row of section 2.
- **Frame-safe:** the D7 records do not fit in the 512 disposable words alongside D3 and D5. Restoring the tree in place costs 62–64 width-8 stores, plus a source for the original words ([cut-frame-effects](cut-frame-effects.md)).
- A frame-safe alternative that keeps today's raw D8 gather pays the +256 address lanes at D8. Under the graded contract the 864 form removes them. **Whether native kernels may use graded-only memory is the open question with the user.**

### Disposable-span occupancy and placement variants

`scripts/research/span_occupancy.py` counts a word of Indices + Values (`[2054, 2566)`, 512 words) as occupied from the write of a version (or tick 0 for input) to its last read. Union over seeds 123 and 9241, 60-cycle windows, middle of the kernel:

| Tape | Indices occupied | Values occupied | Free |
|---|---:|---:|---:|
| 895 (its D5 packets and banks live in Indices) | 253 | 27–32 | 230 |
| 864 (D3/D5 table in Values, an 8-word bank in Indices) | 8 | 200–208 | 296 |

Both kernels interleave rounds across groups (in the 895, round 7 runs from about cycle 100 to about 800), so a D7 table must stay live through most of the kernel. A shared **memory-lease view** of the span is the right Stage 1 object: each table, bank, route lease or staged constant claims words over a time window, and Stage 1 packs them. I agree with making it one object.

| D7 placement | Contract (`MemoryContract`, #262) | Fits? | Extra cost [M from the 864 tape where stated, else B] |
|---|---|---|---|
| (a) Indices + Values | `frame-preserving` (Indices `may-overwrite` under values-only) | **No.** At least 384 words are needed (128 records × 3 used words); the 864-style span has 296 free. A partial table cannot be selected per group, because a lane's D5 node depends on its data; it would need both address paths per lane. | Not priced as a win. |
| (b) Over the tree, then restored (**not worth building** unless (c) pays enough to matter under the frame-preserving headline) | `frame-preserving` (a borrow that restores every word) | Yes | [B] The 864's setup (below), plus rebuilding tree `[7, 519)` in heap order from the records: 384 `^C5` lanes, 120 more from the D3/D5 table, the 7 cached top nodes, and up to 512 scalar STOREs, since record order is not heap order. That is at least 64 width-8 STOREs only if the words are reshuffled in scratch first. |
| (c) Over the tree, no restore | `graded`, or `frame-preserving,tree=may-overwrite`; guarded by `may_write("tree")` | Yes | [M, 864 tape, charged minus warm cone] +412 ALU lanes, +2 VALU, +68 LOAD, +125 STORE, +11 FLOW of setup. The 895 already pays for encoding levels 0–7 (255 words); the 864 also encodes depth 8 (+256 lanes, [hash-tail-fold](hash-tail-fold.md)). |

### Who holds the span (`span_occupancy.py --tenants`) [M]

Live versions are grouped by the class of the stored word, over seeds 123 and 9241.

| Tape | Region | Tenant (stored word class) | Words | Live window (cycles) |
|---|---|---|---:|---|
| 895 | Indices | packed D5–D7 packets (E5 32, E6 64, E7 128) | 224 | 40–744 |
| 895 | Indices | D3/D4 shallow packets for R3/R14 (E3 8, E4 16) | 24 | 47–872 |
| 895 | Values | input values | 256 | 0–149 |
| 895 | Values | R7 grandchild bank (E7) | 32 | 78–778 |
| 864 | Values | D3/D5 records (E3–E6, pointers) | ~200 | 32–842 |
| 864 | Indices | anchor and D9/D10 banks (pointers, 8 words each) | 8–16 at a time | 34–741 |

Moving the 895 to 4-word records in Values (the 864 layout) frees the 224 Indices words of the packed D5–D7 table for most of the kernel. The 24 shallow-packet words and the R7 bank would need their own leases. Those freed words are what W8's route leases and NW-B's staged constants could use.

### Memory-lease view (design note for Stage 1)

A lease is `(tenant, region, words, [first write, last read], contract requirement)`. Examples:
- a record table;
- a bank (anchor, R7 grandchild, child arms);
- a route lease (W8);
- staged constants (NW-B);
- the input values until their last load;
- the final Values stores, from their store to the end.

Stage 1 chooses tenants per group and round, so it should pack leases over the span the way it packs issue slots. The constraints:
1. Two leases may share a word only if their windows are disjoint.
2. A lease on `tree` or `header` requires `contract.may_write(region)`, or a paired restore lease that ends with the original words.
3. A lease's window is set by the rounds of the groups that use it, so with wavefront scheduling it spans most of the kernel. A finer per-group window (a bank reused by groups that never overlap in time) is a second-order refinement.

`span_occupancy.py` is the reader. It measures the leases of an executed tape, so a Stage 1 proposal can be checked against what the schedule actually did.

## 5. LOAD reconciliation [M]

Warm cone loads per group are 25 in the 895, 864 and 865: 8 + 0 + 9 + 0 + 8 for 864, and 8 + 0 + 1 + 8 + 8 for 895. The 861 loads 26. Charged loads: 895 837, 864 868, 865 862, 861 898. So the 895 does not load more than the public kernels in this region. The closeout's 26 literal / 17–19 optimistic LOAD deficit is measured against the 860 woven budget of a composed donor cut, not against 864.

## 5a. Can our packed records take the one-FMA D5 address? [M, CP-SAT]

`scripts/research/bilinear_layout_search.py` asks for 8 parents and their 32 D5 children, with the children at `p − s0, p − 2·s0, p − s1, p − 2·s1` for one shared stride pair, all pairwise disjoint in a region of R words. It enumerates every admissible `(s0, s1)` with `|s| ≤ 128`, which covers all strides that fit 256 words, and solves each pair (1 worker, ≤ 1 s each).

| Child width (parent width) | Region | Result |
|---|---:|---|
| 4 (864 records, parents 4 wide in the region) | 256 | 1,738 feasible stride pairs out of 3,469 tried with `|s| ≤ 24`, 49 unknown |
| **7 (our packed D5–D7 record), parents 3 wide or elsewhere** | **256** | **INFEASIBLE for every pair** (26,764 pairs) |
| 7, parents 3 wide | 512 (Indices + Values, contiguous) | 2,251 feasible out of 2,604 tried with `|s| ≤ 48` |

So piece 1 is **not independent of the layout**. Our 7-word packed D5 table cannot carry the bilinear address inside the 256-word Values array. It needs one of two things:
- the contiguous 512-word Indices + Values span, which must not hold any other live table while the D5 records are in use;
- the 864's 4-word records, which split D7 off into its own table (pieces 2 and 3).

## 5b. Records across parents (R34) [proved]

R33 covers the four records of one parent. Records of different parents must also stay apart, which depends on the table. `R34-bilinear-table-non-overlap` in `verification/rewrites.py` takes the lifted 864 shared table (`X = (−60, −40)`, `Y = (2310, 2430)`, `V = (4, 16)`, width 4: 8 D3 and 32 D5 records). Z3 shows the records are pairwise disjoint for every table base (UNSAT). With the base at 0, as in the tape, they span `[2318, 2554)` and the D3 starts are `2350, 2370, 2390, 2430, 2470, 2490, 2510, 2550`, matching the trace. The guard `R34-bilinear-table-needs-spacing` (D5 strides `(4, 8)`) finds a collision (SAT). A native table emitted by the compiler gets the same check with its own constants.

## 5c. Memory contract

Writes are governed by the user's memory contract (#262, `solver.memory_contract.MemoryContract`). The in-tree D7 records of pieces 2 and 3 are legal only where `contract.may_write("tree")` holds: the `graded` contract, or `frame-preserving,tree=may-overwrite`. The emitter must guard them with that call, not with a flag of its own. Under the default `frame-preserving` contract the alternative is either D7 records outside the tree, or a borrow that restores every tree word it overwrites. The two variants are priced and reported separately.

## 5d. Piece 1 next to the native D3 table [M, CP-SAT]

The native D3 table is heap-ordered and addressed by the mirrored index: `FMA(n3, stride, base)`. Can it stay that way while the D5 records follow it bilinearly? `bilinear_layout_search.py --parent-stride S` fixes the 8 parents at `P + S·k`:

| D3 stride (record width) | D5 width | Region | Result |
|---|---|---:|---|
| 3 (today's 3-word shallow packets) | 4 | 256 | **INFEASIBLE for every pair** (6,637 pairs, `\|s\| ≤ 64`). Neighbouring parents' children are 3 words apart, less than a 4-word record. |
| 4 (one pad or pointer word per D3 record) | 4 | 256 | **953 feasible pairs**, e.g. `s0 = −64, s1 = 32`: D3 records at `P..P+32`, D5 children at `P−64, P−32, P+64, P+128` relative to each parent. |

So piece 1 does not need the 864's bilinear D3 address. It needs the D3 table at a 4-word stride (one extra word per record, 8 words in total), with the D5 table placed relative to it in the same 256-word region. `p3` is then the D3 record address the native D3 access already computes (`ctx.packet_address[g]`).

**Implementation plan (piece 1), in `scheduler_rs/src/kernel_builder/`:**
1. `packet_setup.rs`: add `RecordLookup::Bilinear { parent_depth, strides: [i64; 2] }` to `PacketRecord`. The D5 table stride is 4: `[child_l, child_r, self]` plus the anchor field, using the existing fields and anchor. Placement: `start(node) = start(parent) − s_{b_{d−2}} · (2 − b_{d−1})`, not `offset + stride·n`. `check_packet_records` validates that the parent table has stride ≥ 4, that the strides satisfy R33 (all six differences ≥ 4), and that every one of the 40 records lands inside the declared region, pairwise disjoint (the emitted-table instance of R34).
2. Setup stores: the D5 records are no longer contiguous in heap order. Build each 8-aligned block of the image in scratch (two records per block, as the 864 does) and VSTORE it. Per-block `MemLocation`s replace the single `Range` of `read_location`, so alias analysis stays exact.
3. `ssa_emit.rs`, D5 access: when the group's D5 record lookup is `Bilinear`, `addr = FMA(select_2way(b_{d−2}, s1, s0), o_{d−1}, packet_address[g])`. Here `o = lazy | ~1` (R31): `emit_branch_bit` gains a signed form for round d−1, emitted where the 0/1 bit has no other reader. Everything after the address (`emit_packet_parent`, demanded packet selects, anchors) is unchanged.
4. Plan and Stage 1: a `packet_records[].lookup = {"bilinear": {...}}` entry is a choice per record depth and group (`users`), next to `mirrored` and `anchor`. The packed 7-word table stays available, and Stage 1 picks.
5. Pieces 2 and 3 reuse the existing anchor and `tree_lease` machinery for D7. The in-tree D7 table is legal only where `spec.memory_contract.may_write(memory_contract::benchmark::TREE)` holds (the Rust API from #263, `kernel_builder::memory_contract`; `may_borrow(TREE)` covers the restored-borrow variant (b)); otherwise the existing restore path or `ContractViolation` applies. Under `frame-preserving`, `ComputeDependenciesPass` accepts tree stores only as a recognised borrow: the location is constant, every aliasing store has exactly that location, and the stores leave the entry value. A restore stores a value VLOADed from the same block before its first overwrite. Variant (b) passes that check; variant (c) is unreachable without the permission.
6. Tests: the Rust placement against `scripts/research/record_fragment.py` (same table, same addresses); kernel dataflow replay; values on both headers; a 4-round build with the bilinear D5 against the packed one.

## 6. Compiler spec, separable pieces (site choice left to Stage 1)

1. **D5 bilinear address.** The proofs are R29 (the four starts are distinct), R31 (the signed offset) and R33 (records of width w within one parent do not overlap), all in #244. R34 (here) checks that records of different parents do not overlap on the emitted table. Replace the two-FMA D5 address with `FMA(sel(b3, s1, s0), lazy4 | ~1, p3)`. Saves 8 lanes and 1 chain level per group; expected to close the D5→D7 rung. It needs a table placed by section 5a: either 7-word records across the 512-word Indices+Values span, or 4-word records.
2. **D5 record pointer to D7.** Add a pointer word to the D5 record and compute `p7 = FMA(b6, 4, ptr7)`. This needs the D5 table to become the 4-word form `[c_r, c_l, self, ptr]` instead of the packed 7-word one. That is a layout choice, priced by the D7 rung.
3. **D7 records carrying D8 children.** Needs memory for 512 words: graded-only in the tree area, or a frame repair. It removes the raw D8 address (+8 lanes per group) and the round-7 C5 restore (+8 lanes per group, offset by 8 encodes per group in setup).
4. The D9 and D10 raw paths stay as they are; the lane counts already match.

Each piece is a Stage 1 choice per group. With 4-word records, piece 1 depends on pieces 2 and 3. With 7-word records it needs the 512-word span instead.

## Reproduce

```sh
uv run python -m scripts.research.record_layout_trace artifacts/public-kernels/864.kernel.json --depths 5-10
uv run python -m scripts.research.public_d5_d9_cone artifacts/public-kernels/864.kernel.json --score 864 --group-costs --seeds 123
uv run python -m scripts.research.deep_cone_ops artifacts/public-kernels/864.kernel.json --cycles 864 --slots --values
uv run python -m scripts.research.deep_cone_rung artifacts/public-kernels/864.kernel.json --cycles 864 --window 5-7 --groups 1
uv run python -m scripts.research.deep_cone_rung NATIVE_895.kernel.json --cycles 895 --window 5-7 --groups 1
```

Public tapes: [public-kernels README](public-kernels/README.md). The native tape is the graded 895, kernel SHA-256 `44c955eca6bc…` (`scripts/verify_address_execution_contracts.py`).
