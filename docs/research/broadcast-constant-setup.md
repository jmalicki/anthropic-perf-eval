# Broadcasts and constant setup: 895 against the public 880, 864, 865 and 861

This note covers one role of the [lane audit](lane-attribution-895-vs-public.md): "broadcasts and constant setup". Our side has 492 lanes there, against 250 in the 880, 206 in the 864 and 292 in the 861.

It lists every op of that role, records the cycle each op issues in, and asks whether that cycle binds. It then prices the alternatives the public kernels use and checks them on reduced fragments.

**Headline: 346 of our 492 setup lanes issue in full cycles (no idle arithmetic lane). The 880 has 69 such lanes, the 864 198 and the 861 276.** A setup lane in an idle startup cycle costs nothing. One in a full cycle costs 1/60 of a cycle. That split is the metric used throughout this note.

Sections 1 to 3a are executed work on sampled inputs (seeds 123 and 9241): fragment schedules with counting bounds, plus single-worker CP-SAT solves (1 worker, 10 s each). Section 3b reports compiler builds made in build slots on the #257 tree: reduced builds and one 16-round build, which gave 896 cycles (PROVED, PASSED, strict upstream). No whole-kernel gain is claimed.

## Summary

- **Where our setup lanes sit decides what they cost.** 346 of our 492 setup lanes issue in cycles that have no idle arithmetic lane ("full" cycles). For the public kernels the figure is 69 (880), 198 (864) and 276 (861).
  - Every broadcast of the 864 and 861 issues in cycles 1–2. Every broadcast of the 880 issues in cycles 1–5, except one at cycle 76.
  - 22 of our 38 broadcasts issue in cycles 7–37, and all of those cycles are full.
- **The 17 address-arm broadcasts are the largest item**: 136 lanes, 128 of them in full cycles. These are the vselect arms and FMA multipliers of the d3/d5/d8 address steps.
  - The 880 form, broadcast through memory (8 STOREs and 1 vload per vector), removes those lanes.
  - It pays 17 vloads in cycles 0–80, where the 895 already uses every LOAD slot.
  - Rung verdicts: native **LOSE by 2** in a lane-bound window, and native **BEAT by 11** when LOAD is also bound. As specified, it is not a clear win.
  - **What the 880 has in their place** (section 1c): its address-step vselect arms are mostly constant vectors **loaded back from words it stored**. That is 72 of its 129 constant arm words (9 vectors), against 88 broadcast words in ours. It also has 2 broadcasts (16 words), 16 `const`-loaded and 16 ALU-written lane words, and 8 VALU-derived words. Its address FMA multipliers are 2 stored-and-reloaded vectors, 2 VALU-derived vectors and 2 broadcasts. The 864 does the same with stored record words (56 constant and 32 tree arm words loaded from stored words) and has 2 arm broadcasts. Both pay with LOAD, and both start the staging stores in startup: the 880 issues 127 stores in cycles 0–79.
- **A free lane saving exists in the cached-level leaf pairs.** The vselect arm `high` is built as `bcast(t0) + bcast(t1 − t0)`, where `bcast(t1)` would do.
  - The delta exists only for the FMA form of the select, and no SelectChoice in the 895 picks the FMA form (352 of 352 lower to vselect).
  - Saving: 27 lanes (3 pairs × 9), with no LOAD, STORE or FLOW cost and 24 fewer scratch words. Rung verdict: native **LOSE by 1**.
- **Header-derived constants (the 864 form) speed up setup delivery, not lanes.**
  - The 864 vloads header words 0..7 once and derives small constants on ALU.
  - Applied to the cone of all 38 of our broadcasts: −13 LOAD, −8 FLOW and +30 ALU lanes. Every vector is ready by cycle 9 instead of 13. These are executed schedules: the 864 form's was found by CP-SAT, and the bounds are 7 and 12, neither proved tight. Rung verdict: native **LOSE by 4** (cycles-to-ready).
  - Those ALU lanes and broadcasts would land in the startup cycles, which have idle lanes. That lever belongs to W2 (startup idle). My upper bound for what the startup could absorb is **202 lanes, about 3.4 cycles**: 19 free VALU slots and 50 free ALU slots in cycles 1–6.
- The 87 scalar adds that compute the R7 bank's store addresses belong to the bank design (W5).
  - Every encoding that removes them costs LOAD or FLOW one-for-one, and at 880 there are only 76 spare LOAD and 34 spare FLOW slots.
  - The 864 has no bank and spends 7 lanes on store addresses.

## 1. Enumeration

[`scripts/broadcast_constant_census.py`](../../scripts/broadcast_constant_census.py) reuses the shadow machine of `scripts/lane_role_attribution.py` (same roles, same rule order). It keeps the lanes that tool calls `broadcast` or `constant/setup`. For each executed slot it reports:
- the cycle;
- the idle arithmetic lanes in that cycle (60 − ALU − 8·VALU);
- the first-consumer class, in the audit's priority order: hash constant > node/select table > gather/packet address (load address or select condition) > store address > parity;
- for the native kernel, the SSA op (id, phase, round), the cycle of its first consumer and the consumer kinds.

Totals reproduce the audit exactly: 492 / 250 / 206 / 249 / 292.

Setup lanes by use. Each cell is all lanes, with the lanes in full cycles in parentheses:

