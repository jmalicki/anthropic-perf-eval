# D5–D10 interface costs on portable and fixed 895

The sampled public 861 and 864 paths need 256 true D8 states and 256 true D9 states. The portable 895 budget already pays for the D9 conversion in its retained D10 gather. The fixed-header budgets remove both conversions with the deep region. Reusing the native restorations adds **256 arithmetic lanes on portable and 512 on either fixed arm**. The D10 payload reader can accept the donor's unchanged physical address with **zero additional issue slots** on both layouts. This endpoint has a pinned-calendar replay with externally supplied raw addresses. The deep and late replacements have no combined schedule.

## Hash state

Let `C5` be the last hash constant, `E` the last FMA result and `L = E ^ (E >> 16)`. The native hash regions produce `L`. Both public paths consume `L` from D4 through D7 and consume `L ^ C5` from D8 and D9. Every D8 true word reaches the next hash through a raw-node XOR and reaches the address side through its true low bit. Both donors read all 256 selected D9 nodes from original tree memory, lane 3 of a VLOAD, on every audited path. All 256 true D9 words reach the D10 raw-node XOR, and their true low bits also feed the terminal address FMAs. Each donor supplies its true outputs using `(E ^ C5) ^ (E >> 16)`. The earlier warm cut stops at these hash outputs and includes zero of the public `E ^ C5` issues.

The original cut verifies each hash-input FMA. The boundary trace binds each native tail and its users to physical scratch versions and SSA owners. The table shows item 0. The receipts contain all 256 lanes at each interface. The same retained initial constant, or its existing broadcast, feeds each native restoration. It contributes zero marginal LOAD or broadcast issues.

| Native cut | D8 lazy tail → true restoration | D9 lazy tail → true restoration | Added D8 / D9 lanes |
|---|---|---|---:|
| Portable, either ABI | SSA 8211 → 8374, replaced | SSA 9175 → 9338, retained | 256 / 0 |
| Fixed, seven header words | SSA 8206 → 8269, replaced | SSA 9138 → 9201, replaced | 256 / 256 |
| Fixed, eight header words | SSA 8208 → 8271, replaced | SSA 9140 → 9203, replaced | 256 / 256 |

The fixed D9 restoration already serves both native parity and the following node XOR. A splice can use the same restored version once for both operations. Portable can share its retained D9 restoration too, but it currently precedes the original address FMA on only 104 of 256 lanes. The count grants readiness for that use through retiming or rebinding. On both fixed arms all 256 existing restorations precede their original address FMA. The charge assumes pooled arithmetic and gives no scratch or calendar credit for moving these definitions. [Native cut ownership](d5-d9-slot-budget.md)

Keeping the native tail and both raw node operands makes the two-input node XOR insufficient to absorb `C5`. Supplying `node ^ C5` from a different already-encoded source could eliminate the restoration for that node XOR, provided the corresponding parity path is also converted. The D9 and D10 node ranges begin at logical nodes 511 and 1,023, beyond the audited D5–D8 setup windows over `[31,511)`. Encoding the selected raw words after loading them still requires one XOR per item. Whole-depth tables would need compatible storage, original-word reads, epoch and restoration work. Even complete removal of just one of the two fixed-arm conversions leaves a pooled deficit in both joint comparisons below.

Retuning the last FMA alone also fails. The map `T(E) = E ^ (E >> 16)` is self-inverse. Keeping the shift and final XOR requires the new FMA output to be `E ^ T(C5)`. The original FMA multiplier 9 is invertible modulo `2^32`, so a retuned FMA in the same input would be affine in `E`. Matching `E = 0, 1` determines the affine expression, which at `E = 4` gives `0xb55afa4f` instead of `0xb55afa57`. A changed hash circuit or a priced encoded payload may still reduce the charge.

## D10 physical address

The public producer delivers `A = 7 + i` for the selected leaf `i`. Each native terminal VLOAD has exactly one payload word with a reader, one existing scalar XOR, and an address version used exclusively by that load. The donor D10 FMA uses `2*P + b` with the true low bit `b`. All 256 per-item D9 versions of `P` also feed a live D9 VLOAD in both donors. Changing `P` to fold an even terminal bias would change that gather.

| Native ABI | Endpoint for unmodified `A` | Changed physical instructions | Marginal issues and scratch in the endpoint |
|---|---|---|---|
| Seven words | Scalar LOAD at `A` | 256 VLOADs become scalar LOADs writing the former live lane's exact scratch word | 0 LOAD, 0 arithmetic, 0 constants, 0 added scratch words |
| Eight words | VLOAD at `A`, use lane 1 | 256 existing scalar XORs read lane 1 of the original destination vector | 0 LOAD, 0 arithmetic, 0 constants, unchanged scratch write set |

A local eight-word scalar load requires the actual address `8 + i`. The unchanged seven-word donor pointer works in the eight-word VLOAD through `A + 1 = 8 + i`. For every legal leaf that window starts inside the tree and stops no farther than the first six Index words. Only the selected tree lane has a reader. Any compatible SSA emitter needs the corresponding `TreeAndIndexTail` footprint and a dependency check against its composed memory epochs. The original native scalar-terminal option instead rebiases its native address producer for a scalar load, with shared bias setup and a vector mix. This endpoint can retain the existing node XOR operations and accepts an address supplied by the donor without that setup. [Native scalar-terminal option](terminal-scalar-payload.md)

