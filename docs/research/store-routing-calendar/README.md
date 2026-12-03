# STORE-assisted R7 addresses on the fast native calendars

The binary-only native 883 tape issues 95 STORE slots, but every R7 packet address still uses two FMAs. A fixed-calendar screen gives an early STORE bank at most **four of 32 groups** on that tape and **six** on the verified 882 calendar. The late bank fits zero groups. Releasing incumbent STORE occupancy changes neither result on 883. Releasing incumbent LOAD occupancy raises early coverage from four to 31. A separate LOAD-only retiming with exact physical dependencies still reaches only four.

## Where there is work to remove

The public [861 child slice](../public-861-child-slice.md) saves copies and sibling XORs by using STORE to route two loaded child columns. In the fast native 883 tape, all 32 groups at each of R4, R6, R8 and R15 already select from overlapping packet loads before the incoming XOR. The source SSA has 64 demanded packet-select issues at each round. Dynamic ownership on seeds 123 and 9241 charges zero arithmetic lanes to a separate child route. The [earlier bank portfolio](https://github.com/jmalicki/anthropic-perf-eval/pull/365) tried 33 profiles on a different 889 graph and refused 30 for lack of a contiguous 14-word scratch window. The [coupled D7/D9 records](https://github.com/jmalicki/anthropic-perf-eval/pull/373) changed the address provenance, but their best full shape took 889 cycles. Neither experiment measures the load-to-address timing of this 883 layout.

On the binary-only tape after the unit-FMA pass, address arithmetic costs 2,256 lanes versus 1,248 on public 861. R5 contributes 192 of the excess, R7 contributes 512 and R9 contributes 256. The whole-tape raw deficit at 861 is 953 lanes. Saving both R7 FMAs for every group would save 512 lanes before setup. Matching all three donor address counts would save 960 lanes and leave seven for new arithmetic in those replacements, conditional on keeping the rest of the fast tape.

## Calendar screen

Each group may retain both original FMAs and its bias VSELECT. The early alternative routes its two adjacent half-anchor fields using one address VSELECT, four ordered wide stores, four scalar defaults, four conditional scalar overwrites and one VLOAD. It retains the final FMA at its issue tick and credits eight removed arithmetic lanes. The late alternative grants the earlier staging and destination selection free. It charges eight one-word writes after the full second predicate is ready, followed by one VLOAD before the first original R7 gather, and credits 16 lanes. This lower cost bounds the selected two-epoch overwrite implementation. Lane-wise routes and schedules that move the other engines have different domains.

The screen grants all new packet fields, scratch lifetimes, shared address setup and compatible physical leases. Existing LOAD, STORE and FLOW issues retain their ticks, apart from the exclusive original bias VSELECT at replaced sites. The model can optionally restrict the early alternative to one bank, with ownership ending at the reload tick. The next owner's first STORE can share that tick because the old reload sees the pre-bundle memory. The old owner's last STORE still precedes its reload. The early wide-store and per-lane overwrite constraints retain required order while leaving additional possible collisions to a later full materializer.

| Physical calendar | STORE / LOAD / FLOW | Early bank optimum | Late bank optimum | Joint upper credit |
|---|---|---:|---:|---:|
| Binary-only native 883 | 95 / 1,652 / 861 | 4 groups | 0 | 32 lanes |
| Verified affine-flow 882 | 95 / 1,654 / 860 | 6 groups | 0 | 48 lanes |

The early group counts are unchanged with one bank. The joint screens are optimal after 0.000245410 and 0.000766201 deterministic units, respectively, with one worker and a budget of three units. The 882 input digest is `0d2cf43ddb60e7bb25d4dcec57f9fc1ef4af12adfce743efdc2f68db6f5cab6e`. The rebind reproducer reconstructs every emitted slot from the bound assignment and then maps the original R7 producers through the address-sharing, scratch and calendar changes. It uses each branch vector's reaching physical lane definitions to recover its release.

The late alternative needs four STORE ticks and a later reload tick before its first gather. The 883 graph rules out 27 groups on that dependency chain alone. Every allowed reload tick for the other five has two incumbent LOADs. The corresponding counts on 882 are 28 groups with a short chain and four with saturated LOAD slots. Those remaining groups have enough STORE slots if a reload is granted. Even adding four ticks of optimistic consumer deadline slack on 883 leaves the late bank at zero groups.

| 883 resource grant | Early cover | Late cover |
|---|---:|---:|
| Keep all incumbent issues | 4 | 0 |
| Remove incumbent STORE occupancy | 4 | 0 |
| Remove incumbent FLOW occupancy | 9 | 0 |
| Remove incumbent LOAD occupancy | 31 | 5 |

Granting incumbent occupancy keeps the normal engine width among newly selected bank providers alone. Those grants are upper bounds. A separate model moves only incumbent LOADs within the two-header physical graph, leaves D5 packet loads and every non-LOAD issue fixed, and keeps every old scratch and memory dependency. It proves the same four-group optimum at 0.195385396 deterministic units with one worker and a three-unit budget. It returns the original LOAD calendar, which replays at 883 with exactly 256 index and 256 value words written on each header. This retiming restriction also preserves addressed dependencies of the old operations where a future joint lowering could change them.

## Memory and native arithmetic controls

The 883 record geometry stores 24 D3 words, 96 D5 words and 384 D7 words in the 512-word Indices/Values span. That leaves eight words beyond the stored tables. The final D7 VLOAD starts at offset 501 and reads through offset 508, leaving only three words beyond the full load footprint. In the same residency envelope, adding two half-anchor fields to every D5 row costs another 64 words before the 19-word temporary window of the known overlapping store lowering. The geometry therefore needs a separate lease, a new representation, or an epoch that can prove the earlier table is dead. Each route must restore any borrowed live tree or Values words and preserve all intervening observers on both headers.

As a matched native control, selecting a complete two-bit bias before the first R7 FMA removes the second FMA at the chosen sites. It uses the existing packet geometry and changes no STORE issues. On the historical #412 compiler, all three builds pass machine dataflow, both-layout replay and strict frozen checks. Temporal equivalence on both headers proves the changed arms agree on final values and protected memory without SMT queries.

| R7 complete-bias sites | Cycles | Arithmetic lanes | ALU / VALU | LOAD / STORE / FLOW | Peak scratch |
|---|---:|---:|---|---|---:|
| 0 | 883 | 52,621 | 10,461 / 5,270 | 1,652 / 95 / 861 | 1,227 |
| 4, groups 2, 3, 16, 18 | 885 | 52,589 | 10,333 / 5,282 | 1,652 / 95 / 869 | 1,216 |
| 32 | 935 | 52,365 | 8,525 / 5,480 | 1,652 / 95 / 925 | 1,259 |

The complete-bias rewrite supplies a concrete 256-lane reduction, with a mandatory FLOW floor of 925. The bank comparison identifies where a joint lowering would need to recover those port costs. A new late reload has no room in either pinned calendar, and moving only native LOADs cannot recover even the early 31-group relaxed cover. An early pointer source that reuses an existing LOAD, or a wider change to the packet and hash-input calendar, can change these bounds.

## Reproduce

Use the [binary-only capture](../live-vector-recipes/README.md) and its matching SSA. Run the cover in the solver slot.

```sh
uv run python scripts/build_slot.py run --slot S --who r7-store-cover \
    --purpose 'prove the fixed-calendar R7 bank cover' --minutes 3 -- \
    env PYTHONPATH=. uv run python docs/research/store-routing-calendar/probe.py \
    binary-only.kernel.json binary-only.ssa.json bank-cover.json --ablations
```

Use `load_mobility.py` in the same slot with the tape, SSA, verified two-header physical graph and a separate output path. Its emitted kernel contains only the replayed LOAD retiming. The bank cover remains a port relaxation. Use `rebind.py --help` for the affine 882 arm's exact source, guarded and retimed artifacts. For the native full-bias control, use the binary-only compiler and append `(7, group)` pairs to `packet_address_full_bias_sites` in the copied 883 plan and its build options, preserving the eight original R5 sites.