| Kernel | broadcasts | (in full cycles) | lanes | (in full cycles) | hash constant | node/select table | gather/packet address | store address | parity |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 895 | 38 | 22 | 492 | 346 | 96 (16) | 64 (32) | 234 (207) | 98 (91) | 0 (0) |
| 880 | 13 | 1 | 250 | 69 | 114 (0) | 8 (0) | 80 (38) | 48 (31) | 0 (0) |
| 864 | 6 | 6 | 206 | 198 | 89 (81) | 8 (8) | 95 (95) | 7 (7) | 7 (7) |
| 865 | 5 | 1 | 249 | 169 | 120 (59) | 16 (8) | 101 (94) | 11 (7) | 1 (1) |
| 861 | 6 | 6 | 292 | 276 | 64 (55) | 9 (9) | 182 (175) | 27 (27) | 6 (6) |

- **How to read "full" for the 864 and 861.** Their cycle 1 is already full, and all their broadcasts issue in cycles 1–2. Their "full" lanes therefore sit in a startup that has no idle lane left, because they have nothing else to wait for.
- **Parity.** The audit gives the 895 8 lanes of parity. Here those lanes count as gather/packet address: the `1` vector reaches a select condition, which ranks above parity in this order.

### 1a. The 38 broadcasts of the 895

The cycle is the issue cycle. "Idle" is the idle lanes in that cycle. "First use" is the cycle of the first consumer.

| SSA ids | What | Value(s) | Cycle | Idle | First use | Consumers | Public instead |
|---|---|---|---|---|---|---|---|
| 14, 43, 16, 18, 45, 47, 53, 51, 22, 49, 20 | Hash-stage constants (FMA multipliers, XOR constants, shifts) | 2127912214, 4097, 3345072700, 19, 33, 9, 2899272192, 16896, 16, 3925396509, 4251993797 | 1–9 | 52…0 | 6–12 | 512 each | Same vectors, all in cycles 1–5. The 864 derives some of them with VALU from a ones vector made by `==` on scratch zero in cycle 0 |
| 27 | C5 (deferred stage-5 constant) for the R8/R9 repair and the final store | 3042594569 | 5 | 21 | 126 | 128 | Same, in startup |
| 23 | `1` (branch-bit mask) | 1 | 9 | 0 | 11 | 449 | Startup (the 864: `== 0,0` gives ones with no load) |
| 24 | `2` (index-step FMA, R8/R9) | 2 | 10 | 0 | 28 | 68 | The 864: `ones + ones` in cycle 1 |
| 7253 | `9 − forest_p` (= 2 on the 7-word layout, 1 on the 8-word layout), R8/R9 vselect arm | 2 | 5 | 21 | 11 | 65 | Not needed: the address comes from the d7 packet |
| 1315 | `3`, R1 vselect arm (2 groups) | 3 | 7 | 0 | 28 | 2 | — |
| 1836, 1839, 1841, 1844, 1847 | d3 address step (R3, R14): FMA multiplier −3 and four vselect arms | −3, 2293, 2299, 2281, 2287 | 11–16 | 0 (one at 6) | 36–38 | 62–64 each | Arms are loaded record words (864/861) or are not needed (one-FMA bilinear step, NW-C) |
| 3739, 3744, 3747, 3749 | d5 address step (R5): FMA multiplier −7, two vselect arms, multiplier 0xAAAAAAB4 | −7, 1431636565, 1431636579, 2863311540 | 17–22 | 0 | 73–76 | 32 each | Same |
| 7230, 7234, 7238, 7242, 7243 | d8 address step (R8): four vselect arms X+{4,6,2,0} and multiplier 0xB6DB6DB8 | 3681398452/54/50/48, 3067833784 | 33–37 | 0 | 114–120 | 32 each | Not needed: the 864 reads d8 from the d7 packet |
| 543 | Root node (R0), from a tree vload | tree[0]^C5 | 4 | 35 | 5 | 32 | Same (in the 880, an XOR with the raw root) |
| 59 | Root node for R11 (wrap) | — | 8 | 0 | 180 | 32 | Same vector reused across roles |
| 63, 71, 75 | Cached-level leaf-pair bases (d1, d2) | tree words ^ C5 | 6 | 3 | 8–9 | 65 each | The 864: one tree XOR, `\|`-with-zero copies and flow copies |
| 64, 72, 76 | Leaf-pair **deltas** `t1 − t0`, consumed only by `high = base + delta` | — | 7–8 | 0 | 8–9 | 1 each | Not built: see section 3 |

### 1b. Scalar constant setup (188 lanes, of which 165 are in full cycles)

| Group | Ops | Lanes (full) | Cycles | What |
|---|---:|---:|---|---|
| R7 bank store addresses | 68 `+` | 68 (63) | 2–137 | `bank_base + k`, eight per address vector. Each scalar is a vselect arm lane and a scalar store address |
| Table-build addresses, `load_data` | 61 `+` (gather) + 30 `+` (store) | 91 (83) | 2–148 | `tree_base + k` for the tree-preprocessing vloads, and `table_base + k` for its vstores |
| Address-step scalars (R3, R5, R8) | 21 `+`, `−`, `*` | 28 (23) | 4–24 | The scalars that the arm broadcasts above broadcast |
| Init | 1 | 1 (0) | 2 | — |

Other public kernels:
- **864.** 74 `+` lanes of gather addresses (table build). 48 of them issue in cycles 0–9 and 23 in cycles 10–19.
- **880.** 32 + 17 store-address lanes (4 reused banks) and 44 gather-address lanes.

The table-build difference against the 864 is about 10–17 lanes. The store-address difference is the R7 bank.

### 1c. What sits where our address-arm broadcasts are

The question is where each kernel's constant (input-independent) operand words come from, for the vselects and multiply_adds that compute gather addresses. This is counted with the shadow machine (seed 123), each producer word once:

