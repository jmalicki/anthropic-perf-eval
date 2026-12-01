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

- **Lane-neutral funding.** The R3 and R14 rows each replace one vselect with the same FMA's signed-offset form. The identity is placement-dependent, like NW-C: the 8 addresses `C_{b1} − A_{b0}(1+b2)` must be distinct record positions. The Z3 proofs are in draft PR #244: R28 for the parity half, `lazy | 0xFFFFFFFE = −(1+b)`, and R29 for the four addresses being distinct under stride conditions. That the table places each record at its address is still the emitter's obligation.
- **What funding buys.** The R3 and R14 rows alone free 64 FLOW, which is enough for all 96 overlap sites at 880: 846 + 96 − 64 = 878. At 876 the R8 row is also needed (846 + 96 − 96 = 846, or less with W5).
- **Recommended Stage 1 order** [I]:
  1. R4 overlap (32 sites, +32 FLOW, within the current slack at 880).
  2. R6, overlap or memory route.
  3. R15 last. It sits in the drain (W2), where one more operation of latency is most likely to cost a cycle.

None of this is end to end. The rungs are measured. The budget is arithmetic on measured counts. No kernel has been built.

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
uv run pytest -q tests/test_child_select_fragment.py -m "deep or not deep"
```
