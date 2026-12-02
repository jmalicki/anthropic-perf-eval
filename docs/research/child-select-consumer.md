# One XOR after the child select (NW-A): what the public kernels do, the fragment rungs, the whole-kernel budget

At rounds 4, 6 and 15, the graded 895 spends 8 more ALU lanes per group than the public kernels on the packet-child consumer: 768 lanes in all, the largest single item in [lane-attribution-895-vs-public.md](lane-attribution-895-vs-public.md). This note covers four things:
- how the 880 and the 864 get the selected child with one XOR per lane;
- reduced rungs that compare our consumer with theirs on one interface;
- why our form exists and what reversing it gives back;
- the joint lane, FLOW, LOAD and STORE budget that Stage 1 needs to choose sites.

Labels: **[M]** measured (an executed program, a replay or a CP-SAT optimum), **[B]** budget arithmetic on measured counts, **[I]** idea.

## Verdicts

| Rung (machine) | Native | Reference | Verdict |
|---|---|---|---|
| `nwa/r4-g0/today-vs-880` full / half | 11 / 12 | 12 / 12 | **BEAT by 1** / MATCH |
| `nwa/r4-g0/today-vs-864` full / half | 11 / 12 | 12 / 12 | **BEAT by 1** / MATCH |
| `nwa/r4-g0/rewrite-vs-880` full / half | 12 / 12 | 12 / 12 | MATCH / MATCH |
| `nwa/r6-g0/today-vs-880` full / half | 11 / 12 | 11 / 12 | MATCH / MATCH (880 group 0 uses our form at R6) |
| `nwa/r6-g0/today-vs-864` full / half | 11 / 12 | 12 / 12 | **BEAT by 1** / MATCH |
| `nwa/r6-g0/rewrite-vs-880` full / half | 12 / 12 | 11 / 12 | LOSE by 1 / MATCH (against the 880's dual-arm group) |
| `nwa/r15-g1/today-vs-880` full / half | 11 / 12 | 12 / 12 | **BEAT by 1** / MATCH |
| `nwa/r15-g1/today-vs-864` full / half | 11 / 12 | 12 / 12 | **BEAT by 1** / MATCH |
| `nwa/r15-g1/rewrite-vs-880` full / half | 12 / 12 | 12 / 12 | MATCH / MATCH |

[M] Every program is executed and checked, and each count is the CP-SAT optimum of that program's own operation graph with its scratch placement fixed (status OPTIMAL in every row). The interface is defined under [The rungs](#the-rungs).

- **Native-today never loses.** In one group with nothing else competing, our pack-XOR form is one cycle *shorter* than the public form after the hash output arrives. The reason: the branch bit arrives one cycle after the hash output. Our form XORs both arms with the state while the bit is still being computed, and its only flow op is the last step. The public form selects first, which needs the bit, and then XORs. With two selects on one FLOW slot, that is 12 cycles against our 11. On the half machine both forms take 12. **No compiler deficiency shows at fragment scale.**
- **Native-with-rewrite matches the public form exactly.** It has the same operation graph, the same issue vector (16/0/8/0/2) and the same optimum. It is hand-written, because no compiler path emits it yet (see [Native-with-rewrite](#native-with-rewrite-what-the-compiler-lacks)).
- **The lever is resources, not latency.** Per site, the rewrite costs −8 ALU lanes and +1 FLOW, and one more operation between the hash output and the next hash input. A single-group fragment cannot show a lane saving. The whole-kernel question is the [joint budget](#joint-budget-for-stage-1) below.

## How the public kernels select once

[M] `scripts/research/child_select_consumer.py` traces the executed tape and, for every group and round, takes the consumer slice. The slice runs from the packet data to the round-r hash input of the group's 8 lanes, plus the round r−1 root XORs that read the same loads. The pointers, the incoming states and the bits are live-ins. The counts below are executed slots per group (seed 123). Depth is the number of operations on the longest path from the incoming state, or from the branch bit, to the hash input.

| Kernel | Round | Groups | ALU/VALU/LOAD/STORE/FLOW | Lanes | Depth from state | Depth from bit | Form |
|---|---:|---:|---|---:|---:|---:|---|
| 895 | 4, 6, 15 | 32 each | 24/0/8/0/1 | 24 | 2 | 1 | pack-XOR: 8 roots, 16 arm XORs, 1 vselect |
| 880 | 4 | 32 | 16/0/8/0/2 | 16 | 1 | 2 | overlap: 8 roots, 2 half-used vselects, 8 XORs |
| 880 | 6 | 13 | 24/0/8/0/1 | 24 | 2 | 1 | like ours |
| 880 | 6 | 15 + 4 | 8/1/9/16/0 or 16/0/9/16/0 | 16 | 1 | 0 † | memory route: 16 bit-addressed scalar stores, 1 reload, 1 XOR |
| 880 | 15 | 23 | 16/0/8/0/2 | 16 | 1 | 2 | overlap |
| 880 | 15 | 5 | 16/0/9/16/0 (or 8/1/…) | 16 | 1 | 0 † | memory route |
| 880 | 15 | 4 | mixed (one group 24 + 1 VALU; one 22 lanes with 2 multiplies) | 8–32 | | | lane-level variants |
| 864 | 4, 6, 8, 15 | 30–32 each | 16/0/8/0/2 | 16 | 1 | 2 | overlap |
| 864 | 15 | 2 | 16/0/10/16/1 or 8/1/10/16/1 | 16 | 1 | 2 | transpose through 8 stores + reload |
| 865 | 4, 6, 8, 15 | 27–32 each | 16/0/8/0/2 | 16 | 1 | 2 | overlap (3 groups at R4 route through memory) |
| 861 | 4, 8, 15 | 26–30 each | 16/0/8/0/2 | 16 | 1 | 2 | overlap |
| 861 | 6 | 32 | 8/1/9/12–21/0 | 16 | 1 | 0 † | wide-store mux: 8 scalar stores + 4–13 VSTOREs, 1 reload |

† The bit reaches these forms only through store addresses. The census does not follow address edges, so the bit-to-hash path really goes bit → address select → store → reload → XOR.

- **Overlap form.** Used by 880 R4/R15 and by every round of 864, 865 and 861.
  - Each parity stream issues its four record loads at window offsets 0, 2, 4 and 6. Each load leaves its two children at words 0 and 1, and its root at word 2. The root XOR reads word 2 in the same bundle in which the next load overwrites it.
  - One vselect per stream on the shifted views `window+1` / `window`, with the condition at `bits+p`. Only the even lanes are used.
  - One scalar XOR per lane with the incoming state.
  - Cost: **16 ALU + 8 LOAD + 2 FLOW per group**.
  - Our pack-XOR is 24 ALU + 8 LOAD + 1 FLOW. It is the same loads plus a transposition through scalar ALU ([shallow-overlap-consumer.md](../studies/shallow-overlap-consumer.md)).
- **Memory route.** Used by 880 R6 groups 5–7 and 16–31 and five R15 groups, and by 861 R6.
  - Each lane stores both children with scalar stores. The bit chooses the addresses: one store lands in the lane's bank slot and the other goes to a sink (memory word 0 in the 880, which clobbers the header). One vector reload then reads the selected children, and one XOR follows.
  - The census finds one address vselect per group on the store-address path. In the 880 the same address vectors also route the R7 grandchildren, so this flow is shared with the R7 bank.
  - Cost: **16 lanes, +1 LOAD, +16 STORE, FLOW unchanged** relative to ours.

## The rungs

**Interface** (`nwa/<site>/<native>-vs-<reference>/<machine>` in [`scripts/reduced_ladder.py`](../../scripts/reduced_ladder.py), family `nwa-child-select`):
- Per lane i of one group: live-ins P[i] (record address), S[i] (round r−1 state), T[i] (round r−1 hash output) and B[i] (branch bit).
- Outputs: X[i] = S[i] ^ root(P[i]), and Y[i] = T[i] ^ child(P[i], B[i]), which is the round r hash input.
- The record layout and the placement of live-ins and outputs belong to each lowering.
- T is released at cycle 8 and B at cycle 9 (one AND later). The 8 loads and root XORs can go first, as in the kernel.
- Without release times every form is load-bound: 6 cycles for ours and 7 for the overlap form on the full machine, 10 for both on the half machine. The ladder rows use the release times.

**Programs:**
- `today`: the graded 895 tape slice.
- `880`, `864`: the public tape slices, the same group and round.
- `rewrite`: [`child_select_fragment.rewrite_program`](../../scripts/research/child_select_fragment.py). It is the overlap form written from scratch on our child-first record order `[child0, child1, root]`, which the compiler already emits as `packet_layout: child-first`, with its own scratch map.

**Checks:**
- Every tape slice is replayed alone from the full run's live-in values and memory. Each of its operations must write exactly what it wrote in the full run (seed 123), compared on the words that are later read or are outputs. So the slice's outputs are the hash inputs that [public_hash_trace](public-hash-traces.md) matches.
- The CP-SAT-retimed program must write the same values as the original order, on the real live-ins and on up to 64 perturbations of every non-pointer live-in.
- The rewrite is checked against the semantic formulas on random tables, pointers (disjoint and aliased), states and conditions.
- **Sites.** R4 group 0, R6 group 0 and R15 group 1 run. The memory-route forms, and the R15 groups whose scratch words are reused by other code inside the slice window (for example groups 0, 2, 3 and 8 on the 880), are rejected by the harness. That is a harness limit (no store support, no live-in renaming), not a property of the forms.

The 864 and 865 consumers are the same op graph as the 880's at R4. The `rewrite` rows therefore stand for any of them.

## Why pack-XOR exists, and what reversing it gives back

`pack-xor` (commit `2560adb6`, [packet-consumer-xor.md](../studies/packet-consumer-xor.md)) did not introduce XORing both arms for the critical path.
- **Before it.** A packet child select assembled both arms with eight scalar copies each. Each lane's record sits in its own VLOAD destination, and a vselect needs lane-aligned arms. One vector XOR followed the select.
- **The fusion.** `pack-xor` turned the 16 copies into 16 XORs with the incoming state and deleted the vector XOR: −8 lanes per site. That took the 950 plan to 942.
- **Its shape.** The XOR-before-select order is the R18 shape (`v ^ sel(c,a,b) = sel(c, v^a, v^b)`, proved). It is one operation shorter from the hash output when the bit is late, which is exactly what the fragments measure.

The overlap form removes the transposition itself: the load placement does it for free. Against pack-XOR it gives back three things:
1. **One FLOW per site** (two half-used selects instead of one).
2. **One operation of latency after the hash output** at that round, because the bit gates the select and the XOR follows. R19 (early branch bit, proved) would cancel that, but it costs two vector ops (16 lanes) per site ([CRITICAL_PATH.md](../CRITICAL_PATH.md#early-branch-bits-for-load-addresses)), more than the 8 lanes saved. Accept the latency instead, and avoid R15 (the drain) where possible.
3. **Placement freedom.** The windows must overlap at stride 2. The root read must not come later than the next load of its stream. The odd select lanes are dead. The scratch span does shrink, from 64 words per group to 28 ([shallow-overlap-consumer.md](../studies/shallow-overlap-consumer.md)).

## Native-with-rewrite: what the compiler lacks

The compiler emits child-first records already (the 896-cycle control in [child-first-half-select.md](../studies/child-first-half-select.md)). It cannot emit the overlap form, for these reasons:
- **Scratch allocation** treats every VLOAD destination as an independent 8-word value. It cannot place four loads at stride 2 in one 14-word window.
- **The dependence model** has no zero-latency read-before-overwrite edge from the root XOR to the next load of its stream.
- **Select lowering** has no form that reads shifted views (`window+1`, `bits+p`) and leaves dead odd lanes.

The research lowerer `packet_half_select refine` splices this form into a *fixed* native calendar. It proves per group, and it costs 1–2 parent bundles (898–900 cycles). With ALU capacity and parent lifetimes relaxed, all 32 R15 groups fit. Those are splice limits, not limits of the form.

The fragment rows show that once emitted, the form costs exactly what the public kernels pay. **The deficiency to fix is the allocator and scheduler integration**, not the form.

## Joint budget for Stage 1

[B] Per site (one group in one of rounds 4, 6 and 15; 96 sites), relative to pack-XOR:

| Form | Lanes | FLOW | LOAD | STORE | Latency after the hash output |
|---|---:|---:|---:|---:|---:|
| Overlap (880 R4/R15, 864) | −8 | +1 | 0 | 0 | +1 operation |
| Memory route (880 R6) | −8 | 0 † | +1 | +16 | +1 to +2 operations (through store and reload) |

† The data vselect becomes an address vselect (one measured per group).

The graded 895 issues FLOW 846, LOAD 1,684 and STORE 1,087. At a target of T cycles the capacities are FLOW T, LOAD 2T and STORE 2T.

| Target | Overlap sites without other changes | Route sites (LOAD / STORE limit) | Sites total | Lanes saved |
|---|---:|---:|---:|---:|
| 880 | 34 | min(76, 42) = 42 | 76 | 608 |
| 876 | 30 | min(68, 41) = 41 | 71 | 568 |

876 is the lane floor after all 768 lanes come out (52,502 / 60 = 875.03).

To use all 96 sites in the overlap form, FLOW has to come down. We issue 158 more address vselects than the 864. Per group, by round:

| Round | Ours | 864 | What ours computes | 864's replacement | Flow freed if replaced |
|---|---:|---:|---|---|---:|
| R3 | 3 (94) | 2 (64) | `sel(b0, sel(b1,c,c), sel(b1,c,c))` and FMA(b2) | `FMA(sel(b0,·,·), −(1+b2), sel(b1,·,·))`: bilinear record placement | 32 |
| R14 | 3 (96) | 2 (64) | the same d3 tree on the revisit | the same | 32 |
| R8 | 3 (96) | 0 | the d8 gather-address tree on b5, b6 | the d8 node comes from the d7 packet (W5), or a bilinear R8 address | 96 (W5) or 32 |
| R7 | ≈3 (93) | 2 (64) | grandchild-bank addresses | d5 anchor field (W5) | 29 |
| R10 | 1 (32) | 0 | d10 window address | — | (not matched) |
| R9 | 1 (32) | 3 (96) | | 864 spends 64 more here | −64 |

- **Lane-neutral funding.** The R3 and R14 rows each replace one vselect with the same FMA's signed-offset form. The identity is placement-dependent, like NW-C: the 8 addresses `C_{b1} − A_{b0}(1+b2)` must be distinct record positions. The Z3 proofs are in draft PR #244: R31 for the parity half, `lazy | 0xFFFFFFFE = −(1+b)`, and R29 for the four addresses being distinct under stride conditions. That the table places each record at its address is still the emitter's obligation.
- **What funding buys.** The R3 and R14 rows alone free 64 FLOW, which is enough for all 96 overlap sites at 880: 846 + 96 − 64 = 878. At 876 the R8 row is also needed (846 + 96 − 96 = 846, or less with W5).
- **Recommended Stage 1 order** [I]:
  1. R4 overlap (32 sites, +32 FLOW, within the current slack at 880).
  2. R6, overlap or memory route.
  3. R15 last. It sits in the drain (W2), where one more operation of latency is most likely to cost a cycle.

None of this is end to end. The rungs are measured. The budget is arithmetic on measured counts. No kernel has been built.

## Loaded rungs: where lanes bind

The one-group rungs above measure latency. The lever is capacity, so these rungs run the consumer for many groups at once, inside the work that surrounds it in the kernel.

**The chain, per group.** Two load-free hashes (rounds 1 and 2) and the R3 record address feed the consumer. The next hash consumes its output. The two-site version adds the R5 address, the R5 root XOR, the R5 hash, the R6 consumer and the R6 hash.

**The forms.** Each one is written as a program at this shape ([`child_select_loaded.py`](../../scripts/research/child_select_loaded.py)):

| Program | Consumer | Address |
|---|---|---|
| native-today | pack-XOR | our addresses: 3 vselects + FMA at R3; 2 FMAs + 1 vselect at R5 |
| rewrite-overlap / 880-form | overlap at every site | ours (the 880's R3 address is the same) |
| 864-form | overlap | bilinear addresses (R31, R29: 2 vselects + FMA at R3; 1 vselect + 1 FMA at R5) |
| native-route6, rewrite-route6, 864-route6 | the 880's bit-addressed memory route at R6; pack-XOR, overlap, overlap respectively at R4 | as the first part of the name |

**The measure.** The rung measures the steady state with blocks of 8 groups. The initiation interval (II) is the number of cycles one more block adds, in executed bundles: 32 groups against 24.
- [M] Every shiftable vector op may run as 8 scalar ALU lanes, as the machine allows. With no deadline on a block, II is feasible exactly when each engine's per-block demand fits II cycles. So **each II below equals its program's capacity floor, and is therefore optimal for that program.**
- [M] The packing is constructed, unrolled to 24 and 32 groups, executed on the frozen simulator (whose slot limits hold across overlapping blocks) and checked lane by lane against a Python oracle.
- Scratch is enlarged, so placement does not bind.

**FLOW background ("bg").** The fragment alone has less FLOW per cycle than the kernel. The "bg" rows add vselects per group until native's FLOW share is the graded 895's (846/895): 2 per group for one site, 3 for two sites. These stand for the cached-level selects and the other address selects.

| Cycles per 8 groups | native-today | rewrite-overlap (= 880 form) | 864-form | native-route6 | rewrite-route6 | 864-route6 |
|---|---:|---:|---:|---:|---:|---:|
| 1 site (R4), no background | 50 | **48** | **48** | | | |
| 1 site (R4), kernel FLOW share | **50** | 56 (FLOW-bound) | **48** | | | |
| 2 sites (R4, R6), no background | 78 | **76** | **76** | 77 | **76** | **76** |
| 2 sites (R4, R6), kernel FLOW share | 78 | 88 (FLOW-bound) | 80 | 77 | 80 | **76** |

Ladder rungs `nwa-loaded/*` give these as verdicts. Native-today against the 880/864 forms:
- **Where lanes bind (no background): native-today LOSES by 2 per 8 groups**, at one site and at two. Native-with-rewrite MATCHES. This is the expected gate outcome.
- **At the kernel's FLOW share, the plain overlap form loses.** It is FLOW-bound, so native-today BEATS the 880 form by 6 and the two-site 864 form by 2.
- **What still beats native at the kernel's FLOW share** (per 32 groups):
  - **864-route6** wins by 8 cycles: bilinear addresses free FLOW for overlap at R4, and R6 routes through memory.
  - **native-route6** wins by 4 cycles. It changes only R6, to the bit-addressed memory route, which adds no FLOW: it trades 8 lanes per group for +1 LOAD and +16 STORE.

So the per-site menu matters more than any single form: overlap where FLOW is funded, route where LOAD and STORE have room, dual-arm otherwise.

## Memory-route rung, and the tape-slice harness

[M] The bit-addressed route has an executed, checked rung in the loaded harness (`native-route6`, `rewrite-route6`, `864-route6`).
- Per lane it issues an unconditional store of child 1 to the lane's bank slot, then a store of child 0 to `vselect(bit, dump, slot)` ordered after it, then one vector reload and one XOR.
- **Dump word: graded-only vs frame-safe.** The 880 dumps into memory word 0, the header. That is legal on the graded contract and illegal under the strong frame. A frame-safe variant puts the dump word inside the disposable index array. Both variants cost the same: the dump is one address constant (the rung uses a word outside every protected region). Whether native kernels may use graded-only techniques is open with the user.

The tape-slice harness (`child_select_fragment.py`) still cannot replay the 880's own route slices or slices whose input words are reused. Two reasons:
1. **Stores.** [`reduced_exact.extract`](../../scripts/research/reduced_exact.py) models scratch operations and read-only loads only. A route slice stores to addresses that depend on the bit, so replaying it alone needs memory ordering edges. Either keep the original store/load order (sound and conservative) or use the Z3 alias edges of `verification/memory_alias.py`. The live-in memory image must also include the bank's earlier contents.
2. **Reused input words.** Slice operations carry absolute scratch addresses. When other code writes a live-in word between two slice reads (880 R15 groups 0, 2, 3 and 8), the slice cannot run alone without renaming that word, or without injecting each outside write as a `const` load of the value the full run wrote (a context op excluded from the counts).

Neither is implemented. The generated rung covers the form itself.

## The compiler already emits the overlap form

[Native-with-rewrite](#native-with-rewrite-what-the-compiler-lacks) above was written before this check. **The three pieces exist on main** (commit `84ed8ecb`, "Compile demanded child lanes from overlapping packet loads", and `efb42e79`, its port to the four-pointer base):

| Piece | Where | Proof obligation |
|---|---|---|
| Overlap-aware load placement | `address_assign.rs::assign_packet_windows` reserves a 14+parity-word window in the allocation's word-time holes; `PacketSelect::arm_bases` checks each packet sits at `left + parity + 2i` | every packet at its offset; nothing else lives in the window over its span |
| Zero-lag read-before-overwrite edge | `packet_select::scratch_edges` emits WAW (lag 1) between successive packet loads and WAR (lag 0) from each field read to the load that overwrites it. `compute_deps.rs` feeds them to scheduling, the same `MemEdgeKind` as `memory_deps.rs` (WAR latency 0 because the machine reads before it writes) | it rejects a field read after its overwrite, a read of a whole overlapping packet, and any reader of an undemanded (odd) select output |
| Select on shifted views | `Opcode::DemandedPacketSelect`, lowered in `address_assign.rs::lower_ssa_op` to one `vselect` on `arm_bases`; emitted by `ssa_emit.rs::emit_packet_child_xor` | only the demanded lanes are observed (the dead-output check above) |

- **The option.** `--packet-strided-site ROUND GROUP 2` (plan field `packet_strided_selects`), with `packet_layout: child-first`. Parity 0 or 1 uses the demanded select for one stream and scalar flow selects for the other, so use 2.
- **Measured so far.** `compiler-frontier-closeout.md` measured the form at D8 in the four-pointer family: 512 copy lanes removed for 32 FLOW, with strict grading and replay passing.
- **The smallest step that should yield the loaded-rung MATCH is not new code.** It is a build of the graded plan with child-first records and R4 sites chosen by the budget. That needs a build slot.
- **What is missing:**
  - the bilinear address form (NW-C; Z3 in #244), which is what pays for the overlap FLOW;
  - the bit-addressed memory route. The existing `child_arm_banks` (pack-XOR banks, `fa84a8b2`) stores packed arms to a bank and reloads them, but still selects with a vselect;
  - Stage 1 choice among dual, overlap and route per (round, group).
- **Piece one (coded, no build).** [`choose_child_select_sites.py`](../../scripts/research/choose_child_select_sites.py) fills the sites R4 → R6 → R15 by the joint budget and prints the build options for the overlap sites, plus the route sites that cannot compile yet.
  - At 880 with no funding: 34 overlap sites and 42 route sites, giving 52,662 lanes.
  - At 880 with the R3 and R14 bilinear funding: all 96 overlap sites, giving 52,502 lanes and FLOW 878.

## Per-site policy: where the 880 keeps both arms

Hypothesis: Stage 1 should keep dual-arm where the chain is critical and FLOW is short, and that is why the 880 keeps it in 13 R6 groups.

**The data rejects it** [M] (`child_select_consumer` slices, seed 123):
- The 880's dual-arm R6 groups (0–4, 8–15) are its *early* groups. Their R6 hash inputs are ready at cycles 81–348, and they finish with a median 78 cycles to spare (minimum 42).
- Its memory-route groups (5–7, 16–31) are the late ones, with median slack 10 and minimum 1.
- FLOW is busy in all 7 cycles around every R6 site in both sets. Over the whole run LOAD, FLOW and pooled lanes are 99–100% busy in every 80-cycle window up to cycle 720.

So the 880's split is not local criticality (measured on the tape, seed 123: dual-arm median slack 78 cycles, minimum 42; route median 10, minimum 1). It is a global resource balance, where the number of route sites is limited by the spare LOAD and STORE capacity. In this sample the route sites are also the late groups, which are on the critical path. **The policy to record:** choose site forms by the joint budget. Use latency (dual-arm saves one operation after the hash) as a tiebreak for groups on the tail, not as the primary rule.

## Prior evidence, build plan and the route lowering

**Is a build new information?** Yes. No recorded *full rescheduled* build of the graded 895 plan has demanded packet selects (overlap) at R4 or R15 chosen by a joint budget. What exists:
- **Fixed-calendar splices** into existing tapes, all one or two groups at R15 and none rescheduled:
  - 902: R15 group 3 fit with no gain; R15 group 1 was infeasible on FLOW and ALU (`docs/PROGRESS.md`);
  - child-first arms: +2 bundles per window, 896 → 898 and 900 (`fixed-header-child-routing.md`, `child-first-half-select.md`).
- **The one-arm memory bank** at R15 group 31: 896 cycles (`packet-child-arms/README.md`).
- **Count projections:** all 64 shallow sites leave a 41.75-equivalent shortfall at 902, with FLOW for 2 spare; 50 groups fit at 860.
- **D7/D8 strided readout builds** in the four-pointer family, both 979. Those apply to that family, not to this plan.

What the budget does differently:
- the sites are rescheduled by the greedy instead of spliced;
- the count follows the FLOW budget (34 at 880), R4 first;
- R6, where the compiler's demanded select is ineligible (three-level packets), takes the FLOW-free route instead of overlap.

**Build script.** [`build_child_select_sites.py`](../../scripts/research/build_child_select_sites.py) builds one dose-response session. The variants:
- `control`;
- `child-first` with no sites (the layout alone, 896 in earlier measurements);
- `least-contended-8` and `-16`: on the 895 these are R15 groups 23–31, i.e. the drain;
- `r4-8` and `r4-16`;
- `budget-34`;
- `route6-8`, `-16`, `-32`, which need the route lowering below to compile.

Each variant rematerialises the address forms and records cycles on both layouts, strict, PROVED, temporal SSA equivalence against the control, issues, peak scratch and the first diverging bundle. Treat ±1 cycle as noise.

**Route lowering (coded, not built).** `pack_xor.rs`, `child_arm_banks` mask `4` (`ROUTE_MASK`), with config validation updated. At a pack-XOR site:
- it builds (or reuses, per bank and sink pair) two 8-word address vectors over leased disposable windows;
- it replaces the data select with `vselect(cond, bank, sink)` on addresses;
- per lane it stores the false-arm word to the bank word, then the true-arm word to the selected address, with memory location `Pair{bank+i, sink+i}`, so the lanes never alias;
- it reloads the bank as the selected vector and keeps the original vector XOR.

The dump words are in the disposable index or value arrays (frame-safe). The header variant (graded-only) would need a cross-region location, which `MemOffset::Pair` cannot express, so it is not implemented. Under contract-spec's input-overwrite contract (`solver.memory_contract.MemoryContract`; Rust `kernel_builder::memory_contract`), the route as written stays legal under `frame-preserving`: it writes only leased `indices` and `values` windows, and frame-preserving allows overwriting indices under values-only. When the Rust contract (#263) lands, the route's window choice should keep a window only if `spec.memory_contract.may_write(memory_contract::benchmark::INDICES)` (or `VALUES`). A header-sink variant, if ever added, must be gated by `may_write(benchmark::HEADER)`, not by an ad hoc flag. Every NW-A result is frame-preserving. The unit test `routed_child_arms_select_by_store_address_and_preserve_the_image` passes, locally (`./scripts/test.sh rust-shallow -- pack_xor`) and in CI. The pack-XOR summary now reports routed sites separately ("N banked, M routed"). That wording change, and the two test assertions on it, are not compiled locally; CI checks them. The chooser now prints route rows as `child_arm_banks` options.

## Session results (16 rounds, slot B, 2026-12-01)

**Protocol.** `scripts/research/nwa_session.py` builds every arm over the greedy neighbourhood of #261: 16 settings, justified and not. Every build is PROVED and PASSED. Each arm's best kernel also passes `check_upstream.sh --strict` and the frame-preserving contract check (`memory_contract_report`, #262). A variant pays only if its minimum beats the control's.

**Control.** Reproduces 895 exactly: file sha256 `44c955ec…`, instruction-list sha256 `fcf048e9…`, the same tape under two digests. Neighbourhood: 895 ×3, 896 ×4, 943, plus the unjustified points.

| Arm (895 plan) | Min | Lanes at the plan point | Verdict |
|---|---:|---:|---|
| child-first layout, no sites | 896 | 53,270 | loses (the layout alone) |
| r4-8 / r4-16 | 895 / 895 | 53,206 / 53,142 | equal min, lanes banked |
| least-contended-8 (R15 groups 24–31) / -16 | **894 / 894** | 53,206 / 53,142 | **pays** |
| budget-34 (all R4 + 2 R15) | 903 | 52,998 | loses |
| route6-8 / -16 / -32 | 932 / 933 / 988 | 53,223 / 53,159 / 53,031 | loses badly; route6-32 exceeds scratch at inflation 0.98 |

**Stacked on W2's header-read + pointer-increments** (#252 at `7181b85e`, both rules appended last). **#252 is not merged**, so the 893, its 894 control and the cached-pair row (built with #257, also unmerged, merged locally) come from unmerged branches. The 893 kernel exists only in `~/.cache/anthropic-perf-eval/frontier/893-nwa/`, not in the repository. The base plan is `docs/studies/stage1-portable-address-902-plan.json` with `execution_contract: graded` and address forms `aa` + 30×`b`. That is the build that gives the 895 (`verify_address_execution_contracts.py`; plan-point control instruction-list sha256 `fcf048e9…`). The README in the frontier directory records the plan file and the hashes.
- Control: min 894 (×2).
- With least-contended-8: **min 893** (×3, at plan, stagger8 and gif24; 894 ×4). It PROVES, PASSES, passes strict (CYCLES 893) and the frame-preserving check, and is temporal-SSA-equivalent to its control. 53,204 lanes, peak 1,515, sha256 `e7f2c8d7…`. Saved in `~/.cache/anthropic-perf-eval/frontier/893-nwa/`.
- Adding cached-pair broadcast (#257, merged locally) as well: control 894, variant 893 ×1. No better than the stack without it.

**Whole-kernel FLOW budget is necessary, not sufficient (budget-34).**
- The joint budget allows 34 overlap sites at 880. Yet putting all 32 R4 groups and 2 R15 groups in the overlap form costs 8 cycles (903) while saving 272 lanes.
- FLOW is busy in every one of the first 320 cycles in the control, in budget-34 and in r4-16 (40/40 in each 40-cycle window).
- Across the span of the R4 child selects (cycles 66–719, with 20 cycles of lead), the control has 12 idle FLOW slots out of 674. Budget-34 has none (674/674).
- So the 32 extra R4 selects have no local FLOW to land in and push the wavefront later. The few profitable sites are in the drain (R15 groups 24–31), where FLOW has slack.
- Stage 1 must price FLOW per window, not per kernel.

**The memory route, as built, loses: measured cause and the corrected rung.** Read from the kept 16-round route6-8 kernel at the plan point (944 cycles), with `child_select_consumer` slices of R6 groups 24–31:
- **One shared bank.** Every routed group's stores and reload use the same bank words, from 2310 (the start of the values array). The groups' reloads come out serialised about 25 cycles apart: cycles 632, 659, 684, 708, 733, 757, 783 and 804. Each group's 24–25 slice stores span about 33 cycles.
- **STORE saturation.** STORE is 80/80 busy in each 40-cycle window over cycles 680–800. The routed groups' 16 stores land in the window where the R7 grandchild bank issues its 1,024 scalar stores.
- **Scratch.** route6-32 exceeds the scratch budget at inflation 0.98 (peak 1,544): the shared address vectors stay live from the first routed site to the last.

The loaded rung said route at R6 beats native (77 against 78 per 8 groups) because it modelled none of this: STORE had no other demand, and each group had its own bank. The rung now takes a STORE background (`--store-background`, 12 stores per group for the kernel's STORE demand around R6) and a shared-bank recurrence (`--shared-bank`: the routed groups of a block serialise, 8 cycles each: 16 stores at 2 per cycle, with the next group's stores allowed in the bundle of the reload because a memory WAR edge has latency 0).
- With these, every route form is STORE-bound at **112 per 8 groups, against native's 78**: the loss the builds showed. The STORE bound binds before the bank recurrence (64).
- The ladder now carries this as `nwa-loaded/2site/bg3s12/*`, where the route rows LOSE by 32. The older `bg0`/`bg3` rows stay for comparison.

**Rotating banks (#277: compiles and its unit test passes in CI; not measured).** `pack_xor.rs` now rotates routed sites over up to `ROUTE_BANKS = 4` mutually disjoint (bank, sink) window pairs: site k uses pair k mod 4 when that pair is still leased at the site. Consecutive routed groups therefore no longer wait on one bank. Costs:
- **Scratch:** two 8-word address vectors per pair, held from the pair's first routed site to its last. With 4 pairs that is 64 words, against an 895 peak of 1,533 out of 1,536. That is the binding risk: route6-32 already exceeded scratch with one pair.
- **Memory:** 16 words per pair (bank + sinks), so 64 words of the Indices + Values span. W3/W5's occupancy (#259, `span_occupancy.py`) has the 895 at 253 of 256 Indices words and 27–32 Values words occupied mid-kernel, about 230 free, so the leases fit, in Values.
- **Contract:** Values is writable under frame-preserving, and so is Indices under values-only. The Rust `may_write` filter (#263) will be added when it lands.
- **STORE:** rotation does not reduce the 16 stores per routed group. Under the kernel's STORE share around R6–R7 the as-built rung still has the route STORE-bound (112 per 8 groups). So the route should be priced into windows with spare STORE (the windowed chooser), not into R6.

Rotating banks are not yet measured. Even with them, the route pays only where STORE has room, and that is not around R6–R7 in our 895, where the grandchild bank already saturates STORE.

**Reduced shapes** (`scripts/research/nwa_small.py`; the 895 plan cut to its first N rounds, with the deep pointer and address carries switched off):

| Rounds | Control | r4-8 | r4-16 | r4-32 | route6-8 / -16 / -32 |
|---|---:|---:|---:|---:|---|
| 6 | 351 | **350** | **349** | **347** | (no R6 site) |
| 8 | 594 | 598 | 598 | 598 | 658 / 722 / 850 |

- **At 6 rounds the compiler's overlap choice pays monotonically:** −1 cycle per 8 sites, about the loaded rung's "lanes bind" prediction (−2 per 8 groups).
- **At 8 rounds any R4 overlap costs a flat +4.** The cost is the same at every dose, which points to the child-first layout change rather than the sites: at 16 rounds the layout alone costs +1. A layout-only arm at 8 rounds would separate the two; not yet run.
- **The memory route loses at 8 rounds** for the serialisation reason above, which contradicts the loaded rung. The rung assumed each group has its own bank.

## Stage 1 design note: price FLOW and STORE per time window

Both negatives say the same thing:
- **budget-34:** the whole-kernel FLOW budget says all 34 overlap sites fit at 880, and the build lost 8 cycles.
- **The route:** STORE has 673 slots to spare over the kernel, and the route lost because STORE is saturated where the route sites sit.

Stage 1 must price these engines per time window of the control's calendar.

**Window width, measured on the control's 895 calendar.** For each site set, the worst window's overload is the number of added child selects in a window of W bundles minus the FLOW slots the control leaves idle there. The control has 49 idle FLOW slots in all. The table gives the worst overload, and the measured 16-round minimum in brackets:

| W | least-contended-8 (894) | least-contended-16 (894) | r4-8 (895) | r4-16 (895) | budget-34 (903) |
|---:|---:|---:|---:|---:|---:|
| 8 | +2 | +2 | +1 | +2 | +2 |
| 16 | 0 | +1 | +1 | +4 | +4 |
| 32 | −2 | +1 | +1 | +5 | +5 |
| 64 | −5 | +1 | +1 | +7 | +7 |
| 895 (whole kernel) | −7 | −7 | −36 | −33 | −9 |

- **With W between 24 and 64**, the rule "overload ≤ 0 in every window" admits least-contended-8 (it paid) and rejects r4-8, r4-16 and budget-34 (no gain or a loss).
- **One miss:** least-contended-16 is +1 over and still paid 894.
- **Magnitude does not predict loss size:** r4-16 and budget-34 are equally over (+5 at W = 32) but tied and lost 8 respectively.
- **The whole-kernel budget (last row) admits everything,** which is the failure the builds showed.

**Chooser.** `choose_child_select_sites.py --kernel CONTROL.kernel.json --window 32` now adds sites in order of local contention while every 32-bundle window stays within its idle FLOW. On the 895 it picks 16 sites:
- R15 groups 24–31, 16, 17, 21 and 22;
- R4 groups 30, 31, 29 and 21.

This set has not been built. The same windowing applies to STORE for the route; the route's sites around R6–R7 have no window with spare STORE.

**Rungs.** The `bg0`/`bg3` loaded rows are labelled the route's **design target**: a bank per routed group, STORE otherwise free. The `bg3s12` rows are **as built**: shared bank plus the kernel's STORE share. There the route LOSES by 32, as the kernel does.

## Reproduce

```sh
# census of every consumer form (about 2 s per kernel)
uv run python -m scripts.research.child_select_consumer graded.kernel.json \
  artifacts/public-kernels/{880,864,865,861}.kernel.json --rounds 4 6 8 15 --markdown
# four programs at one site, all-ready and late (T at 8)
uv run python -m scripts.research.child_select_fragment --native graded.kernel.json \
  --public artifacts/public-kernels/880.kernel.json artifacts/public-kernels/864.kernel.json --round 4 --late 8
# the rungs (graded kernel at artifacts/address-contracts/graded.kernel.json, sha256 44c955ec...)
uv run python -m scripts.reduced_ladder --prefix nwa/
uv run python -m scripts.research.child_select_loaded --steady 8 --groups 24 32 --sites 1 2 [--flow-background 2|3]
uv run python -m scripts.reduced_ladder --prefix nwa-loaded/
uv run python -m scripts.research.choose_child_select_sites --target 880 [--flow-funding 64] [--no-route]
uv run pytest -q tests/test_child_select_fragment.py -m "deep or not deep"
```