| Kernel | vselect arms: broadcast | loaded back from a stored word | `const` load | scalar ALU | VALU arithmetic | flow | Address FMA multipliers |
|---|---:|---:|---:|---:|---:|---:|---|
| 895 | 88 + 24 tree | 0 | 0 | 64 + 16 tree | 8 + 8 tree | 0 | 6 broadcasts |
| 880 | 16 | 72 + 8 tree | 16 | 16 + 24 tree | 8 | 20 tree (vselect) | 2 stored-and-reloaded, 2 VALU-derived, 2 broadcasts; 8 scalar `*` |
| 864 | 16 | 56 + 32 tree | 0 | 6 + 6 tree | 8 | 2 (add_imm) | 1 stored-and-reloaded, 1 VALU-derived |

- **880.** It stages 9 arm vectors through memory: 76 stores and 13 vloads in all: 9 arm vectors, 2 FMA-multiplier vectors and 2 others. Its stores begin in startup: 127 stores in cycles 0–79. In the 895, the R7-bank address adds sit in the "scalar ALU" column (64 words).
- **864.** Its arms are words of its own stored records, which it vloads for the group anyway.

So the public answer to our 17 arm broadcasts is memory, paid in LOAD, which the public kernels saturate until about cycle 800. Section 3 prices that for us.

## 2. Ranked by lanes saved in binding windows

Lanes are counted in full cycles of the 895. One cycle is 60 lanes. Prices are deltas against today's 895.
- Spare LOAD slots: 106 at 895, 76 at 880 (spare capacity, not slack in any one window).
- Spare FLOW slots: 49 at 895, 34 at 880.
- STORE is plentiful: 703 spare at 895.

| # | Change | Lanes out of full cycles | LOAD / STORE / FLOW | Scratch | Frame / contract | Rung verdict (native vs alternative) | Owner |
|---|---|---:|---|---|---|---|---|
| 1 | **Build every input-independent constant in the startup.** Small scalars derived on ALU from a header vload (the 864 form); broadcasts placed in the idle VALU slots of cycles 1–6 | ≤ 202 (≤ 3.4 cyc): 19 free VALU and 50 free ALU slots in cycles 1–6 | −13 LOAD, −8 FLOW (all-broadcast cone) | Early lifetimes. Headroom is ≥ 704 words in cycles 0–40 (peak 1,533 is at cycle 642) | Derivations read header words 0..3 only (rounds, n_nodes, batch, height), which are the same words in both layouts. Correct for the benchmark shape only, as the unrolled kernel already is | `setup/all-broadcasts/alone`: **LOSE by 4** (13 vs 9); `…/lane+load-bound`: **LOSE by 5** | **W2** (startup idle), with this census as input |
| 2 | **Cached-pair `high` = `bcast(t1)`; delta only if an FMA select uses it** | 27 (24) | 0 / 0 / 0 | −8 words per pair while live | None | `setup/cached-pairs/lane-bound`: **LOSE by 1** (21 vs 20; both meet their bounds) | **Unowned (NW-B)** |
| 3 | **Address arms through memory** (880 form): 8 × `store s` to a staging window, then `vload` | 128 (17 vectors; 120 net of 8 staging-address adds) | +17 vload (+4 const in the fragment, already present in the kernel) / +136 / 0 | 8 or 16 staging words of memory plus 8 or 16 address scalars | Window `idx_p + 248 … idx_p + 255`. The 895 never writes it (checked: 2302–2309 on 7-word, 2303–2310 on 8-word, both inside the index array). Legal under C1 and under C4, because the index array is disposable | `setup/addr-arms/lane-bound`: **LOSE by 2** (123 vs 121); `…/lane+load-bound`: **BEAT by 11** (128 vs 139). In both, 2 (one window) or 3 (two windows) staged vectors are ready only after the 895's first use | Unowned. Not recommended while early LOAD stays saturated |
| 4 | Address arms from **loaded record words** (864/861): an arm becomes a field of a record the group already vloads | ≈ 104 (13 vselect-arm broadcasts) + their scalars | No extra loads if the fields fit in records already vloaded. STORE at table build | Record fields | Table layout in the disposable region | No fragment (layout work) | NW-C / W5 |
| 5 | R7 bank store addresses as `const` or `add_imm` | 63 | +68 LOAD or +68 FLOW | 0 | Absolute addresses are legal in the common index window only | Not run: it costs one LOAD or FLOW slot per lane | W5 (bank redesign removes them) |
| 6 | CSE `bcast(9 − forest_p)` with `bcast(2)` | 8 | 0 | −8 words | **7-word layout only**: on the 8-word layout the value is 1 | Not run | Not recommended (breaks the dual layout) |

**Why #3 is not a clear win.** In the 895, cycles 0–80 have **0 free LOAD slots**, and cycles 0–100 have 6. The public kernels use every LOAD slot up to about cycle 800.

