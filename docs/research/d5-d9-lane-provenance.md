# Packet field copies in the native D5–D9 cone

The pinned four-pointer lowering spends **1,536 arithmetic lanes on neutral copies of packet fields**. It transposes four D7 pointers after each D5 load and two D8 child words after each D7 load. The public 861 pays zero arithmetic lanes for those transfers. A standalone eight-lane witness replaces both sets of copies for **8 arithmetic lanes per group plus 24 shared setup lanes**. Across 32 groups that is 1,256 lanes of net credit, with the existing D6 sibling XORs left in the bill. The projected 3,917-lane cone leaves three lanes under the 3,920-lane woven seven-word budget when the D10 handoff is granted.

## Matching cuts

The native witness is the optimized direct `tree-120-tail-four-carry` build at `e912fdbb0f8bb4e3e4fd53f5af45c680547667c7`. Its normalized instruction SHA-256 is `a2dafe685aac9375ad7bbeef3dea19a38e805c0ea48afe1f9b99ae7940694a2e`. The captured SSA SHA-256 is `935a60ec47d4cdd347484774c013d4d2fb4989daf923486475e8129ac49f307c`. The public image is the pinned 861 at `e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4`. Both passed the strict frozen suite.

For seeds 1, 123 and 9241 the two programs pass identical 1,280 prehash words into the actual D5–D9 heads and load the same 256 D10 tree words. To compare D10 addresses, add the actual loaded lane and subtract the tree base. The native uses offset 7 of its VLOAD on both headers. The public uses scalar LOAD at offset 0 on the frozen header. The native slot/SSA join also verifies the prehash values, normalized D10 addresses, final Values and protected frame on both headers for seeds 123 and 9241.

| Charged arithmetic lanes | D5–D9 prehash | With D10 normalized starts |
|---|---:|---:|
| Native, published tag-restricted charge with outside setup granted | 5,173 | 5,702 with the tagged D10 producers, parity and 17 tagged setup lanes |
| Native, common warm graph rules with both select data arms | 5,376 | 5,888 |
| Public, warm actual path and selected data arms | 2,618–2,623 | 3,130–3,135 |
| Public, warm actual PC path with both select data arms and full vector width | 2,686–2,691 | 3,198–3,203 |

The D10 address extension is exactly 512 lanes under the observed warm cuts. Native tagged work adds 17 D10 setup lanes independent of initial Values. The tag-restricted charge grants earlier tagged inputs and keeps setup tagged to D5–D9. The common warm walk grants pre-D5 carriers, recognized hash live-outs and work independent of initial Values. The public single-arm charge uses the realized memory versions and charges every lane of each touched arithmetic slot in these runs. Its two-arm sensitivity still grants the realized PC and memory versions. The native 5,173 is the conservative comparison against the 3,920 budget. [Existing slot budget and capture context](d5-d9-slot-budget.md)

## Arithmetic ownership

Each physical ALU word or VALU lane has one owner. The trace walks actual pre-bundle scratch and memory versions and carries the consumer item, depth and operand role through every edge. The table assigns shared lanes to the earliest consuming depth. Native producer depths and the footprint of each distinct physical FLOW slot appear in the receipt. A parity signature is tied to the previous hash of the consuming item. The pre-D5 index is imported. In the paid cones the live recurrence produces addresses directly. D10 combines a parity lane and an address FMA per item.

The public column gives the range across the three seeds. Its D6 and D7 minima and maxima need not come from the same run.

| Earliest consumer | Native arithmetic family | Warm public arithmetic family |
|---|---|---|
| D5 | 256 address FMA, 16 broadcast, 256 node XOR | 256 address FMA, 256 node XOR |
| D6 | 256 parity, 256 node XOR, 256 sibling XOR | 182–199 parity, 256 node XOR |
| D7 | 256 parity, 1,024 pointer copies, 256 node XOR | 119–132 parity, 256 node XOR |
| D8 | 256 parity, 512 child copies, 256 node XOR | 256 parity, 256 node XOR |
| D9 | 256 parity, 517 address, 32 broadcast, 256 C5 adapter, 256 node XOR | 256 parity, 256 address, 256 node XOR |
| D10 starts, separately | 256 parity, 256 FMA | 256 parity, 256 FMA |

At seed 123 the 2,555-lane prehash difference consists of 1,536 neutral moves, 256 sibling XORs, 256 C5 XORs, 198 parity lanes, 261 address lanes and 48 broadcasts. The 1,280 incoming node XORs match in both bills. Relocating the D6 sibling XORs or the C5 boundary earns zero credit in the witness below.

- **D5 to D7.** Native `+ 0` moves one word from each of VLOAD offsets 4–7 for every item into four contiguous pointer rails. Three VSELECTs per group choose the pointer. For all 256 public items, the D7 VLOAD start reaches a bank VLOAD whose memory producer is a store of a word from that item's D5 packet. There are 128 wide-store and 128 scalar-store producers. The bank/address selection shares some FLOW with D6, and the earliest-consumer accounting assigns 51–55 VSELECTs to D7.
- **D7 to D8.** Native `+ 0` moves both words at VLOAD offsets 6 and 7 into two contiguous child rails. One VSELECT takes the selected child per group. In the public trace each D8 selector reads both words directly at offsets 0 and 1 of the same D7 VLOAD. There are two VSELECTs per group, each owning four logical lanes, followed by the 256 common XORs.

## Eight-lane reproduction and target

