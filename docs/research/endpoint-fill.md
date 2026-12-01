# Endpoint fill: why the 895 idles at start-up and drain, and four rewrites that remove most of it

**Status:** sections 1 to 9 are analysis, certified window bounds and executed fragments; no full kernel was built for them. Section 10 reports 16-round builds, which are PROVED, PASSED and strict, with the code in #252 and #257. Apart from that, every number below is a property of a fixed op graph under the lane-relaxed window relaxation of [frontier-capacity.md](frontier-capacity.md) (vector ops split into eight lanes, the two arithmetic engines pooled at 60 lanes per cycle, scratch read-after-write edges only, capacity outside the window free). A smaller certified idle bound is a necessary condition for a shorter schedule of that graph, not a schedule. Floors are per emission.

Result in one line: four local rewrites of the graded 895's op graph, none of which adds work, lower the certified endpoint idle from **339 to 222 lanes** (head 195 → 106, tail 144 → 116) and the conditional floor of that graph from **894 to 892**. The tail then matches every public kernel (116). The head stays 54 lanes above the 864's 52, and what is left of it is gated by the first data loads.

## 1. What gates the head and the tail

`python -m scripts.research.endpoint_fill KERNEL --characterise` lifts a tape to the lane DAG and reports, per ASAP level (head) and per height to the end (tail), the arithmetic lanes, loads and flow ops at that level. Certified idle from `solver.dag_windows` (LP duals checked in integers), width 6:

| Tape | Head idle (lanes) | Tail idle | Work lanes | Conditional floor | Executed cycles |
|---|---:|---:|---:|---:|---:|
| Ours, graded 895 | 195 | 144 | 53,270 | 894 | 895 |
| Public 880 | 63 | 116 | 52,330 | 876 | 880 |
| Public 864 | 52 | 116 | 51,665 | 864 | 864 |
| Public 865 | 66 | 116 | 51,704 | 865 | 865 |

The 895 and 880 rows reproduce [frontier-capacity.md](frontier-capacity.md) (24.375 / 18 eq and 7.875 / 14.5 eq) from the raw tapes. The 861 has indirect jumps and is out of scope for this straight-line tool ([public-861-endpoint-bound](../studies/public-861-endpoint-bound.md) covers it).

**Ready work by ASAP level** (arithmetic lanes / loads / flow ops whose longest predecessor chain has that many edges):

| Level | 895 | 880 | 864 | 865 |
|---:|---|---|---|---|
| 0 | **0** / 49 / 14 | 8 / 61 / 9 | 8 / 7 / 13 | 8 / 4 / 5 |
| 1 | 152 / 3 / 0 | 103 / 45 / 0 | 66 / 62 / 1 | 73 / 14 / 0 |
| 2 | 86 / 8 / 2 | 260 / 13 / 0 | 70 / 12 / 1 | 69 / 26 / 1 |
| 3 | 110 / 59 / 0 | 184 / 20 / 0 | 76 / 11 / 1 | 88 / 9 / 1 |
| 4 | 111 / 29 / 0 | 311 / 21 / 1 | 108 / 9 / 1 | 156 / 26 / 3 |

**The head chains.** In the 895 the first data loads sit three edges deep:

```
tree packet:  c0 add_imm 377 <- 4      c1 load 481 <- mem[377]   c2 + 27, 481, 0     c3 vload 25 <- [27]
values g0:    c0 const 1337 <- 6       c1 load 1497 <- mem[1337] c2 + 1498, 1497, 0  c4 vload 49 <- [1498]
```

The 880 and 864 read the whole header with **one vload from scratch word 0** (which is 0 at entry) in cycle 0 and use the pointer lanes directly: the 880's first value vload issues in cycle 1 (`vload 8, 494`, lane 6 of the header vector). Both also issue `== v, 0, 0` in cycle 0, a vector of ones with no producer: their 8 first-ready lanes. The 895 has **no first-ready arithmetic** (its level-0 nodes are 49 constant loads and 14 flow immediates), so its whole first bundle is idle arithmetic; it broadcasts 1, 2, 3, 9, 16, 19, 33, −3 and −7 from loaded or immediate scalars.