The arm vectors are needed from cycle 36 on (r3) and must be ready by cycles 73 (r5) and 114 (r8). Each staged vector therefore moves one gather later inside a window where LOAD is fully used. Whether the tail absorbs that (65 free LOAD slots in the 895's last 100 cycles) depends on how much slack the gather dependencies have, and only a build can show it.

The two bound modes bracket the outcome: −2 cycles if LOAD has slack, +11 if it has none.

## 3. Reduced fragments (rungs)

[`scripts/research/setup_fragment.py`](../../scripts/research/setup_fragment.py) works on one fragment at a time.

**Interface.**
- The live-outs are a set of lane-uniform vectors the 895 broadcasts.
- The live-ins are the frozen memory image and scratch zero.

**What a lowering is.** Each lowering is a list of symbolic ops:
- The native lowering is the 895's own SSA cone of those vectors, op for op, with the const or add_imm encoding the 895 chose.
- The alternatives are the 880 form (staged through memory), the 864 form (header vload plus ALU derivations) and the pair fix.

**How each lowering is scheduled.** Each lowering is list-scheduled on the full machine in three modes:
- **alone**: cycles-to-ready.
- **lane-bound**: plus 60 × W pool lanes, where W is the last first-use cycle of the live-outs in the 895. After the fragment's ops are placed in a cycle, the free VALU slots take 8 pool lanes and the free ALU slots take 1. This is a window with no idle lane, as the 895 has from cycle 7 on.
- **lane+load-bound**: plus also 2 × W LOAD ops.

**How each lowering is checked.** Every schedule is emitted as bundles and run on the vendored frozen simulator with seeds 123 and 9241. Two things are checked:
- every live-out equals the value the 895 writes, recorded by replaying the 895 kernel, which is an independent source;
- no memory word outside the declared staging words changes.

**Bounds.** Every result is compared with `max(critical path, engine ops / width, lanes / 60)` for its op list. All bound-mode schedules meet that bound, so they are optimal for their op lists.

In "alone" mode each op list is also solved by CP-SAT (`--cpsat`: 1 worker, 10 s, unit ops, engine capacities, RAW latency 1). When CP-SAT beats the list schedule, its schedule is executed and checked in the same way and becomes the reported one.

Alone results:

| Lowering | Cycles-to-ready | Status |
|---|---:|---|
| addr-arms native | 9 | counting bound 8; CP-SAT did not prove optimality |
| addr-arms 880-staged/w1 | 76 | **optimal** (CP-SAT OPTIMAL; the list schedule took 92) |
| addr-arms 880-staged/w2 | 73 | bound 68; not proved |
| all-broadcasts native | 13 | bound 12; not proved |
| all-broadcasts 864-header-derived | 9 | bound 7; not proved (CP-SAT schedule; the list schedule took 10) |
| cached-pairs native | 8 | **optimal** |
| cached-pairs pair-high-bcast | 6 | **optimal** |

A result is proved optimal when CP-SAT returned OPTIMAL (880-staged/w1, cached-pairs) or when the schedule meets the counting bound. Elsewhere CP-SAT's own bound after 10 s was weaker than the counting bound, so the counting bound is the one quoted.

| Rung | Native | Alternative | Verdict | Native lanes / LOAD / STORE / FLOW | Alternative lanes / LOAD / STORE / FLOW |
|---|---:|---:|---|---|---|
| `setup/addr-arms/lane-bound` (W = 120) | 123 (bound 123) | 880-staged: 121 (121) | **LOSE by 2** | 153 / 16 / 0 / 6 | 25 / 37 / 136 / 6 |
| `setup/addr-arms/lane+load-bound` | 128 (128) | 139 (139) | **BEAT by 11** | | |
| `setup/all-broadcasts/alone` | 13 (bound 12) | 864-header-derived: 9 (7) | **LOSE by 4** | 332 / 24 / 0 / 11 | 362 / 11 / 0 / 3 |
| `setup/all-broadcasts/lane+load-bound` (W = 180) | 192 (192) | 187 (187) | **LOSE by 5** | | |
| `setup/cached-pairs/lane-bound` (W = 19) | 21 (21) | pair-high-bcast: 20 (20) | **LOSE by 1** | 82 / 3 / 0 / 1 | 55 / 3 / 0 / 1 |

How the native side compares, rung by rung:
- **The native side matches nothing here.** On each rung it loses to the lowering that is better in that rung's regime, except when LOAD binds, where the staged form loses.
- **Cached pairs.** The native loss is a compiler deficiency with no trade-off: fix it first (section 4).
- **All broadcasts.** The native loss comes from constant delivery, which is LOAD- and FLOW-bound. That is the W2 startup lever.
- **Address arms.** The verdict changes sign with the LOAD regime, so it needs a build to settle.

The ladder rows are registered in `scripts/reduced_ladder.py` (family `setup-fragment`, cost `light`, about 1.5 s each). `docs/research/reduced-ladder.md` was not regenerated here, because doing so would drop the rows of rungs not run in this checkout.

### 3a. Which constants can come from the header with no LOAD or FLOW slot

This question came from W2: which startup load roots can be freed? The search used ALU ops (`+ - * // << >> ^ & |`) on header words 0..3 (16, 2047, 256, 10), which are the same in both layouts.

- **Small constants: depth ≤ 2** (the scalar is ready in cycle 3 when the header vload issues in cycle 0):

  | Constant | Derivation |
  |---|---|
  | 8 | `16 >> (16 // 16)` |
  | 16896 | `(16 << 10) + (256 + 256)` |
  | 4097 | `16 // 16 + 16 * 256` |
  | 19 | `10 ^ 25` |
  | 33 | `32 + 1` |
  | 9 | `16 − 7` |
  | 2, 3, 1 | similar |

  All of these are in `derivations()`, and `tests/test_setup_fragment.py` checks them.
- **Large hash constants: not reachable.** This covers 2127912214, 3345072700, C5 = 3042594569, 2899272192, and the five address magic numbers. Two searches found no derivation:
  - an exhaustive search at depth 3 (`+ − ^ *`, both operands up to depth 2);
  - depth 4 for `+ − ^` over all 5.6 M depth-3 values.

  3925396509 and 4251993797 have depth-4 forms. Byte assembly (`(b3 << 24) | … | b0`) needs at least 5–6 ALU levels, so the vector would be ready by cycle 7–8 at the earliest.
- **What this means for startup.** The two earliest hash constants (first uses at cycles 6 and 7) must stay `const` loads or `add_imm`. Only C5 (first use 126) and 4251993797 (first use 11) have the slack for an ALU-only source. That source costs about 8–10 ALU lanes each, in idle startup cycles.

### 3a′. Vector-constants in the 16-round composition (W2, 2026-12-01)

**Result.** Leaving out only vector-constants (#258) gives 892 at 16 rounds. With every feature on, the kernel is 895. Read from W2's plan/justify-10 arms:
- **What the extension does.** It puts the hash multipliers on the derivation chain `ones(0) → 2(1) → 3(2) → 16(3) → 256(4) → 4097(5)`.
- **4097 is late.** It is ready at cycle 6. Broadcast, it issues at 3 and is first used at 4.
- **The others are late too.** 16896 issues at 7 (first use 9) against a broadcast at 5 (first use 7), and 19 at 6 against 4.
- **Net effect.** The first hash stages start about 2 cycles later. The startup is fuller: 169 idle lanes in cycles 0–12 against 341. But the body starts later.

**The fragment metric used above cannot see this.** "Ready alone" is the cycle by which all 38 vectors are ready, and on it every vector-constants variant scores 10–11:
- all twelve values: 10;
- the original nine: 11.

What decides the composition is whether each vector is ready by its own first use, and the multipliers are first used at cycles 4–7. So the per-constant choice must compare each constant's chain-ready cycle with its first use. The lowering `vector-constants (per-constant rule)` encodes that rule against the 892 kernel's first uses. For this kernel it selects the original nine.

The compiler change is a choice per constant, {broadcast, derived}:
- CP-SAT gets a choice literal per constant, with the chain ops optional.
- The greedy derives a constant only when its chain is ready no later than its broadcast would be.
- It is a follow-up to #258.

### 3a″. The setup rung with per-constant deadlines (corrected metric)

`setup_fragment --deadlines-of SSA KERNEL` replaces "ready alone" for this question. It scores each lowering of a build's all-broadcast cone by **lateness**: for each constant, its ready cycle minus the cycle at which the build's own schedule first uses it. The cone is scheduled earliest-deadline-first, executed, and checked against the build's values.

On W2's 892 build (CP+FOLD+HR+PI+R15-8+R4-8, plan/justify-10):

| Lowering | LOAD / FLOW | Last vector ready | Late constants | Total lateness |
|---|---:|---:|---:|---:|
| as built (broadcasts) | 19 / 13 | 16 | 0 | 0 |
| vector-constants, all twelve | 13 / 9 | 12 | 1 (4097) | 2 cycles |
| vector-constants, original nine | 15 / 9 | 12 | 0 | 0 |
| per-constant rule | 14 / 9 | 12 | 0 | 0 |

- **What the rule selects.** It derives a constant when its ones-vector chain is ready (depth + 1) no later than its first use. Here it selects the nine plus 16896: depth 5, ready 6, first use 7. It rejects 4097: ready 6, first use 4.
- **The ranking is now the right way round.** The twelve-constant set is late; the nine and the rule are on time and free 4–5 LOAD roots and 4 FLOW roots.
- **Caveats.** The deadlines come from the broadcast schedule, and a schedule that uses the freed slots may move first uses earlier. This fragment does not reproduce W2's 16-round 895 for vector-constants. That run also lost the plan's address forms (+256 lanes; section 3a′ and the message to W2), so its VC cost has to be re-measured with the forms carried.

### 3b. Change #2 implemented (PR #257): the gate and the 16-round build

The compiler change is in #257, made during build slot B. A bits-flow pair's `high` is now `vbroadcast(t1)`. The delta is emitted only for `bits` leaves. Bits-flow leaf selects are plain SelectChoices, and their FMA form shares `high − base` per pair through CP-SAT CSE groups.

**Gate.** The rung `setup/cached-pairs-build/lane-bound` reads the native side from a reduced compiler build, r4/b64 (flags in `PAIR_BUILD_FLAGS`). Its live-out values are checked against the 895's pair values on both seeds.

| Native side | Lanes | Lane-bound cycles | Cycles to ready |
|---|---:|---:|---:|
| Old emitter | 90 | 21 | 10 |
| New emitter | 55 | 20 | 6 |
| `pair-high-bcast` reference | 55 | 20 | 6 |

Verdict: **LOSE by 1 → MATCH**. The cycles to ready are CP-SAT OPTIMAL for each row's own op list: 10, 6 and 6, each equal to the bound CP-SAT proved for that list.

The old-emitter row (10 cycles) is a different op list from the `native` row of the alone table in section 3 (8 cycles). This row is the cone of a reduced r4/b64 build, which loads its tree nodes and builds addresses differently. The section 3 row is the 895's own cone. The two are not comparable.

All builds in this section were measured on the #257 tree, before #257 merged; `--cached-pair-high` is now on main. The rung raises MissingInput only on a tree without that option. The rung's own build, as checked in (`--cached-pair-high broadcast`), was first run from that tree and re-run on the merged branch at 353559a8 (the ladder row's revision), with the same result both times: **MATCH** (research-synth native), 20 against 20 cycles, ALU/VALU/LOAD/STORE/FLOW 235/120/3/0/1 on both sides.

**Reduced builds.** r2/b16, r3/b64, r4/b64 and r4/b256 all change by −9, −27, −27 and −27 lanes, with no change in cycles or peak scratch. Each is PROVED, PASSED and SSA-equivalent to the old form.

**16 rounds.** One rebuild of the 895 plan:
- **896 cycles** against 895. PROVED, PASSED, strict upstream.
- −27 lanes and −6 SSA ops.
- Peak scratch 1,533 → 1,501.
- The schedule's slot occupancy diverges from cycle 1.

This is a gain at reduced size that does not yet carry through end to end. The greedy perturbation costs one cycle at 16 rounds.

### 3c. What closes the remaining LOSE rungs (proposals, 2026-12-01)

**`setup/all-broadcasts`** (native LOSE by 4 alone, LOSE by 5 lane+load). The cause is delivery of the constant roots: the cone of the 38 broadcasts has 24 LOAD and 11 FLOW roots. The fragment now evaluates the planned compiler changes as lowerings, all executed and checked the same way:

| Lowering | Lanes | LOAD / FLOW | Ready alone | Lane-bound | Lane+load-bound |
|---|---:|---:|---:|---:|---:|
| native | 332 | 24 / 11 | 13 | 186 | 192 |
| + vector-constants (#258) | 332 | 19 / 8 | 11 | 186 | 190 |
| + header read (W2, #252) | 332 | 18 / 6 | 10 | 186 | 189 |
| + small scalars from header words (ALU) | 353 | 11 / 3 | **9** | 186 | **186** |
| 864 reference (header-derived) | 362 | 11 / 3 | 9 | 187 | 187 |

- "Ready alone" is a CP-SAT schedule (1 worker, 10 s). None of the five is proved optimal: the bounds are 12, 10, 9, 7 and 7.
- The vector-constants change is lane-neutral: each derived vector replaces one broadcast.
- All three changes together give **MATCH alone (9 = 9)**, and are 1 cycle better than the 864 reference in both bound modes.
- **Form B by stage** (the planned compiler change, modelled in `lowering_form_b`). It starts from #258 (with 256, 4097 and 16896) plus header-read. Each remaining scalar constant takes the first single-op alternative the generator would offer over values available earlier in op order:

  | Stage | Derived | Load roots left (small) | LOAD / FLOW | Ready alone | Lane+load-bound |
  |---|---|---|---:|---:|---:|
  | (a) header lanes as producers | 12, 18, 251, 255 | 6, 9, 245, 249, 253 | 15 / 3 | **9 (optimal)** | 188 |
  | (a)+(c) general `a − b` | + 6 (16 − 10), 249 | 9, 245, 253 | 13 / 3 | 9 | 187 |
  | (a)+(c)+(b) `1 = z == z` | + 9 (10 − 1) | 245, 253 | 12 / 3 | 9 | 186 |
  | 864 reference | | | 11 / 3 | 9 | 187 |

  - Ready alone: stage (a) already MATCHes, and 9 is CP-SAT optimal for that op list.
  - Lane+load-bound: (a) LOSEs by 1, (a)+(c) MATCHes, and (a)+(c)+(b) BEATs by 1.
  - This differs from the earlier estimate: header lanes combine with constants the kernel already loads. For example 255 = 10 + 245, with 245 a loaded constant.
  - 245 and 253 stay load roots under the first-match rule. 245 would be 255 − 10 if 255 came first. 253 needs 2 or 3 as an available scalar (255 − 2, or 256 − 3).
- The third change is the scalar ConstChoice alternative "derive from header lanes": the `AluDerive` alternatives rooted at the header vload's lanes 0..3 (section 3a). It is not written yet. It is the next change after #258.

**`setup/addr-arms/lane-bound`** (native LOSE by 2 against the 880's staging through memory). The 17 arm vectors cost 8 lanes each as broadcasts. Deriving −3 and −7 from the ones vector does not change that, because it is lane-neutral. The only lane-free alternatives use LOAD:
- staging through memory: 8 STORE + 1 vload per vector;
- record words (the 864 form).

So the fix is a choice the solver makes, not a fixed lowering: a **vector ConstChoice** {broadcast, staged}, where staged is 8 STOREs plus one vload, ordered by memory edges on the index-array tail. The scheduler would pick staged where LOAD has slack (the lane-bound rung) and broadcast where it does not (the load-bound rung, where native already BEATs by 11). Native then MATCHes in both modes.
- Cost: a new choice kind in the greedy and in the CP-SAT model (two alternative interval sets, memory edges conditional on the choice), plus kernel_dataflow replay.
- The record-word form (NW-C/W5 layout) removes the 13 vselect-arm vectors without the LOAD price, and is the better long-term closure.

## 4. Compiler changes as solver choices

1. **Optional pair delta** (change #2, first to implement).
   - In `emit_cached_select_init` (`scheduler_rs/src/kernel_builder/ssa_emit.rs`), emit `high = vbroadcast(table[2j+1])` instead of `base + delta`. Emit `delta_s` and `delta` only for consumers that may take the FMA form.
   - Make delta's existence a solver literal: `present(delta) = OR(fma_i)` over the SelectChoices that read the pair, with its VALU interval and its ALU `−` optional on `present`.
   - A smaller first step: with `--select-choice vselect`, or when no choice can be FMA, do not emit delta at all.
   - Proof obligations:
     - The identity `t0 + (t1 − t0) = t1` mod 2^32, lane-wise. This is R5 `R5-delta-roundtrip` (the dataflow checker treats both spellings as one term).
     - `kernel_dataflow` replay of the emitted kernel.
     - `ssa_equivalence` against the canonical emission.
     - No memory effect.
2. **Vector ConstChoice** (changes #1 and #3).
   - A lane-uniform constant vector chooses among three alternatives:
     - `vbroadcast(s)`: VALU 1;
     - `staged(s)`: STORE 8 + LOAD 1, ordered by memory edges on a staging window;
     - `copies(s)`: ALU lane copies plus flow copies, the 864 form for cached levels (not modelled here).
   - The staging window is a new `MemLocation` region, the index-array tail. Its ordering edges are:
     - RAW store→vload, latency 1;
     - WAR vload→next window store, latency 0;
     - WAW store→store, latency 1.
   - `compute_memory_dependencies` must see the region.
   - Where the window may go is decided by the input-overwrite contract (PR #262: `solver.memory_contract.MemoryContract`; Rust PR #263: `kernel_builder::memory_contract::{MemoryContract, ContractRegion}`, `spec.memory_contract.may_write(region, spec.values_only)`; label a tape with `scripts/memory_contract_report.py`), never by an ad hoc flag. Guard placement with `may_write(region)` and fail with `require_write(region, what="staging window")`. The index array is writable only with values-only output, on both layouts. `extra_room` (the words after the values) does not exist on `frozen7`, whose image ends at the values (2,566 words). Since #310, under any contract whose layouts include `frozen7` (the defaults among them), `may_write("extra_room")` is false and the Rust check rejects loads and stores there. A window in the extra room therefore needs `layouts=local8` and gives no graded number; the index-array tail used here does not. Header and tree are never writable. The obligation is `kernel_dataflow` replay plus the memory-edge proofs (`verification/memory_alias.py` under Assumption A). It needs no arithmetic identity.
   - Scalar ConstChoice gains `derive(header word i op header word j …)` alternatives rooted at one header vload. This extends the existing `AluDerive`, which `--greedy-const-policy alu-first` uses, with header lanes as roots. Its obligation is a precondition, "header words 0..3 equal the shape" (16, 2047, 256, 10). The dataflow checker needs it either as an input fact or as constants.
2a. **Small scalar constants from header lanes** (closes `setup/all-broadcasts` together with #258 and #252).
   - **Base.** W2's header-read (#252, branch `feat/header-vload`) makes header words 0..7 one vload from the zero word, decomposed into lanes. Lanes 0..3 hold rounds, n_nodes, batch and height. These are the same words in both layouts, and their values are the benchmark shape the kernel is compiled for. That is a `FactSource::Program` fact; the dataflow checker already proves "for benchmark headers".
   - **Form A, a transform** `header-constants`, to run after `header-read`. Replace each live `ConstChoice` whose value is reachable from those four lanes in at most two ALU ops (section 3a's search: 1, 2, 3, 8, 9, 16, 19, 33, 4097, 16896, …) by those ALU ops on the lane VRegs. It is cheap to build. It is also blunt: it adds ALU lanes (+21 in the fragment) even for constants first used late, where they land in full cycles.
   - **Form B, a solver choice** (preferred). Header lanes 0..3 become value producers for the existing ALU-derived ConstChoice alternatives (`ConstEncoding::{Add, Sub, Mul, Shift}`, which name operands by value).
     - `value_to_producer_idx` would map a value to (vload op, lane).
     - ConstChoice lowering would address the lane, and the greedy (`alu-first`) and CP-SAT would choose per constant.
     - Only the early constants would then take the ALU form.
     - It touches the CP-SAT ConstChoice model, the greedy const policy and lowering.
   - **Proof obligations.** Each derivation is a concrete identity over the shape constants (Z3, one per value, or the derivation search itself). Plus dataflow replay with benchmark headers on both layouts, and the scratch note of #252: a decomposed header vector stays live, all eight words, until its last lane read, so every derivation must read the lanes early. Form B gets this through the solver's liveness; Form A should refuse constants first read after start-up.
4a. **Stage (b), the scalar seed `1 = z == z`: held** (coordinator, 2026-12-01). Stages (a) and (a)+(c) already reach MATCH in the fragment (9 cycles to ready; 187 lane+load-bound with (c)). Stage (b) would only turn the lane+load-bound MATCH into BEAT by 1 (186). It is to be implemented only if the compiler-built rung still LOSEs after (a)+(c).
   - **Design (b2), if needed.** Insert a ConstChoice(1) with alternatives {load, add_imm, `EqZero` = `== z, z` on the ALU, no dependency} wherever a Sub/Add alternative of another constant would read 1. Keep it alive with `keep_live` on those consumers.
   - **What it costs.** A new `ConstEncoding` in the CP-SAT model, the greedy and lowering. When no consumer derives from it, the seed costs one ALU lane or one load.
   - **What it buys in the fragment.** 9 = 10 − 1 becomes derivable: the load roots left are 245 and 253, and lane+load-bound goes from 187 to 186.
   - The simpler (b1), `EqZero` only as an encoding of an existing ConstChoice(1), gives other constants nothing to read when the program has no constant 1, and the all-broadcasts cone has none.

4b. **A general limitation: dead code elimination does not count ConstChoice alternatives as uses.** An ALU-derived alternative names its operands by value and resolves them to producer ops, but those reads are not in `srcs`. DCE (`eliminate_ssa_dead_code`, the transform surgery's `dce_live`) therefore removes a producer that only alternatives read. `drop_alternatives_without_producer` then drops the alternatives, instead of keeping the producer for the solver to decide on.
   - Today this is harmless, because every producer is also read by real ops.
   - Any feature that adds a producer only for derivations hits it. Examples: a seed constant (stage b), an intermediate constant for two-level derivations (245 = 255 − 10 when 255 is itself derived), or a shared table entry.
   - The proper fix is to make "read by a chosen alternative" an optional use. The producer would live, as an optional interval in CP-SAT and a candidate in the greedy, only when some consumer picks an alternative that reads it, the same way CP-SAT's CSE groups already make a shared subtraction optional.
   - Until then, the workaround is per feature (`keep_live`), and it costs the producer even when no consumer uses it.
4c. **Per-constant choice (design, for vector-constants and header-lane constants).** Each constant, vector or scalar, chooses among {load or broadcast, add_imm, a derived chain}.
   - **SSA.** A transform (`vector-constants`, header-lane derivation) no longer replaces the broadcast. It emits the chain ops as *optional* ops and records, per constant, the chain that derives it. A chain op is live iff some constant choosing the derived form needs it.
   - **CP-SAT.** One choice literal per constant. Each chain op gets a presence literal equal to the OR of the literals of the constants that use it, the same construction as the CSE groups' shared subtraction (`sub_active`). Intervals and scratch are optional on presence. The broadcast and its scalar root are optional on the negation.
   - **Greedy.** A derived form is eligible only if its chain is ready no later than the constant's first use: chain depth from its operands' ready cycles ≤ the earliest cycle a consumer can issue (its ASAP). In practice: the nine original constants and 16896 at 16 rounds, but not 4097.
   - **DCE.** Optional ops are kept for the solver and removed after the choice when not present. This is also the proper fix for the limitation in 4b, because an alternative's read then becomes an optional use.
   - **Default.** No transform, no optional ops: byte-identical.
   - **Gate.** `setup_fragment --deadlines-of` on the real cones: no late constants, and fewer LOAD/FLOW roots than as built. Then the 16-round composition must keep 892 or better with the transform on, after re-measuring VC with the address forms carried, and the 6-round gain (395 against 398) must be kept.

4d. **SSA interface for the per-constant CP-SAT choice (fixed, 2026-12-01; shared with W2's Stage 1 `feat:vc:<value>` offers).**
   - **`VectorConstChoice` op.** Every lane-uniform constant vector the program broadcasts (`vbroadcast(s)` with `s` a ConstChoice of value `v`) becomes one op `VectorConstChoice { value: v }`. Its dest is the broadcast's dest, so readers are unchanged. It carries `vector_const_alternatives: Vec<VecConstEncoding>`:
     - `Broadcast` reads the scalar `s` (VALU, 1 slot);
     - `Derive { opcode, operands: [values] }` is one VALU op on other vector constants, named by value and resolved to their `VectorConstChoice` producers, the same way scalar `ConstEncoding::{Add, Sub, Mul, Shift}` name theirs;
     - `Ones` is `== z, z` (VALU, no operands), for value 1 only.
   - **Offers.** Only offered values get `Derive`/`Ones` alternatives: the `vector-constants` transform, or Stage 1's `feat:vc:<value>`. A value that is not offered keeps `[Broadcast]` and lowers exactly as today.
   - **Scalar roots.** The scalar ConstChoice `s` becomes optional. It is present iff some reader that is not a `VectorConstChoice` uses it, or some `VectorConstChoice` reading it chooses `Broadcast`. This is the "read by a chosen alternative is an optional use" mechanism of 4b, and it generalises to scalar ConstChoice ALU alternatives later.
   - **CP-SAT.**
     - One Boolean per alternative per `VectorConstChoice`, exactly one true.
     - The `Derive` precedences (issue ≥ the producers' visible cycles) hold only if that alternative is chosen.
     - A slot interval on VALU in every case, so the VALU count is the same as a broadcast.
     - An optional interval for the scalar root.
     - The scratch lifetimes of the operands are extended when chosen, as `const_alu_derive_ops` does for scalars.
     - The default `ConstChoice` model is unchanged when nothing is offered.
   - **Greedy.** It chooses `Broadcast` unless the operands of a `Derive` are already live and the scalar root has not been loaded. That is only a hint for CP-SAT, per the ruling.
   - **Lowering.** `Broadcast` lowers to `vbroadcast d, s`, `Derive` to `<op> d, a, b[, c]` on the producers' addresses, and `Ones` to `== d, 0, 0`.
   - **Verification.** R32 covers the identities; kernel_dataflow already folds `a == a`.

3. **R7 bank addresses**: no change proposed here. They go away with the bank (W5). Each per-lane encoding costs one LOAD or FLOW slot per lane saved.

## What is proved and what is sampled

- **Sampled** (seeds 123, 9241):
  - every lane count, role and use class;
  - every fragment's live-out values and its memory contract.
- **Bounds.**
  - The fragment schedules meet the bound for their own op lists, which proves them optimal for those lists. It says nothing about other lowerings of the interface.
  - "Alone" mode: only the cached-pair schedules (8, 6) and 880-staged/w1 (76) are proved optimal. The others are best found, with a gap: native 13 against bound 12, and 864 form 9 against bound 7.
  - CP-SAT: single-worker solves on fragments only, 10 s each, one at a time. No kernel build or full-model solve was run.
- **Counted from the 895 kernel.**
  - the free startup slots (19 VALU and 50 ALU in cycles 1–6);
  - the LOAD saturation (0 free LOAD slots in cycles 0–80);
  - the staging window never being written.
- **Whole kernel:** no gain measured. The one 16-round build of change #2 (on the #257 tree) gave 896 against 895, within the greedy's ±1. Change #2 should be worth about 0.4 cycle, #1 at most 3.4 and #3 between −2 and +11 in the fragment brackets. Those are budgets, not results.

## Reproduce

The graded 895 kernel and scheduler JSON are the files the lane audit used (kernel SHA-256 `44c955ec…`, scheduler JSON `72c05dce…`). The public tapes come from [public-kernels/README.md](public-kernels/README.md). Put the files at `artifacts/nwb/{895.kernel.json,895.ssa.json,880,864,865,861.kernel.json}`, then:

```sh
uv run python -m scripts.broadcast_constant_census artifacts/nwb/{895,880,864,865,861}.kernel.json \
  --native-schedule artifacts/nwb/895.ssa.json --names 895 880 864 865 861 --markdown   # about 6 s
uv run python -m scripts.broadcast_constant_census artifacts/nwb/895.kernel.json \
  --native-schedule artifacts/nwb/895.ssa.json --rows                                     # per-slot table
uv run python -m scripts.research.setup_fragment                                         # fragment tables, about 4 s
uv run python -m scripts.reduced_ladder --prefix setup                                    # the five rungs
```
