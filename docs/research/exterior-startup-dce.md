# Startup and R4 egress after the joined shallow replacements

The four-section public addition, R0–R2, R3–R4, R11–R13 and R14–R15, erases enough native startup and R4 arithmetic to clear the sampled pooled issue screen at 860. The resulting worst-case arithmetic headroom over nine traced paths is **216 lanes with a seven-word header and 226 with eight words**, after the known late-frame repair and the last-bundle constraint. The count relies on the sampled cut, paid original-tree imports and the 512-lane D8/D9 correction. It leaves deep-frame repair, scratch placement and a composed issue calendar open. [Whole-tape ownership](whole-tape-exterior-ownership.md) · [Deep and late dispatch](two-region-stage1-dispatch.md)

## Native startup

The checker reconstructs the guarded woven tape from both linear source arms. It joins their compiler memory RAW edges with physical scratch versions, including both inputs of each data select, and keeps the exact original-tree imports, C5 adapter operands, guard and previously repriced literals. The 18 moved literal identities and their two transitive supporting issue sites stay reserved for the previous adjustment of +14 ALU, −11 LOAD and −3 FLOW. All startup issues with a remaining reader stay live. Symbolic store addresses for the three removable table stores fall in the input-only Index array at relative words 224 through 247.

| Header arm | Native startup released, lanes | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|
| Seven words, original-width D10 accounting | 170 | 3 | 3 | 0 |
| Eight words | 170 | 4 | 3 | 1 |
| Seven words, proved frozen scalar D10 | 176 | 4 | 4 | 1 |

The 170 portable lanes comprise 66 shared by entry and wrap, nine wrap-only, eight entry-only, 44 shared by deep and both shallow uses, 16 shared by deep and first shallow use, and 27 for the two shallow table visits. The scalar D10 option uses the exact original-tree payload word. It eliminates 256 artificial padding-reader edges to a fourth Index store, at relative words 0 through 7. The individual paths release 177 or 178 lanes. Their common dependency-closed release is 176. The final endpoint table below uses the original-width accounting.

## R4 egress

The native R4 index step issues 40 ALU and 27 VALU instructions for 256 lazy parity words. Its only 32 scratch readers are the native R5 gather-address multiply-adds, all already replaced by the selected deep cone. The retirement check also follows the woven physical tape and checks for any retained reader outside the removed cones. It checks the full lazy R4 hash output at each ingress port where the donor charges a signed offset. The lazy state is `L = H ^ C5` for true R4 hash `H`. Since `C5` is odd, the paid donor producer computes

```text
L | 0xfffffffe == -(1 + (H & 1))   (u32)
```

Each signed offset is therefore backed by the full common native hash word and an already charged donor OR. The offset has a paid reader one to 15 donor ticks later, before the first indirect dispatch. The joint selection has charged predecessors for every D5 entry word on the nine observed paths. The receipt identifies both word versions and their consumers for every item. It also proves that the native R4 mask broadcast at tick 8 is removable once the parity and other replaced consumers are gone, for eight further pooled lanes. Its scalar source at tick 7 stays reserved.

| Worst sampled arithmetic slack | Seven words | Eight words |
|---|---:|---:|
| Prior joint cut with original-tree loans | −167 | −157 |
| After startup release | +3 | +13 |
| After retiring R4 parity and mask broadcast | +267 | +277 |
| After known late-frame repair | +262 | +272 |
| After mandatory final-bundle idle arithmetic | **+216** | **+226** |

The independently established late-frame repair costs five ALU and one LOAD. The repair leaves four or five LOADs and 18 or 19 FLOWs in the sampled count screen. The last-bundle check follows strict readers across the named common hash ports and gives all 14 repriced literal ALU issues terminal headroom. The remaining priced arithmetic with fixed physical readers has strict successors, so at least 46 of the last bundle's 60 arithmetic lanes are idle. A bound using solely active select inputs makes that 42. Removing the mask broadcast frees eight arithmetic lanes and raises the terminal idle bound by the same eight.

## Common affine hash providers

The middle affine pair keeps 1,024 vector multiply-adds and 512 vector XORs in both native schedules. Woven interleaves the two coefficient and bias pairs, switching both pairs on odd lanes. Each result is the XOR of the same two u32 affine branches. The exact source DAG accounts for 16,384 coefficient or bias reads in either schedule.

| Provider | Distinct operand words | ALU | VALU | LOAD | FLOW |
|---|---:|---:|---:|---:|---:|
| Native uniform broadcasts | 32 | 0 | 4 | 2 | 2 |
| Native woven alternating views | 18 | 14 | 0 | 3 | 2 |
| Woven exclusive retirement after prior credits |  | 14 | 0 | 2 | 2 |
| Extra issues for frozen public 861 reuse |  | 1 | 0 | 0 | 5 |

One native LOAD has another reader and stays charged. The public coefficient cone already shares 30 arithmetic lanes with the charged donor selection, including surviving word versions of value 33. Its conditional frozen-layout net is +13 arithmetic lanes and +2 LOADs, at a cost of three FLOWs. Replaying just the provider expressions against the native eight-word header gives nine incorrect multiplier words, representing 33 as 28 and 16896 as 7168. Feeding the native literal 33 alone does not restore the expressions. The portability and readiness of this provider are open, so the endpoint budget keeps the native woven provider.

## Replay

Use the existing paired captures and nine-path receipt from [whole-tape ownership](whole-tape-exterior-ownership.md), the independently co-issued uniform tape, and the two literal audit receipts with their referenced compiler captures.

```sh
python -m scripts.research.exterior_startup_dce \
    "$OUT/whole-tape-stage1-nine.json.gz" "$OUT/woven-native.kernel.json" \
    --arms "$OUT/arms" --recipes docs/studies/native-woven-recipes \
    --literal-evidence "$LITERAL_CAPTURE" --export-membership | gzip -1 > "$OUT/exterior-startup.json.gz"
python -m scripts.research.r4_egress_credit "$PUBLIC/861.kernel.json" \
    "$OUT/woven-native.kernel.json" "$OUT/whole-tape-stage1-nine.json.gz" "$OUT/exterior-startup.json.gz" \
    --arms "$OUT/arms" --recipes docs/studies/native-woven-recipes | gzip -1 > "$OUT/r4-egress.json.gz"
python -m scripts.research.exterior_endpoint_work "$PUBLIC/861.kernel.json" \
    "$OUT/woven-native.kernel.json" "$OUT/whole-tape-stage1-nine.json.gz" "$OUT/exterior-startup.json.gz" \
    --r4 "$OUT/r4-egress.json.gz" --late-repair > "$OUT/exterior-endpoint.json"
python -m scripts.research.common_hash_setup "$PUBLIC/861.kernel.json" \
    "$OUT/woven-native.kernel.json" "$UNIFORM" "$OUT/whole-tape-stage1-nine.json.gz" \
    "$OUT/exterior-startup.json.gz" --seeds 1 7 > "$OUT/exterior-hash-setup.json"
```

The optional `--scalar-d10` startup run requires the verified frozen scalar leaf interface. The factored startup receipt uses the original trial indices. Each mask expands to original woven issue coordinates. The R4 receipt names its exact ownership and startup inputs by byte digest and records the selected four-section trial. These receipts carry issue identities and dependency obligations for Stage 1.