Each D5 row supplies its parent, both D6 children and two half-anchors. The anchors point at the right-hand D7 descendant of each half of the four-row interval. The D5 bit chooses a half-anchor. A single FMA subtracts three times the D6 left bit. Since D7 rows are three words apart across the tree/Indices seam, this yields the exact D7 start used by the four-pointer witness. Shrinking from seven words to five reserves space inside the same D5 table footprint for a 19-word temporary bank.

The bank accepts adjacent source pairs. Each even item writes its row to a selected start that aligns its chosen word with the output lane. The four ordered wide stores preserve earlier even targets. Four default odd writes and four conditional odd overwrites fill the remaining lanes. A single VLOAD returns the eight selected words. One paired scalar overwrite goes either to its output home or one of four distinct sinks. A separate test covers all 256 masks and compares every committed memory word.

There are two ways to handle D8 with the same arithmetic target. Using the bank again preserves the native D7 start and row order. The scratch alternative puts D8 children at offsets 0 and 1 and the D7 parent at offset 2. Within each of two four-item streams, successive VLOADs land two scratch words apart. The parent XOR reads pre-bundle scratch while the next VLOAD overwrites its old location. Two VSELECTs read shifted views of the surviving child pairs. Even and odd predicate views share the original contiguous parity vector, so D9 keeps that input. By itself this change saves 16 arithmetic lanes per eight items and adds one FLOW issue, with the same LOAD and STORE counts. The demanded-select allocator contract in `84ed8ecb` already expresses the relative scratch offsets, a positive WAW separation and a zero-lag WAR edge for the parent read.

The scratch variant moves each physical D7 read start forward five words. On the tree-first split lease, the tree-relative read union changes from `[1922,2047)` to `[1927,2047)` and the Indices-relative read union from `[0,264)` to `[0,269)`. The 120 staged and restored tree words stay at `[1927,2047)`. The last five read words belong to the neighboring D3 table and must be in the memory footprint even though the selector consumes none of them. The D9 affine multiplier remains `0xaaaaaaac`. Forward reading changes the D9 affine bias by `0xaaaaaaa4` modulo `2^32`, the term from subtracting five times the multiplier. The four-pointer anchor builder takes the D7 read prefix from the target descriptor, and the carry builder at `e912fdbb` uses the same descriptor's actual start offset. The witness verifies the same D9 and D10 raw window starts after the rebase for all continuations of all 128 D7 positions on both headers.

| Replacement work per eight-item group | Native direct | Two bank transfers | Bank then scratch overlap |
|---|---:|---:|---:|
| ALU slots | 56 | 8 | 16 |
| VALU slots | 1 | 2 | 1 |
| Pooled arithmetic including the common D7 and D8 XORs | 64 | 24 | 24 |
| LOAD / STORE / FLOW slots | 8 / 0 / 4 | 10 / 24 / 2 | 9 / 12 / 3 |

The two common incoming XORs cost 16 lanes per group. The direct route's remaining 48 lanes are all copies. The replacements each spend eight lanes on the D7 pointer FMA. Dedicated shared setup spends 16 scalar address additions, one eight-lane stride broadcast and 17 constant LOADs. Across 32 groups the two-bank delta is **−1,256 arithmetic, +81 LOAD, +768 STORE, −64 FLOW**. The scratch-overlap delta is **−1,256 arithmetic, +49 LOAD, +384 STORE, −32 FLOW**. The arithmetic credit for this construction is **1,256 with dedicated shared setup, or 1,280 if those 24 shared lanes are already available**. Dropping all 1,536 copies with zero replacement would be the gross credit ceiling for this region.

The scratch-overlap projection against the tagged native cone is 1,661 ALU, 282 VALU, 820 LOAD, 384 STORE and 162 FLOW before any binding changes. The woven seven-word budget has 1,728 ALU and 274 VALU slots. Closing that projection requires shifting eight vector issues to scalar lanes at the same arithmetic cost. At **eight new recurring arithmetic lanes per group**, the pooled target leaves **at most 27 shared lanes total**. The warm 512-lane D10 handoff would bring the 3,917 projection to 4,429. Charging its 17 tagged setup lanes would bring it to 4,446. Full integration still needs the compact table setup, memory ownership through final Values stores, scratch lifetimes, binding and a schedule. The old D5 table already occupied the proposed bank range. The micro witness reserves the 19 words and checks every outside word. Its bank uses a single group at a time.

The composed test runs 256 cases per ABI and variant, covering every D7 window and all eight D5/D6/D7 bit combinations at every item position. It compares D7 starts against the binary heap child relation and checks the D7 and D8 hash-input words after cancellation of C5.

## Reproduce locally

In a separate detached worktree of this same repository at `e912fdbb`, build the extension and regenerate the direct candidate. The optimized flag is required to reproduce 5,173 lanes.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.research.tree_packet_lease "$OUT/native" --one-bank --optimized
```

Run the analysis and standalone micro witness from this worktree. Use the existing local cache or the [pinned offline archive procedure](public-kernels/README.md) for the 861 input.

```sh
uv run python -m scripts.research.d5_d9_lane_provenance "$PUBLIC_861" \
  --native "$OUT/native/tree-120-tail-four-carry" > "$OUT/provenance.json"
uv run python -m scripts.research.d7_pointer_d8_child_bank > "$OUT/micro.json"
uv run pytest -q tests/test_ssa_slot_cut.py tests/test_public_861_child_slice.py
```

The reports contain counts, fingerprints and replay summaries. The micro witness builds its instructions in memory from the row specification.
