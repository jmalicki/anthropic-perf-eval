# Bank reload substitutions at the 860-cycle D5–D9 cut

The public 861 tape has 64 warm bank reloads in the fixed-hash D5–D9 cut.
Eliminating some of them can pay the 18-LOAD deficit under the repacked
setup allowance. The best tested hybrids then have **19–34 pooled
arithmetic lanes left** on the woven seven-word arm and **29–44** on
its eight-word arm. They all need different ALU/VALU binding. With the
observed setup and its verified original-tree reuse, the cheapest
hybrid is **92–121 pooled lanes over budget** on the woven arms.
A single group assignment across all three paths leaves 13 lanes on the
seven-word arm. The portable cut is over budget under both setup assumptions. These are
menu-specific count results. No 860-cycle kernel was scheduled.

The model uses the D5–D9 hash inputs and D10 address live-outs from
[c21a67a8 and ac8c86df](d5-d9-slot-budget.md). It uses the full-width
select layout and outside-read checks of the
[58a93705 frozen packet experiment](https://github.com/jmalicki/anthropic-perf-eval/commit/58a93705973d48a1fa47bda7b368e1d1423f0382).
Both [pinned public tapes](public-kernels/README.md) are read-only data.

## Actual suppliers on matching paths

The backward walk follows concrete scratch and memory versions from all
1,280 D5–D9 hash inputs and 256 D10 address outputs. Every count below
holds on seeds 1, 123 and 9241.

| LOAD supplier | Downstream ports in the cut | 861 | 864 |
|---|---|---:|---:|
| D5 packet reads | D5–D9 mixes and D10 address | 256 | 256 |
| D6 child-bank reloads | D6 mix | 32 | 0 |
| D7 address input-bank reloads | D7–D9 mixes and D10 address | 32 | 32 |
| D7 packet reads | D7 and D8 mixes | 256 | 256 |
| D9 raw-node VLOADs | D9 mix | 256 | 256 |
| **Warm LOADs** | | **832** | **800** |

In 861, D5 packet fields 0, 1 and 2 supply encoded left child,
right child and root. Fields 3–6 store the D7 packet pointers. In item
0, the D5 packet is at scratch 1026–1033, loaded at PC 71. At PC 91 the
D6 child-bank reload reads eight committed child versions. Its same-bundle
VSTORE covers the next bank owner and survives as part of the R7 handoff
on some paths. The D6 bank-address select at PC 84 also supplies addresses
to the D7 bank-building select at PC 102. Removing the D6 reload alone
does not free that FLOW slot.

The 861 D7 packet base for logical node `j` is `1022 - 4*j`.
For D5 parent `p`, fields `[3,4,5,6]` encode the four D7 nodes
`4*p + [4,6,3,5]`. With `b5` and `b6` the low bits of the two lazy
hash states, field 4 is already an anchor in 861's layout. The selected
D7 base is `field4 + 8*b5 + 4*b6`. The real group 0 R7 reload is at PC 116.
Each of its eight pointer words supplies a D7 VLOAD. The D7 packet
supplies the D7 mix and both alternate arms of a direct D8 VSELECT.
The R7 pointer also feeds D9's address subtraction, which feeds the
D10 address FMA. The model preserves those exact address values and
accounts for converting a permuted pointer input to scalar R9 subtraction
when necessary. Other full-width pointer readers in groups 17, 24 and
30 disable that permuted-pointer option on the sampled paths.

In 864 the D5 child fields have the opposite order. Two full-width
VSELECTs per group use halves of the scratch layout to supply D6.
The R7 input-bank reload instead reads eight field-3 anchors, then
a vector FMA applies the D5/D6 digit. Its downstream D7 packet, D8 child,
D9 address subtraction and D10 FMA have the same logical contracts.
The 32-LOAD difference is entirely at D6. No 864 group total is
substituted into 861's cut.

## Group 0 constructions

The frozen group occupies items 0–7. The D5 VLOADs issue in four pairs at
PCs 70–73. In 861 their scratch destinations are dispersed. The original
D5 and D6 predicate vectors share the lane permutation
`[3,5,0,6,1,7,2,4]` in item order. Two compact, overlapping packet rails
cannot retain all four pointer columns at zero cost. A CP-SAT placement
relaxation for one rail assigns four packet bases to eight select lanes,
checks all width-eight writes against older child fields, and prices
clobbered persistent fields. Its optimum is 12 early saves per rail
for four pointers, or 3 per rail for one anchor. Across two rails that
is 24 or 6 saves, before root deadlines, predicate alignment and
store-source joins. With four pointers this already exceeds the 16
copies of packing both arms of the retained packet layout.

The synthetic strided construction issues the eight actual D5 packet
payloads as full-width VLOADs into two disjoint scratch rails. It reads
each root and saves its anchor before the next overlapping write. Eight
anchor moves pack the FMA operand in the donor predicate permutation.
Eight more moves align the D6 conditions to the two strided VSELECTs.
The R6 XORs use scalar reads from the split output and replace the
original vector XOR. Two full FMAs form the R7 pointer in permuted
order. The R9 subtraction reads those lanes in item order and retains
the same D10 interface. This warm fragment reproduces all 40 R5 mix,
R6 mix, R7 pointer, R9 start and D10 address words on each seed.

Separate whole-donor replays change group 0 at its original physical
ports and insert legal bundles between the original bundles. Each
retains every outside store and compares all outside operands, all
outside loaded memory words and the final 2,566-word memory image with
the corresponding original run.

| Replacement | New work at the group ports | Extra replay bundles |
|---|---|---:|
| Pack D6 scratch arms | 16 scalar copies, 1 VSELECT, 8 scalar XORs in place of the original VALU XOR | 6 |
| D6 scalar selects | 8 scalar SELECTs, original vector XOR with the source rebound | 8 |
| R7 single-anchor scalar | 32 scalar address operations, preserving canonical R7 and R9 ports | 5 |

The original group-0 D6 calendar is infeasible for both child alternatives
with outside ALU and FLOW reservations held. The case is saturated from
the flag release through the child reload. The whole-tape replays verify
operand compatibility with more issue capacity. The combined strided
construction uses an isolated warm calendar.

## Cost frontier

The CP-SAT model chooses one child/address pair per eight-item group.
Physical slots required by multiple alternatives or groups activate
once. The dependency walk substitutes the new suppliers before checking
which bank and setup slots still reach a retained port. It counts full
VALU slots at eight lanes and each LOAD, STORE and FLOW once. The menu
includes the original banks, packed and scalar selects, scalar ALU child
mux, single-anchor scalar and vector address arithmetic, four-pointer
scalar selects, and paired strided child with single-anchor address
arithmetic. A packed R7 result either pays eight copies into the
canonical ports or rebinds D7 and R9 where all readers allow it. The
D10 vector of twos supplies shared fours and eights by two dependent
adds. The scalar-only address menu prices these as two ALUs. The
vector menu prices two full VALUs.

| Setup and LOAD constraint | Min pooled arithmetic, seeds 1 / 123 / 9241 | Supply |
|---|---:|---:|
| Warm seven-word, save 18 LOADs | 3,336 / 3,343 / 3,332 | 3,920 |
| Warm seven-word, save 26 LOADs | 3,484 / 3,482 / 3,475 | 3,920 |
| Repacked setup, seven-word woven | 3,901 / 3,892 / 3,886 | 3,920 |
| Repacked setup, eight-word woven | 3,901 / 3,892 / 3,886 | 3,930 |
| Literal setup, either woven arm | 4,041 / 4,035 / 4,022 | 3,920 / 3,930 |
| Repacked setup, portable | 3,901 / 3,892 / 3,881 | 3,644 |
| Literal setup, portable | 4,040 / 4,031 / 4,018 | 3,644 |

Literal setup uses the observed producers, granting the three verified
original-tree VLOAD matches on the seven-word arm. Repacked setup prices
55 or 58 remaining original-tree VLOADs as in the setup ownership audit
and grants the written-version reloads. Both price the reachable
setup arithmetic and FLOW in the given producer representation.
Warm counts grant setup. The JSON also records the 29-LOAD sensitivity,
solver bounds, and per-group selections. Each row solves one trace and
may choose different groups.

A joint minimax solve uses the same group choices on all three traces.
It selects scalar children for six groups, strided children with
single anchors for six more, and both original banks for the other
twenty. It uses 869 LOADs and 333–337 FLOW slots. Its worst case is
2,227 ALU plus 210 VALU slots, or 3,907 pooled lanes. The seven-word
woven budget is 1,728 ALU and 274 VALU. Binding the worst-case count
requires moving at least 499 scalar issues into the remaining vector
capacity. Enforcing the original engine
bindings makes the repacked model infeasible on all three native
exteriors and seeds.
Even a pooled fit leaves little capacity for any extra arithmetic needed
to supply the native ports. The model grants retiming, scratch allocation,
native hash-state and D10 VLOAD-window adapters, and preservation of the
native protected memory frame. The retained D10 consumers need starts
six words below the raw node address on the seven-word fixed arm and
seven below on the eight-word and portable cuts. The donor uses the
raw address itself. Its final frame also differs from the native one. Pruned dependency-cone stores still need an
outside-consumer and memory-ownership proof before physical removal.

Within this menu, the literal setup requires a changed setup,
a cheaper representation, or exterior credit to reach 860. The repacked
screen identifies a count candidate for a new engine binding and native
splice. It leaves those constructions open.

## Reproduce

Use the [archive instructions](public-kernels/README.md) to verify the
two captures. The report generator reads the pinned data without
importing either donor source.

```sh
uv run python -m scripts.research.d5_d9_reload_frontier \
  artifacts/public-kernels/861.kernel.json artifacts/public-kernels/864.kernel.json \
  > /tmp/d5-d9-reload-frontier.json
uv run pytest -q tests/test_ssa_slot_cut.py
```
