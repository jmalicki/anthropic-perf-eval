# Where the 895's extra arithmetic lanes go, compared with the public 880, 864, 865 and 861

Our graded 895 executes 53,270 arithmetic lanes (one per ALU slot, eight per VALU slot). The public kernels execute 52,330 (880), 51,704 (865), 51,665 (864) and 51,499 (861) ([executed resources](public-reference-calendars.md#executed-resources)). This note assigns **every** executed lane of all five programs to exactly one semantic role, using one rule set for all of them. The role totals add up to those five numbers exactly. The differences are therefore a complete partition of the gaps: 940 lanes to 880, 1,605 to 864 and 1,771 to 861.

These are counts of executed work on two sampled frozen inputs (seeds 123 and 9241). They are not lower bounds, and they say nothing directly about cycles. Some of the extra lanes sit in cycles that are partly idle (see [caveats](#caveats)).

## Summary

| Role | 895 − 880 | 895 − 864 | 895 − 861 | What the public kernels do instead |
|---|---:|---:|---:|---|
| Dual child-arm XOR before a select (R4, R6, R15) | +631 | **+768** | +756 | They select first and XOR once |
| Gather and packet address arithmetic | +56 | **+528** | +800 | A bilinear d3→d5 step costs one FMA (we use two). The d7 address comes from a d5 anchor field and d8 is read from the d7 packet (we spend an FMA and a subtract at R8) |
| Vector constants: broadcasts and setup arithmetic | +242 | **+286** | +185 | Address arms come from loaded record words, not broadcasts. Bank store addresses are few. Cached-level vectors are built with partial ALU copies plus flow |
| C5 repair minus tree pre-adjustment | +9 | **+23** | +26 | Not a saving: 864/861 drop the R8 C5 repair but XOR-adjust all 256 depth-8 tree words instead |
| Alternate hash, node-XOR and parity expressions | +2 | 0 | +4 | — |
| Dead lanes (861 only) | 0 | 0 | −15 | — |
| **Total** | **+940** | **+1,605** | **+1,771** | |

Against 864 (straight-line, and the closest target in both structure and score), almost the whole gap is **three addressable mechanisms**: 768 + 528 + 286 = 1,582 of 1,605 lanes. The C5 tail lever is lane-neutral when it is done the 864 way.

## Method

[`scripts/lane_role_attribution.py`](../../scripts/lane_role_attribution.py) runs any instruction JSON on the vendored frozen simulator, following indirect jumps. Alongside it runs a shadow machine that records, for every scratch and memory word, which executed lane last wrote it. The result is a dynamic dependence graph. Its nodes are executed lanes: arithmetic lanes, loaded words, selected words and stored words. Its edges are labelled data, address (a load or store address operand), condition (a select condition) or jump. Every arithmetic lane then gets exactly one role, in this order:

1. **Anchors**, matched by operand values against the reference walk. These use the signatures of [`scripts/public_hash_trace.py`](../../scripts/public_hash_trace.py), plus `x % 2` parity, which Kiet1308's 865 uses:
   - `hash`: the ten-operation core, including the lazy or true tail word;
   - `hash C5 repair`: `e^C5`, `u^C5` and `(e^u)^C5`;
   - `node xor`: state XOR node, any encoding;
   - `parity`: the branch bit, the signed offset and early producers.

   The first lane that matches a given (signature, round, lane) is the anchor. A later repeat would be `duplicate anchor`. No program has any.
2. **`dead`**: the value reaches no anchor, no condition, no address, no jump and no final memory word.
3. **`broadcast`**: any other `vbroadcast`.
4. **Lanes that do not depend on the input values.** Taint is followed through every edge from the initial memory regions. Lanes with no value and no tree taint are `constant/setup`. Lanes with tree but no value taint are `tree preprocessing`.
5. **Lanes that depend on the input values**, by what they reach going forward. The walk stops at anchors.
   - A jump: `dispatch key`.
   - A load or store address: `index/address`.
   - An anchor or a select condition: `select/route`.
   - Otherwise a final output word (`output`), a final header, tree or index word (`frame`), or `other`.

A lane's round is the reference round of the anchor it is, or else the earliest anchor round its value reaches. A tree-only lane whose value reaches no anchor on the sampled input has round None. Examples are adjusted d8 words that no traversal visits on that seed.

The roles of the brief map onto these as follows:
- hash stage: `hash` and `hash C5 repair`.
- node XOR: `node xor`.
- index/address update: `index/address` and `parity`.
- select/route: `select/route` and `dispatch key`.
- packet/record assembly: `tree preprocessing` when the record is built from tree words alone. Input-dependent assembly falls into `select/route` or `index/address`.
- broadcasts/constants: `broadcast` and `constant/setup`.
- frame/restore: `frame`.

`frame` and `output` are empty in every program: preserving the header and tree costs us stores, not arithmetic.

Checks:
- **Totals.** Every program's role total equals ALU + 8 × VALU, exactly. The tracer counts issued ALU and VALU slots from the bundles independently of the dependence graph, and `tabulate` raises if the partition covers a different number of lanes.
- **Agreement with the hash trace.** The anchor counts reproduce the [hash trace](public-hash-traces.md#our-graded-895), per instance rather than per distinct lane-round:
  - hash body and repair 41,984 / 41,976 / 41,728 / 41,728;
  - node XOR 4,096 / 4,086 / 4,096 / 4,096;
  - parity 3,584 / 3,600 / 3,584 / 3,580.
- **No ambiguous anchors.** No lane matches anchors of two different roles (`anchor_role_overlaps` is empty for every program and seed).
- **Seed stability.** 895, 880, 864 and 865 give identical role tables on both seeds. On 861, three roles move by up to 4 lanes because the dispatch path differs (tree preprocessing 512/511, constant/setup 244/241, dead 15/19). The tables below use seed 123.
- **Native cross-check.** For the 895, `--native-schedule` joins every lane to its SSA op through `native_lane_attribution.lane_sources`. Every role is consistent with the compiler's phases:

  | Role | Compiler phases (lanes) |
  |---|---|
  | select/route | `xor` 768 |
  | index/address | `branch` 528, `tree_access` 1,536 |
  | node xor | `xor` 2,560, `tree_access` 1,536 |
  | hash C5 repair | `tree_access` 768, `store_data` 256 |
  | tree preprocessing | `load_data` 248, `valu_selection_init` 34 |
  | broadcast | `init` 112, `tree_access` 128, `valu_selection_init` 56, unclassified 8 |
  | constant/setup | `load_data` 91, `tree_access` 96, `init` 1 |

  Together these sum to the phase table of [native-arithmetic-attribution.md](native-arithmetic-attribution.md).

## Role totals

| Role | 895 | 880 | 864 | 865 | 861 | 895 − 880 | 895 − 864 | 895 − 865 | 895 − 861 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| hash | 40,960 | 40,952 | 40,960 | 40,960 | 40,960 | +8 | +0 | +0 | +0 |
| hash C5 repair | 1,024 | 1,024 | 768 | 768 | 768 | +0 | +256 | +256 | +256 |
| node xor | 4,096 | 4,086 | 4,096 | 4,096 | 4,096 | +10 | +0 | +0 | +0 |
| parity | 3,584 | 3,600 | 3,584 | 3,584 | 3,580 | −16 | +0 | +0 | +4 |
| select/route | 768 | 137 | 0 | 0 | 12 | +631 | +768 | +768 | +756 |
| index/address | 2,064 | 2,008 | 1,536 | 1,536 | 1,248 | +56 | +528 | +528 | +816 |
| dispatch key | 0 | 0 | 0 | 0 | 16 | +0 | +0 | +0 | −16 |
| tree preprocessing | 282 | 273 | 515 | 511 | 512 | +9 | −233 | −229 | −230 |
| broadcast | 304 | 104 | 48 | 40 | 48 | +200 | +256 | +264 | +256 |
| constant/setup | 188 | 146 | 158 | 209 | 244 | +42 | +30 | −21 | −56 |
| dead | 0 | 0 | 0 | 0 | 15 | +0 | +0 | +0 | −15 |
| **total** | **53,270** | **52,330** | **51,665** | **51,704** | **51,499** | **+940** | **+1,605** | **+1,566** | **+1,771** |

## By round

In the tables below, "r" is the round as defined in [Method](#method) and "·" is zero.

**select/route.** The 895's lanes are the unselected sibling arm of the pack-XOR consumer. Each is a scalar XOR of the state with the child that is then discarded. The selected arm is counted under `node xor`, which explains the 1,536 lanes in [child-xor-accounting.md](child-xor-accounting.md). The 880 still does this on 13 groups at R6 (104 lanes) and on part of R15 (33).

| Kernel | r4 | r6 | r15 | total |
|---|---:|---:|---:|---:|
| 895 | 256 | 256 | 256 | 768 |
| 880 | · | 104 | 33 | 137 |
| 864 | · | · | · | 0 |
| 865 | · | · | · | 0 |
| 861 | · | · | 12 | 12 |

**index/address.** Every program spends one vector op per lane at R3, R10 and R14, and at R9 (an FMA for us, a subtract for 864/861). The differences are at d3→d5 and d7/d8:

| Kernel | r3 | r5 | r7 | r8 | r9 | r10 | r14 | r15 | None | total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 895 | 272 | 512 | · | 512 | 256 | 256 | 256 | · | · | 2,064 |
| 880 | 256 | 472 | · | 512 | 256 | 256 | 248 | 3 | 5 | 2,008 |
| 864 | 256 | 256 | 256 | · | 256 | 256 | 256 | · | · | 1,536 |
| 865 | 256 | 256 | 256 | · | 256 | 256 | 256 | · | · | 1,536 |
| 861 | 256 | 256 | · | · | 256 | 256 | 224 | · | · | 1,248 |

- **R5.** Ours is `p5 = FMA(b4, K, FMA(p3, K', sel(b3, c1, c0)))`, two FMAs per lane. 864's is `p5 = FMA(sel(b3, s, LD), o4, p3)` with `o4 = lazy4 | 0xFFFFFFFE = −(1 + b4)`. That is one FMA, and the sign-offset parity costs the same as our `& 1`.
- **R7 and R8.** Ours is `p8 = FMA(p5, K, sel(b5, sel(b6, …))) − b7` at R8, an FMA and a subtract, and nothing at R7 because R7 uses the grandchild bank. 864 computes `p7 = FMA(sel(b5, sel(b6, …), b6), LD, LD)` at R7. Its base is a pointer loaded from the d5 record's fourth field (the anchor carry), and it has no d8 address at all because d8 is read from the d7 packet. 861 gets its d7 address from selects over loaded words, with no arithmetic. That costs it 56 address vselects at R7.
- **R3.** Two of our groups are not on the two-bit path (`two_bit_path_prefix` is 30 of 32). That costs one extra FMA per lane, 16 lanes in all.
- **R14.** The 861 handles groups 28–31 by dispatch: 32 lanes fewer, plus 16 `dispatch key` lanes.

**C5 repair and tree preprocessing.** 864, 865 and 861 drop the R7 → R8 true-value repair (256 lanes) by XOR-adjusting **every one of the 256 depth-8 tree words** in a tree-only preamble. That is 216 lanes reaching R8 on seed 123 plus 40 for words no lane visits, 256 in all. Classifying each tree-preprocessing lane by the depth of the tree word it reads: all five programs adjust d3–d7 (8 + 16 + 32 + 64 + 128 = 248 lanes), and only 864, 865 and 861 also adjust d8 (256). So the R8 repair is traded one for one. Net against 864, the C5 repair plus tree preprocessing comes to +23 lanes: 27 of our lanes are two-word cached-level deltas, and 864 spends 4 more on d0–d2.

| Kernel | C5 repair r7 | r8 | r9 | r15 | tree prep d3–d7 | d8 | other tree prep |
|---|---:|---:|---:|---:|---:|---:|---:|
| 895 | 256 | 256 | 256 | 256 | 248 | 0 | 34 |
| 880 | 256 | 256 | 256 | 256 | 248 | 0 | 25 |
| 864 | · | 256 | 256 | 256 | 248 | 256 | 11 |
| 861 | · | 256 | 256 | 256 | 248 | 256 | 8 |

This agrees with W3's write-provenance trace (`scripts/research/node_c5_provenance.py`, #253), which counts XOR lanes with a C5 operand:

| Kernel | C5 restores | Tree-word encodes (W3's count) | Restores + encodes (W3) | Tree-word XORs here |
|---|---:|---:|---:|---:|
| 895 | 1,024 | 255 (d0–d7) | 1,279 | 255 (`^` lanes at d0–d7) |
| 864 | 768 | 511 (d0–d8) | 1,279 | 511 |
| 880 | 1,024 | 273 | 1,297 | 273 |
| 861 | 768 here, 769 in W3's trace | 510 + 1 (see below) | 1,279 | 511 on seed 123 |

- **What is not in the "Tree-word XORs here" column.** The remaining tree-preprocessing lanes are not XORs: our 27 two-word `+`/`−` deltas, four `|` copies in 864, and one `+` in 861.
- **861.** Both traces find 1,279 C5 XOR lanes on seed 123 and differ on how to split one lane.
  - 510 lanes XOR C5 into a tree word loaded from memory.
  - One more lane XORs C5 into a lane of a `vbroadcast` whose value depends only on header and tree words, with no input-value taint.
  - That lane encodes a tree-derived value, so it is not a restore of hash state. This partition counts it as tree preprocessing: 768 restores plus 511 encodes.
  - W3's trace counts it as a restore (769 + 510), because its operand is not a direct tree load.
  - On seed 9241 the 861 executes one fewer tree-word encode (509), because its dispatch path differs. That is part of the seed dependence noted under Checks.
- **The +256 is not excess work.** The +256 in the hash-repair row and the −256 d8 adjustment net out within this partition. The −260 "other XOR roles" in [child-xor-accounting.md](child-xor-accounting.md) is the same 256.
- **What is left against 861.** Of the lanes the hash trace matches to a mechanism, only the parity difference (+4) remains. The real XOR excess is the 768 sibling-arm lanes in `select/route`.

**Broadcasts and constant setup, by first consumer.** A lane that reaches a hash anchor counts as hash. Otherwise node or select table, then load address or condition, then store address.

| Kernel | Hash constants | Node/select tables | Gather/packet addresses | Store addresses | Parity | Total |
|---|---:|---:|---:|---:|---:|---:|
| 895 | 96 | 64 | 226 | 98 | 8 | 492 |
| 880 | 114 | 8 | 80 | 48 | 0 | 250 |
| 864 | 89 | 8 | 94 | 7 | 8 | 206 |
| 865 | 120 | 16 | 101 | 11 | 1 | 249 |
| 861 | 64 | 9 | 180 | 27 | 8 | 292 (4 frame) |

Hash constants are **not** where we lose: 895, 880 and 864 each use 12 distinct constant vectors in VALU hash ops, and 861 uses 8. We lose on three things:
- **Address constants: +132 vs 864.** We have 17 broadcasts feeding addresses, 13 of them as vselect arms. 864 selects between loaded record words instead (`LD` of stored words: 24 operand words, against 0 for us).
- **Store-address arithmetic for the R7 grandchild bank: +91 vs 864.** This is 87 scalar adds at R7.
- **Cached-level node vectors: +56 vs 864.** We use 8 broadcasts. 864 builds each lane-uniform arm from one tree XOR, two `|`-with-zero copies and flow copies for the rest.

Input-independent VALU operand words by producer (distinct words, from the tool's `constant_operand_words`):

| Kernel | vbroadcast | VALU arithmetic | scalar ALU | load of stored word | load of initial memory | flow | const |
|---|---:|---:|---:|---:|---:|---:|---:|
| 895 | 160 | 0 | 11 | 0 | 0 | 5 | 14 |
| 880 | 80 | 40 | 18 | 16 | 2 | 20 | 12 |
| 864 | 32 | 56 | 8 | 24 | 3 | 4 | 0 |
| 861 | 32 | 33 | 10 | 0 | 7 | 6 | 1 |

**Flow** is not arithmetic, but it is near capacity in every program, so any rewrite has to account for it. Value-producing flow slots by what the selected word feeds:

| Kernel | vselect → address | vselect → node/hash operand | add_imm | other |
|---|---:|---:|---:|---:|
| 895 | 478 | 352 | 16 | 0 |
| 880 | 432 | 394 | 9 | 8 |
| 864 | 320 | 513 | 18 | 0 |
| 865 | 325 | 518 | 5 | 0 |
| 861 | 353 | 448 | 13 | 18 |

We spend 158 more vselects on addresses than 864, and 161 fewer on node operands. Flow is where the public single-XOR child selects are paid for: 864 uses 64 vselects at each of R4, R6 and R8, where we use 32 at R4 and R6.

## Candidate rewrites, ranked by lanes against 864

| # | Rewrite (identity and preconditions) | Lanes vs 864 / 880 / 861 | Proof | Owner |
|---|---|---:|---|---|
| 1 | **Single XOR after the child select** at R4, R6, R15. The identity is `sel(c, v^a, v^b) = v ^ sel(c, a, b)`, i.e. R18 read right to left. Precondition: both arms must be visible to one select at lane alignment. 864 uses two full-width vselects on overlapping strided views (+1 FLOW per group). 880 routes 19 R6 groups through conditional scalar stores and one vector reload (stores plus +1 LOAD per group). | 768 / 631 / 756 | R18 `R18-select-xor-pushdown` (proved; the equality holds in both directions) | **Unowned** (inventory W4 for R4/R15; R6 is d6, next to W5) |
| 2a | **One-FMA bilinear d3→d5 address**: `p5 = p3 + sel(b3, s1, s0) · o4`, with `o4 = lazy4 \| 0xFFFFFFFE = −(1 + b4)`. Precondition: the four grandchild records of each d3 record sit at offsets `−s_{b3}(1 + b4)` (for example `s0 = −w, s1 = −3w` gives `{w, 2w, 3w, 6w}`), disjoint across the 8 d3 records. This is a region with gaps, like 864's 224-word d3/d5 region. The vselect replaces the one we already issue at R5. | 256 / 40 / 256 | #244: R31 (signed offset, `(h ^ C5) \| ~1 = −(1 + (h & 1))`), R29 (the four record starts are distinct), R33 (four w-word records do not overlap). Spacing across parents is checked on emitted tables (R34, #259). | **Unowned** (layout next to W5) |
| 2b | **d7 address from a d5 anchor field, d8 from the d7 packet**: `p7 = FMA(sel(b5, …), w, anchor5)` with `anchor5` loaded from the d5 record, and no d8 address. | 256 / 0 / 512 | Not in `rewrites.py` (memory layout, needs replay) | W5 |
| 2c | Two-bit path on all 32 groups at R1 (`two_bit_path_prefix` 30 → 32), if scratch allows | 16 / 16 / 16 | R15 path steps | Unowned, trivial |
| 3 | **Address and table constants from memory instead of broadcasts.** vselect arms become loaded record words. For constant vectors, `vbroadcast(s) ≡ vload(M)` after `store(M+i, s)` for i = 0..7, with M..M+7 in a region nothing else reads or writes in between. Cost: 0 arithmetic lanes, 8 STORE, 1 LOAD and reusable address words. Also cut the bank's 87 store-address adds. | 286 / 242 / 185 | No arithmetic identity. The memory form is checkable only by `kernel_dataflow` replay. `CSE-identical-broadcast` covers only dedup. | **Unowned** (store addresses go away with W5 if the bank is replaced; head broadcasts overlap W2) |
| 4 | Drop the R7 → R8 C5 repair by pre-adjusting d8 tree words (864). | 0 net (+256 / −256) | R16 general | W3 |

Ranked by lanes against the straight-line targets, the three unowned items are 1, 3 and 2a. **Proposed new workstreams:**

1. **NW-A: child select before XOR (768 lanes).**
   - Price the flow: +96 vselects in 864's form against our 846 FLOW, which would be 942 > 880. It has to be paired with the 158 extra address vselects (items 2a and 3), or use 880-style memory routing on some groups (+96 LOAD worst case, against 76 LOAD slack at 880).
   - Reduced fragment: the R3→R4 pack-XOR consumer of one group. The inventory's shallow-overlap fragments #1 and #2 already exist (`docs/studies/shallow-overlap-consumer.md`). Compare 16 ALU + 2 FLOW with our 24 ALU + 1 FLOW, then the single-XOR form.
2. **NW-B: address and table constants without broadcasts (≈ 286 lanes).**
   - 17 address broadcasts, 8 cached-level broadcasts, and 87 + 11 store-address adds.
   - The constants do not depend on the batch, so a batch-8, 16-round kernel shows the full delta. Use it as the reduced fragment, counted with this tool.
   - About 10 of the 38 broadcasts issue in cycles 1–5, which still have idle lanes. Coordinate with W2.
3. **NW-C: one-FMA bilinear d5 step (256 lanes).**
   - First check in the Z3 statement for the layout and the signed offset.
   - Reduced fragment: rounds 3–5 of one group at height 6, with a `FragmentMemory` gather check that the 32 d5 records are reached at their new offsets.
   - It does not need W5's anchor carry. If W5 adopts 864's record layout, NW-C is part of it.

## Caveats

- These are executed-work counts on seeds 123 and 9241. A missing signature does not exclude an alternate expression of the same value. 880's 10 unmatched R15 node XORs land in `select/route`.
- A lane saved converts into a cycle only if it sits in a binding window. The 895 issues 10 of its 38 broadcasts in cycles 1–5 (52 to 21 idle lanes per cycle), so removing those may save nothing without W2. Everything from cycle 6 on is in full bundles.
- 861 is classified on its dispatched path. Its `dead` lanes (15/19) and a few setup lanes depend on which variants run. Flow counts leave out control-only flow slots (861: 17; 865: 2).
- The 895 kernel file matches SHA-256 `44c955ec…` from [native-arithmetic-attribution.md](native-arithmetic-attribution.md). The scheduler JSON used here (`graded.ssa.json`, SHA-256 `72c05dce…`) is not the file cited there (`fce03857…`), but `scripts.native_lane_attribution` gives the same phase table on it, byte for byte. The public program digests match the [manifest](public-kernels/README.md): 880 `40df1378…`, 864 `3f4cc919…`, 865 `c7b31c59…`, 861 `e25422b9…`.

## Reproduce

Get the public tapes as in [public-kernels/README.md](public-kernels/README.md), and the graded 895 kernel and scheduler JSON as in [public-hash-traces.md](public-hash-traces.md#reproduce). Then:

```sh
uv run python -m scripts.lane_role_attribution \
  graded.kernel.json artifacts/public-kernels/{880,864,865,861}.kernel.json \
  --names 895 880 864 865 861 --markdown          # tables above, about 5 s
uv run python -m scripts.lane_role_attribution graded.kernel.json \
  --native-schedule graded.ssa.json --seeds 123   # JSON with the SSA-phase cross-tab
```

The JSON output also has, per role:
- lanes by round, opcode and engine;
- input taint;
- what the values reach;
- flow slots by use;
- the producers of input-independent VALU operands.