The verifier checks every new selected lane has the exact physical VLOAD as its pre-bundle reaching writer. The D10 scalar alternative removes 1,792 dead payload writes and retains the original scratch allocation. Twelve public traces (nine for 861 and three for 864) feed actual addresses into the original portable and fixed calendars, 48 runs in total. Each edited run checks every selected payload at its XOR consumer, final Values, and the protected frame. The woven tape's compaction also preserves the tail, C5 and terminal instruction ownership and all 256 new reaching-lane checks on the eight-word arm. The reported 895 cycles are for the isolated endpoint replay with injected addresses. Composition still needs to connect the donor and native scratch values in a shared schedule.

## Combined 860 screen

The [two-region result](two-region-stage1-dispatch.md) reports four missing LOAD issues after charging the union of the deep donor and the actual late dispatch. Neither D10 endpoint changes that deficit. The count below uses full physical VALU issues and the worst of the nine 861 paths. Adding the traced state adjustments to the existing pooled screen gives:

| Option | Woven 7 LOAD slack | Woven 8 LOAD slack | Woven 7 pooled arithmetic slack | Woven 8 pooled arithmetic slack |
|---|---:|---:|---:|---:|
| Public late dispatch with literal deep setup | −4 | −4 | −469 | −459 |
| Public late dispatch with relaxed raw-window repacking | +3 | +3 | −469 | −459 |
| Native all-field late table, 27 LOAD credit, with literal deep setup | +1 | +1 | −463 | −453 |

The portable literal public pair is four LOAD issues and 489 pooled lanes over budget. The native two-group all-field alternative charges 174 pooled arithmetic lanes and 33 FLOW slots for 27 LOADs of relief. Its nine-path deep maximum is 3,697 physical arithmetic lanes and 295 FLOW, so at 860 the fixed paths have nine FLOW slots and 49 or 59 arithmetic lanes before the restorations. With the three-group alternative, 35 LOADs of relief cost 233 pooled lanes and 42 FLOW. That leaves 9 LOADs and zero FLOW on both arms, and −10 or 0 pooled lanes before the restorations. The figures give setup reuse for free where the original audit did, keep the reported late exterior deltas separate from the donor, and carry no cost for restoring the public frame.

Without setup or the late change, 861's demand-only arithmetic rises from a worst 3,135 to 3,391 portable or 3,647 fixed, leaving 253, 273 and 283 pooled lanes. The 864 warm arithmetic rises from 3,584 to 3,840 or 4,096, exceeding the corresponding budgets by 196, 176 and 166 lanes. These scoped count screens do not supply a calendar.

## R4 parity depends on the selected D5 consumer

The original native D5 entry reads a binary bit from each lazy R4 hash. The joined public prefix and deep providers already charge all 256 signed offsets `L | 0xfffffffe`, each computed from its full lazy R4 word `L`. The nine donor replays resolve every offset to its actual pre-dispatch D5 address FMA. The selected ownership sets retain all 256 native full hash words, remove all 32 readers of old native parity, and retain every paid donor offset and its reader. This permits retiring the 40 ALU and 27 VALU operations that supplied the old bits. The proof counts the retirement once, even when a region boundary and startup pass both see the same physical issue.

The same check passes when all six exterior sections are selected. All 1,218 old readers of the shared parity-mask broadcast also retire on both layouts, and its scalar source stays reserved. The checker releases the broadcast once, for another eight lanes. The total 264-lane retirement moves the seven-word arm from 43 to 307 pooled lanes of slack and the eight-word arm from 45 to 309. Both retain 26 LOAD and 19 FLOW slots of slack. Peak ALU and VALU usage becomes 10,061 and 5,154 on seven words and 10,051 and 5,155 on eight words. The totals fit the original engine caps before frame repair and calendar placement. The D8/D9 charges remain included. An exterior selection that retains an old parity reader or omits a paid donor offset cannot claim the retirement. [Exterior issue ownership](whole-tape-exterior-ownership.md#closing-the-cuts)

The all-six margins make a frame-preserving composition plausible at the aggregate issue level. The separate frozen seven-word partial repair at `676d8f9b` restores 24 paid deep-clobbered words and redirects the late routing. Its 29 arithmetic lanes, three LOADs and one FLOW would leave 278 pooled lanes, 23 LOADs and 18 FLOW slots when priced against the updated seven-word row. That projection lacks a restore or lease for the remaining protected words. The same frame study observes up to 538 simultaneously live demanded words against 512 disposable locations in the original order, before contiguous VLOAD and all-input constraints. Completing the composition requires a joint timed backing layout, a restore or relocation proof for the remaining frame, and physical placement of the typed ports on both ABIs.

## Reproduction

Use the pinned public archives and native SSA/kernel pairs from the [slot budget](d5-d9-slot-budget.md). Run the native command with the portable pair at headers 7 and 8, and with each specialized capture at the matching header. Repeat for the 864 boundary capture with seeds 1, 123 and 9241.

```sh
python -m scripts.research.public_d5_d9_cone "$PUBLIC/861.kernel.json" \
  --score 861 --boundary --seeds 1 123 9241 0 2 7 17 42 2026 > "$OUT/861-boundary.json"
python -m scripts.research.d5_d9_boundary "$OUT/graded/graded" 7 \
  --donor "$OUT/861-boundary.json" > "$OUT/portable-7-boundary.json"
python -m pytest -q tests/test_d5_d9_boundary.py tests/test_ssa_slot_cut.py
```

Generate the R4 egress witness using the [startup and parity replay](exterior-startup-dce.md#replay). Apply it to an explicit selection using its matching whole-tape ownership and startup receipts.

```sh
python -m scripts.research.r4_egress_context "$OWNERSHIP" "$STARTUP" "$R4_EGRESS" \
  --cut prefix012,prefix34,terminal10,wrap11_13,late14_15,final_values \
  > "$OUT/r4-all-six-egress-context.json"
python -m pytest -q tests/test_r4_egress_context.py
```