What the public kernels do that we do not adopt: the 880 materialises absolute addresses of the frozen layout as constants (`const 958, 2318`, the value array of group 1). That is not portable to the local eight-word layout and the native compiler keeps header-relative addresses.

**The tail.** No 895 op is dead: at height 0 there are only stores (1,087). The last values of the last groups end in `multiply_add → >> 16 → ^ → ^ C5 → vstore`: three levels after the last multiply-add, the last of which is the deferred C5 XOR of the lazy hash state. The 880 has the same three-level shape and the same restore. The 864 and 865 have no such pattern (0 sites). The store cap matters: with STORE relaxed the 895's tail idle drops from 144 to 60 lanes ([frontier-capacity.md](frontier-capacity.md), reproduced).

## 2. Candidates as modified op graphs, priced

Each candidate is a rewrite of the lane DAG with its precondition checked on the tape (`scripts/research/endpoint_fill.py`, `CANDIDATES`), then dead atoms are removed and the graph is re-certified. "net" is the change in work + certified idle, which is what moves the conditional floor `ceil((work + idle) / 60)`.

| Variant | Work | LOAD | FLOW | Head idle | Tail idle | Floor | Δ idle | **Δ net** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| base (graded 895) | 53,270 | 1,684 | 846 | 195 | 144 | 894 | 0 | 0 |
| **header-vload** | 53,270 | 1,682 | 846 | 140 | 144 | 893 | −55 | **−55** |
| **address-copies** | 53,268 | 1,684 | 846 | 169 | 144 | 894 | −26 | **−28** |
| **vector-constants** | 53,270 | 1,681 | 845 | 145 | 144 | 893 | −50 | **−50** |
| **c5-reassoc** | 53,270 | 1,684 | 846 | 195 | 116 | 894 | −28 | **−28** |
| header + copies | 53,268 | 1,682 | 846 | 117 | 144 | 893 | −78 | −80 |
| header + copies + vector-constants | 53,268 | 1,679 | 845 | 106 | 144 | 892 | −89 | −91 |
| **header + copies + vector-constants + c5-reassoc** | 53,268 | 1,679 | 845 | **106** | **116** | **892** | −117 | **−119** |
| c5-drop (W3's lever, for scale) | 53,014 | 1,684 | 846 | 195 | 144 | 890 | 0 | −256 |
| alu-constants (all 50 small literals on the ALU) | 53,320 | 1,644 | 836 | 134 | 144 | 894 | −61 | −11 |
| alu-offsets (address offsets only) | 53,304 | 1,658 | 842 | 166 | 144 | 894 | −29 | +5 |
| offset-chains (880-style pointer increments) | 53,270 | 1,662 | 846 | 184 | 144 | 894 | −11 | −11 |
| flow-constants (every const load as add_imm) | 53,270 | 1,635 | 895 | 253 | 144 | 895 | +58 | +58 |
| best + alu-constants | 53,314 | 1,642 | 836 | 100 | 144 | 893 | −95 | −51 |
| best head + offset-chains | 53,268 | 1,657 | 845 | 106 | 144 | 892 | −89 | −91 |

Reading the table:

* **The header chain is the largest single cause.** Coalescing the three scalar header loads into one vload from scratch zero takes 55 lanes; dropping the two `+ x, p, 0` address copies on the same chains takes 26 more.
* **First-ready vector constants** (a ones vector from `==` and the other eight small broadcast constants derived from it with one VALU op each, so no added work) take 50 lanes alone, but only 11 on top of the header fix: both relieve the same LOAD/FLOW congestion in cycles 0 to 3.
* **Constants were not the problem.** Moving the 22 to 40 small constant loads off LOAD (to the ALU, to FLOW, or by pointer increments) frees load slots but either adds ALU work that only fills its own idle, or moves the congestion to FLOW (1 slot per cycle). None of them improves on the header fix.
* **The tail rewrite is independent** of the head ones and brings the 895's tail to the public 116.

What is left after the best combination: head 106 lanes. With LOAD relaxed it is 52, with FLOW relaxed 67. 52 lanes is the cycle-0 cap (only the ones vector is first-ready) and equals the 864's head; the other 54 lanes are LOAD-gated: the first value and tree-packet vloads.

**Tightness of the relaxation** (`--exact`: the same window rows with binary issue, solved by CP-SAT, 50 s per window; a feasible solution meeting the LP bound proves the bound exact): none of the head windows closed in 50 s, so these are brackets. Base: head idle in [195, 196], tail exactly 144. Header + copies: head in [117, 120]. c5-reassoc: tail exactly 116. Best combination: head in [106, 112], tail exactly 116. So the LP certificate is within 6 lanes of the best integral window schedule of the relaxation in every case, and exact for every tail.

## 3. Each candidate as a production change

All four are local and none changes the op counts the rest of the schedule sees (except −2 ALU lanes for the copies). Each needs a build with `--validate` (dataflow replay PROVED, PASSED), `./scripts/check_upstream.sh --strict`, and the eight-word replay.

1. **header-vload.** Site: the header pointer loads (`ssa_emit.rs`, the four `emit_load_imm(4..7)`), or better a header case in the `coalesce-loads` transform (`transform/coalesce_loads.rs`), which today covers only the tree, index and value arrays (`MemoryLayout::fixed_location`) and needs at least four reads (`MIN_READS`). Rewrite: one `vload` with address `zero_vreg` and `MemLocation` header words 0..8, decomposed into lanes 4, 5, 6 (and 7 when `extra_room_p` is live). Preconditions: no store to the header precedes it (true; the 895 preserves the header); words 0..7 are in bounds on both layouts and fields 4, 5, 6 agree on both (`problem.py` / frozen); lane 7 is the extra-room pointer on eight words and tree word 0 on seven, read but discarded unless the eight-word path uses it. **Scratch hazard:** the value pointer is read until cycle 736, past the 1,533-word peak near cycle 640, and a decomposed read group keeps all eight words live until its last lane read. Copy lane 6 into a scalar for the late readers (one ALU lane) or give read groups lane-exact liveness; otherwise the change costs five words at the peak, which has three to spare. Obligations: `verification/ssa_equivalence.py` against the uncoalesced program, kernel dataflow, both layouts.
2. **address-copies.** Site: the group-0 address `forest_p + c[0]` / `val_p + 0` emissions (the zero offset is `zero_vreg`). Rewrite: when an `Add` has the zero word as an operand and its result is read only as the address operand of `load`/`vload`/`store`/`vstore`, use the other operand. Copies that are lanes of an assembled vector group (160 `vselect` readers in the 895) must stay. Proof: `x + 0 = x`. The duplicate address adds found by value numbering (8 scalar lanes, e.g. `+ 1500, 1497, 274` and `+ 1137, 1497, 274`) are the same pattern: one copy is a vector-group lane, so `pure-cse` leaves both; merging the scalar one into the lane is worth 8 lanes more.
3. **vector-constants.** A transform on finished SSA: replace `vbroadcast(c)` for c in {1, 2, 3, 9, 16, 19, 33, −3, −7} by `ones = (x == x)` and `2 = 1 + 1`, `3 = 1 + 2`, `9 = 3 * 3`, `16 = 2 << 3`, `19 = 3 + 16`, `33 = 2 * 16 + 1` (multiply_add), `−7 = 2 − 9`, `−3 = 16 − 19`, all mod 2^32 (`const` stores `val % 2**32`, so the values agree with the loaded ones). Depth ≤ 5 from cycle 0. **New mechanism:** `x == x` is 1 whatever x holds, so the `ones` op must enter the SSA program without a data dependency (like reads of `zero_vreg`), reading any eight words; no other op may be given that treatment. Obligations: Z3 identity per constant (the test evaluates each derivation), `==` on equal operands, kernel dataflow. These ops are shiftable to the ALU except the multiply_add, as the broadcasts were not.
4. **c5-reassoc.** Site: the finalisation XOR (`ssa_emit.rs`, `all_val[g] = val ^ v_stage5_xor` after the last round), or a transform with the lane-wise pattern X = Y ^ C5 (X read only by stores), Y = A ^ T (read only by X), T = A >> 16: rewrite Y = A ^ C5, X = Y ^ T. Same ops, one level shallower. Proof: Z3 (in `tests/test_endpoint_fill.py`). If W3 removes the restore altogether (c5-drop, 256 lanes), this one is moot.

## 4. The startup and round-4 retirement of the closeout cannot land alone

The closeout's retirement ([compiler-frontier-closeout.md](compiler-frontier-closeout.md), [exterior-startup-dce.md](exterior-startup-dce.md)) has two parts:

* **R4 parity, 40 scalar + 27 vector issues, 256 lanes.** Each is `p = L & 1` of the lazy state; its only readers are the 32 R5 gather-address multiply-adds. In the native program those readers stay, so the parity is live. The donor's provider forms its signed offset from the full lazy word (`L | 0xfffffffe = −(1 + (H & 1))`), which is also one op per lane: replacing the native parity by that form keeps the count. The saving exists only when the D5 consumer is replaced, because the donor op is charged anyway. The mask broadcast (`vbroadcast 241, 369`) has 1,211 other `&` readers in the 895 and cannot retire either.
* **Startup release, 170 portable lanes.** These are table and entry setup whose remaining readers were in the replaced R0–R4 and R11–R15 sections; with native shallow code they stay live.

What can land alone: nothing of the 426 lanes. Standalone dead code in the 895 is zero (every non-store op has a reader). Standalone redundancy is the 8 scalar lanes of duplicate address adds (§3, item 2).

## 5. Fragments for the reduced ladder

`scripts/research/endpoint_rungs.py` registers `startup/window-6` and `drain/window-6` with W1's harness (`register_into(reduced_ladder)`). They are **certificates, not executed fragments**: per tape (native, native with the best combination, public 880 and 864) the certified idle lanes in the window and the conditional floor of that graph, with `Program.cycles = None` so the ladder gives no verdict. An executed start-up fragment needs a FragmentMemory interface for the round-0 live-ins, which these window graphs do not define.

## Reproduce

```sh
uv run python -m scripts.public_kernel_archive import 880 PATH/880.kernel.json   # and 864, 865 (see public-kernels/README.md)
# graded 895: the compiler output in address_forms_producer.md, SHA-256 44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23
uv run python -m scripts.research.endpoint_fill artifacts/endpoint/895.kernel.json --characterise --candidates all
uv run python -m scripts.research.endpoint_fill artifacts/endpoint/895.kernel.json --candidates header+copies+vconst --relax load
uv run python -m scripts.research.endpoint_fill artifacts/endpoint/895.kernel.json --candidates header+copies+vconst+c5-reassoc --exact
uv run python -m scripts.research.endpoint_fill artifacts/public-kernels/864.kernel.json --candidates none
uv run python -m pytest -q tests/test_endpoint_fill.py
```

The LP pass takes about 20 s per variant; `--exact` runs CP-SAT (2 workers, `--timeout` per window).

## 6. Start-up and drain as fragments: verdicts against the 880 and 864

`python -m scripts.research.endpoint_verdict` treats the first and last 6 cycles as fragments. The measure is idle arithmetic lanes in the window (60 per cycle; lower is better). For each program it gives the certified lower bound for every schedule of its op graph (**bound**) and the idle its tape actually issued (**tape**, a real schedule). A **proved** loss is native's bound minus the reference's tape: every native schedule loses by at least that much.

| Fragment | Native graph | vs | Native bound / tape | Reference bound / tape | Bound vs bound | Proved |
|---|---|---|---|---|---|---|
| startup/window-6 | graded 895 | 864 | 195 / 259 | 52 / 52 | LOSE by 143 | LOSE by ≥ 143 |
| startup/window-6 | graded 895 | 880 | 195 / 259 | 63 / 87 | LOSE by 132 | LOSE by ≥ 108 |
| startup/window-6 | + header vload, copies, vector constants (lane aliases) | 864 | 105 / – | 52 / 52 | LOSE by 53 | LOSE by ≥ 53 |
| startup/window-6 | same | 880 | 105 / – | 63 / 87 | LOSE by 42 | LOSE by ≥ 18 |
| drain/window-6 | graded 895 | 864 | 144 / 162 | 116 / 116 | LOSE by 28 | LOSE by ≥ 28 |
| drain/window-6 | graded 895 | 880 | 144 / 162 | 116 / 160 | LOSE by 28 | not proved (tapes: LOSE by 2) |
| drain/window-6 | + c5-reassoc (W3's round-15 sole-reader fold `(e ^ u) ^ C5 → (e ^ C5) ^ u`) | 864, 880 | 116 / – | 116 | **MATCH** | – |

**Drain.** The deficiency is the last-round restore chain: every last vstore reads a `^ C5` issued in the cycle before, which W3 also measured on the tape. The sole-reader fold makes the native drain bound equal to both references. It is the same rewrite as c5-reassoc in §2 and W3 implements it. Bound-MATCH is necessary, not sufficient: a native tape is needed to turn it into an executed MATCH.

**Start-up: still LOSE by 53 lanes against the 864 after every zero-work rewrite.** Cause, from ablations on the rewritten graph:

* Making the first eight `const` loads free (in tape order: 6, 2127912214, 3345072700, 3042594569, 16896, 8, 3925396509, 4251993797) gives exactly 52, the 864's bound. Freeing the first 2, 4 or 6 gives 95, 78 or 63. Freeing all 43 remaining const loads still gives 52. The loss is therefore a **LOAD-slot deficit of about seven literal roots in cycles 0 to 5**: mainly the hash-stage constants, which the first hash needs at the same time as the first value and tree vloads.
* No reassignment of these literals within the current op set closes it:
  * moving them to FLOW one by one (greedy): 104 at best;
  * deriving small literals on the ALU from the seed 1 (greedy, value by value): every value trades about as many added lanes as idle it removes, so none is accepted;
  * reading scalar literals from lane 0 of the built constant vectors: −1 lane;
  * the most favourable FLOW case, every existing `add_imm` made free and the eight large constants put on FLOW: 58, still LOSE by 6.

  The 864 spends its first-cycle FLOW slots on a chained `add_imm` of the hash constants. It derives the small constants with 12 cycle-1 ALU ops on header words, and its FLOW is not also carrying address immediates (our `add_imm 609, forest_p, 31`, `785, forest_p, 7`, and the small offsets 4, 5, 12, 24, 32, 48).

What would fix it is a materialisation of the hash-stage constants that uses no LOAD or FLOW slot in cycles 0 to 5, or freeing about seven such slots elsewhere in the head. Two options, neither yet priced:
* address immediates moved off FLOW together with the hash constants put on FLOW;
* header-word arithmetic for the small literals, which is valid only under the fixed-shape contract that the unrolled kernel already assumes.

The start-up rung stays LOSE until one of them is priced to 52.

CP-SAT note: the `--exact` brackets in §2 were solved before the fragment rule (one worker, ≤ 10 s, a few hundred ops). The defaults are now one worker and 10 s, and the head window (thousands of lane atoms) is too large for that rule. All verdicts above use the integer-checked LP certificates and the tapes only.

```sh
uv run python -m scripts.research.endpoint_verdict artifacts/endpoint/895.kernel.json \
    --reference 880=artifacts/public-kernels/880.kernel.json 864=artifacts/public-kernels/864.kernel.json \
    --candidates hcva,c5-reassoc,hcva+c5-reassoc
```

## 7. Executed fragments (`scripts/research/endpoint_fragments.py`)

Each fragment is cut from the real tape. It is put in single assignment on fresh scratch, so register reuse in the source tape adds no false edges, then compacted by CP-SAT (one worker, at most 10 s, scratch RAW/WAR/WAW edges and conservative store→load ordering). It is then **executed on the frozen simulator and checked**. Every row below closed at optimum. Native is checked on the seven-word frozen and the eight-word local layouts. The 880 and 864 build absolute frozen addresses, so they are checked on seven words only.

**startup/4.** Interface: from cold memory, have in scratch the input value vectors of groups 0..3 and every constant vector that native, 880 and 864 all build: 16, 19, 3, 9, 4097, the root `[tree[0]] * 8`, and the hash constants 2127912214, 3345072700, 4251993797. Roles are found by value.

| Program | Ops | Loads | Cycles | Idle lanes | vs 880 (5) | vs 864 (9) |
|---|---:|---:|---:|---:|---|---|
| native (895) | 33 | 15 | 8 | 403 | LOSE by 3 | BEAT by 1 |
| native + header-read (W2, #252) | 28 | 13 | 7 | 345 | LOSE by 2 | BEAT by 2 |
| native + ones-vector constants (NW-B) | 32 | – | 6 | 267 | LOSE by 1 | BEAT by 3 |
| **native + header-read + ones-vector constants** | 27 | 10 | **5** | **209** | **MATCH** | BEAT by 4 |

Native loses because the fragment is LOAD-bound: 13 to 15 loads at 2 per cycle. The 880 issues 7: one header vload, the data vloads, and one of the three large constants; it builds the small constants by arithmetic from a ones vector and the header lanes. Header-read removes two loads and the copy level. The ones-vector constants remove three more, and together they MATCH. The 864 is slower on this interface: it materialises 4251993797 through memory (a store, then a vload in cycle 8).

**startup/8** (same interface, groups 0..7). Two fixes since the first version of this section:
* **The value-check failures were a bug in the fragment tool, not in the rewrite.** The literal map was keyed by register, and the 895 reuses register 273 (`add_imm 16` in cycle 5, then `const 40` in cycle 11). The ones-vector variant therefore rebuilt the broadcast of 16 as a vector of 40. Literals are now resolved through each reader's actual producer, in both rewrites. The startup/4 rows are unchanged, and every startup/8 row now passes its check.
* **Memory ordering is now resolved.** Previously every store was ordered before every later load. That pulled the early stores of the 880 and 864 into their fragments (the 880's broadcast-through-memory and bit-addressed stores): 68 and 76 ops, 20 cycles each. Each load and store now gets the word range it touches on the run, with the address read from the tape's scratch. Only stores that overlap a load are kept and ordered (`--conservative-memory` restores the old rule). The references drop to 32 and 48 ops, 7 and 9 cycles. The startup/4 rows are the same either way.

| Program (startup/8) | Loads | Cycles | vs 880 (7) | vs 864 (9) |
|---|---:|---:|---|---|
| native | 21 | 11 (CP-SAT feasible, not proved) | LOSE by 4 | LOSE by 2 |
| native + header-read | 19 | 10 (feasible) | LOSE by 3 | LOSE by 1 |
| native + header-read + ones-vector constants | 16 | 8 | LOSE by 1 | BEAT by 1 |
| **+ pointer increments** (`offset_chains_ops`: value addresses `base + 8g` rebased as `addr(g - p) + p`, p a power of two, as the 880 does) | 14 | **7** | **MATCH** | BEAT by 2 |

At 8 groups the fragment is again LOAD-bound: 16 loads need at least 8 cycles. The extra loads are the value-address offset literals 8g, and replacing them with pointer increments makes 8 groups MATCH. Pointer increments are an address-form change, so they are mine, not part of constant materialisation. They are the `offset-chains` candidate of §2, which showed no certified head-window gain on top of header-read. The executed fragment, which keeps the vectors atomic, shows they are needed at 8 groups.

**drain/8.** Interface: from the stage-4 outputs `a` of the last 8 groups stored (live-ins, seeded from a full-tape run), compute `(a ^ (a >> 16)) ^ C5` in the tape's own form (VALU or split ALU lanes) and store it. The check is the tape's final memory at those addresses.

| Program | Ops | Cycles | Idle lanes | vs 880 (6) | vs 864 (6) |
|---|---:|---:|---:|---|---|
| native (895) | 67 | 7 | 228 | LOSE by 1 | LOSE by 1 |
| **native + W3's round-15 fold** (4 VALU sites) | 67 | **6** | 168 | **MATCH** | **MATCH** |

Native's last-group chain is `>> 16`, `^`, `^ C5`, store; the fold takes one level off it. The fold matched only the 4 groups in VALU form. The other 4 groups are split into ALU lanes, and the fragment matches without folding them. drain/32 mixes in non-final stores and is not used.

Reproduce:

```sh
uv run python -m scripts.research.endpoint_fragments startup --groups 4
uv run python -m scripts.research.endpoint_fragments drain --groups 8
```

`scripts/research/endpoint_rungs.py` `register_executed(reduced_ladder)` registers these as ladder rungs, one per native variant, against the 880.

## 8. The startup / R4 retirement in the 860 composition budget

The closeout's retirement (§4: 256 lanes of R4 parity plus the mask broadcast, and 170 lanes of startup release) is **conditional** on the D5 consumer replacement and on the four-section shallow replacement (R0–R4, R11–R15). None of it can be credited to the native program alone. In the 860 composition it may be counted only once, inside the candidate that performs those replacements; the four-section and six-section headroom figures already include it. The endpoint changes in §2 and §7 are a separate credit:
* **header-read:** start-up issue order only;
* **ones-vector constants:** the same lane count, with constants moved off LOAD and FLOW;
* **the fold:** the same op count.

These touch neither the R4 parity nor the released startup issues, so they add to the budget and do not overlap the retirement. One exception: if the shallow replacement removes the native header pointer readers, the header-read saving belongs to whatever remains.

## 9. Follow-ups from NW-B, W3 and s0-reservation

* **NW-B's header-derived literals** (8, 9, 16, 19, 33, 4097, 16896 from header words 0..3 at ALU depth ≤ 2; valid only under the fixed-shape contract), candidate `header-constants` on the 895 graph:
  * On top of header + copies: head idle 117 → 104 for 12 added ALU lanes, net −1.
  * On top of header + copies + ones-vector constants: 106 → 99 for 8 added lanes, net +1.

  The derivations mostly fill head idle with their own work, so they do not move the conditional floor of this graph. In the executed startup/4 rung the ones-vector constants already reach MATCH. NW-B found that the hash constants 2127912214, 3345072700, 2899272192 and C5 have no early derivation from header words 0..3, so they stay `const` or `add_imm`.
* **W3's drain finding.** On the incumbent's fixed addresses, the tail-window CP-SAT is optimal at 895. A fold spliced in at the same scratch addresses does not reach the lane-relaxed 116; in W3's production build with the fold, the tail becomes store-bound at 896. The executed drain/8 MATCH in §7 renames the fragment to single assignment, so it assumes reallocation. Both results say the same thing: the fold's saving needs fresh scratch (or split ALU lanes) inside the tail window, and stores issued earlier than the greedy now places them. It does not come at fixed addresses.
* **Zero word.** s0-reservation keeps the reservation: word 0 is never written (the allocator starts at 1, and `zero_vreg` is live over the whole program). The header vload through `zero_vreg` can therefore issue at any cycle. The 865 does the same (`vload 18, s0` at cycle 0).

## 10. 16-round measurement (build slot B, 2026-12-01)

**Not reproducible from main** until #252 (header-read, pointer-increments) and #257 (cached-pair) land; the neighbourhood script (#261) is merged. The retained 894 kernel is `~/.cache/anthropic-perf-eval/frontier/894/cp_hr.plan_justify10.kernel.json` (sha256 `fbe896ce461ed57082a80aa7cd82f3958cdbcf4d651d2f1d3c89197c59352440`); its plan and pin are in #271. The header-read + pointer-increments 894 kernels were overwritten and are not retained.

Protocol: `scripts/research/greedy_neighbourhood.py` (#261). The 895 plan is built as CONTROL and as VARIANT over the same 16 greedy settings: the plan's own, stagger 8 and 10, groups-in-flight 24, inflation 0.98, and flow, alu and load priority each put back to `key`, every one with and without justify 10. Every build is PROVED and PASSED.

| Variant (rules appended last) | Justified points | Min | Lanes |
|---|---|---:|---:|
| CONTROL | 895 ×3, 896 ×4, 943 | 895 | 53,270 |
| header-read | 895 ×6, 896, 938 | 895 | 53,268 |
| pointer-increments | 896 ×7, 944 | 896 | 53,270 |
| **header-read + pointer-increments** | **894 ×2**, 895 ×5, 937 | **894** | 53,268 |
| cached-pair `broadcast` (NW-B, #257) | 895, 896 ×6, 939 | 895 | 53,243 |
| **cached-pair + header-read** | **894 ×3**, 895 ×3, 929, 943 | **894** | 53,241 |
| cached-pair + header-read + pointer-increments | 894, 895 ×6, 896 | 894 | 53,241 |

All 894 kernels pass `check_upstream.sh --strict`.

- **Neither pair of changes alone pays, but two different pairs do.** header-read + pointer-increments is the pair the executed startup/8 fragment predicted (§7). header-read + cached-pair also reaches 894, with more 894 points.
- **The three together do not add up to 893.** Banked sub-cycle gains do not simply add: the min stays 894.
- **header-read must run after `packet-grandchild-bank` and `pure-cse`.** Placed first it gives 911 and +982 lanes, because it disables those two rules.

## 11. Is 894 at its floor?

These are the certified window bounds of §1 (lane-relaxed, pooled arithmetic, scratch RAW only) on the canonical 894 kernel: cached-pair + header-read, sha256 `fbe896ce…`.

| Window width | Head idle | Tail idle | Work lanes | Conditional floor |
|---:|---:|---:|---:|---:|
| 4 | 118 | 142 | 53,241 | 892 |
| 6 | 119 | 144 | 53,241 | 892 |
| 8 | 124 | 144 | 53,241 | 892 |
| 10 | 124 | 144 | 53,241 | 892 |

**The relaxation bound of the 894 op graph is 892, so at most 2 cycles of the gap could be the scheduler's.** 892 is a lower bound under the lane-relaxed window relaxation, not a schedule. The three banked gains may stop at 894 because the greedy does not convert them; this bound does not rule out that the op graph itself needs 893 or 894. The levers are a schedule-side pass (a tail/head window CP-SAT with reallocation, as W3's tail-window result also showed) or the drain changes.

Adding the fold and the ones-vector constants on top of this graph (`header+copies+vconst+c5-reassoc`) gives a net −42 lanes: head 105, tail 116, floor still 892. A floor of 891 needs −44 lanes.
