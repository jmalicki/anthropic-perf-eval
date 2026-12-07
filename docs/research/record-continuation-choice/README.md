# Select a stored continuation in packet SSA

The 861 reference stores complete R7 pointers with its D5 payload. A two-seed physical trace follows all 256 R7 addresses back through one memory reload per item to fields 3–6 in that item's D5 load. Half the pointers pass through a scalar STORE and half through a VSTORE. The R8 path then uses 64 strided VSELECTs over four-item sets to select the child from the R7 packet. In the tagged 886 program, the equivalent R7 address still consumes the D5 cursor: 64 items use one FMA and 192 use two, for 448 arithmetic lanes. The trace verifies both input instruction digests and final Values. [Tagged parent and reproduction](../graded-tree-d7/signed-parent.md) · [Trace receipt](receipt.json)

A record continuation represents a function of a physical row and two normalized path bits. Its four stored pointers must equal the original calculation over the entire reachable domain. An eligible consumer may keep the loaded pointer fields in their original per-record scalar SSA values. For each item, select between fields 0 and 2 and between 1 and 3 using the first bit, then select between those results using the second bit. The last SELECTs write directly to contiguous lanes for the next consumer. The representation preserves the exact pointer for all later uses. Staging still has to pay for the fields, and the full load and store footprints and leases still need validation.

The normal compiler supports this form through the opt-in `scalar_descendant_select` packet-anchor option. It requires four separate unbanked fields and nonoverlapping reads. The standard one-base and four-field paths remain available. This study did not change their selection defaults.

## Compiler measurements

The normal build emits two transformed groups in a 264-item, nine-round kernel. D5 additions count both child copies and pointer transport. The R7 arithmetic column counts only address formation, and the FLOW column counts the corresponding address selects.

| Anchor | Bundle positions | Charged cycles | D5 ALU adds | R7 address lanes | R7 FLOW selects |
| --- | ---: | ---: | ---: | ---: | ---: |
| One base | 1,260 | 1,252 | 48 | 24 | 4 vector |
| Four fields, vector selection | 1,292 | 1,284 | 96 | 0 | 6 vector |
| Four fields, scalar selection | 1,292 | 1,284 | 32 | 0 | 48 scalar |

Keeping the fields in place saves 64 ALU copies and costs 42 FLOW issues relative to vector selection. The receipt's `cycles` field counts all serialized bundle positions. Each 264-item tape contains eight empty bundles that the simulators skip. The separate packet-to-packet anchored build validates the same lowering for 88 items with 358 bundle positions and 352 charged cycles. Each tape passed an independent physical-to-SSA check and full graded reference replay for three case sets on each ABI, including branch coverage across the eligible subtree. The runner also checks rejection when scalar selection requests a one-field anchor. [Compiler issue counts](receipt.json)

## Reduced physical choices

The independent eight-item fixture enumerates all 32 combinations of row and two data-dependent path bits in every lane, on both ABIs with three seeds. It checks the resulting pointer, eight-word target read and final memory. It rejects a missing field or a row too narrow for the four pointers. Records are pre-staged for these cuts. The paid controls add 16 standalone address literals for the all-scalar bank and 19 for the mixed wide bank.

| Forced arm | Address VALU issues | Address FLOW issues | Address STORE issues | Extra bank LOAD issues | Ready incumbent / bound | Paid incumbent / bound |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Arithmetic | 5 | 1 | 0 | 0 | 22 / 22 | 22 / 22 |
| Scalar selects | 0 | 24 | 0 | 0 | 42 / 42 | 42 / 42 |
| Scalar store bank | 0 | 3 | 32 | 1 | 35 / 35 | 35 / 35 |
| Mixed wide store bank | 0 | 6 | 26 | 1 | 39 / 39 | 39 / 39 |

One-worker CP-SAT receives one deterministic unit per arm. Open selects arithmetic and proves 22 for both setup modes. The mixed bank shifts an eight-word store for lanes 0 and 4 according to their two-bit choices, then repairs the other lanes with scalar stores. The second wide store starts above lane 0's home for every choice, so the first result survives. At spacing two, unrestricted four-way branches can make each wide store cover the other's home, making either overwrite order unsafe. The spaced form saves six STOREs at three additional FLOW issues and a longer physical chain.

The full tagged tape uses 52,442 arithmetic lanes, 1,684 LOADs and 857 FLOW issues. Granting all 448 R7 arithmetic lanes for free still leaves 51,994 lanes against 51,600 slots at 860 cycles. A new bank reload per full eight-item group would consume 32 of the 36 available LOAD issues before setup. The scoped controls measure repair and selection costs and leave full integration to a producer with a compatible layout and schedule.

## Reproduction

Use the project Python with OR-Tools and the Rust extension built from this checkout. Use the repository's solver slot for the reduced solver run. Set `tagged` to the `886.json` produced by the linked tagged-parent study and `public` to the original 861 archive. The trace checks both tapes before replay and carries only counts in the receipt.

```sh
study=docs/research/record-continuation-choice
out=$(mktemp -d)
PYTHONPATH=. python "$study/provenance.py" "$public" "$tagged"
PYTHONPATH=. python "$study/compare.py" --budget 1.0
PYTHONPATH=. python "$study/native.py" "$out/native"
```

The [paired-store experiment](paired-stores.md) compares 33 shifted-store placements with register transpose and scalar-store alternatives. Its matched formulation study isolates the effect of one independently proved objective constraint.
