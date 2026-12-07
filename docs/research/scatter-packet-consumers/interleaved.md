# One shared native page for rounds 3, 5 and 14

With T = Tree+7 and h the low bit of the native lazy hash (one means left), the producer arranges its D3 and D5 records at these physical addresses.

```
P3 = T + 64 + 4*h0 + (16 if h1 == 0 else 24) * (2-h2)
P5 = P3 + (-40 if h3 == 0 else 40) * (2-h4)
```

The same P3 formula handles rounds 11–13 before the round-14 gather. The consumer checks every producer row against these equations. OR of the original raw lazy word with 0xfffffffe produces −2+h modulo 2³². Two FLOW selections supply P3’s base and signed scale; one FMA consumes the signed digit. P5 needs one FLOW selection and one FMA using the live P3. The constructor charges its header read, two relative address additions, five scalar literals and seven broadcasts. The eight D3 and 32 D5 records occupy 20 eight-word packs, with the two restore-backed banks at Tree+31 and Tree+71. The D5 fourth field is the authentic P00 anchor. All downstream R7 pointer loads and R9/R10 consumers execute on the real tape.

| Full physical program | Raw | Compacted | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Ordinary source | 883 | 883 | 10471 | 5273 | 1655 | 95 | 861 | 52655 |
| Previous slim streamed anchor | 1222 | 964 | 10477 | 5274 | 1689 | 392 | 845 | 52669 |
| Interleaved page, original R9 arithmetic | 1658 | 1089 | 10464 | 5252 | 1696 | 394 | 784 | 52480 |
| Interleaved page, all 32 single-arithmetic R9 groups | 1724 | 1144 | 10464 | 5222 | 1698 | 394 | 848 | 52240 |

Compared with the prior all-site R5/R9 palette tape, the last row spends three more pooled arithmetic lanes while removing 109 FLOW issues. Every nonarithmetic engine count fits 860 cycles; the 52240 arithmetic lanes exceed that budget by 640. The fixed assignment requires at least 872 cycles for scalar arithmetic and 871 for vector arithmetic. The constructed schedules remain slower than the 883-cycle ordinary source.

The pass identifies the lazy hash and self-equality mask source in the original SSA and requires eight gather operations to name the same pointer producer for each group. It prices either the scalar or vector OR actually issued. A whole-program scratch-use pass retains all memory accesses and potentially faulting divides. In the former slim control the same pass removes one unused broadcast, five literal loads and two FLOW additions. Thus the interleaved change saves 181 pooled lanes against the equally cleaned slim control, or 189 against its published instruction stream.

All 256 preexisting branch-mask lanes remain in rounds 0, 1, 3, 11 and 12. The signed OR handles the late digit in rounds 2, 4 and 13. Eight old mask lanes in group 2 of round 2 still reach one staging VSTORE and eight in group 4 of round 4 reach two staging VSTOREs. They are fully charged, as are all newly issued ORs. No old round-13 masks survive.

The interleaved layout requires its marked instruction identities through lowering. The full study rejects combining it with joint R5 or lifetime extension.

Use the [original source archive](../ssa-gather-fields/README.md#reproduction) and run from the repository root with assertions enabled.

```sh
export PYTHONPATH=.:docs/research/ssa-gather-fields:docs/research/native-lease:docs/research/d7-edge-readout:scripts/research
python docs/research/scatter-packet-consumers/interleaved.py "$NATIVE_AFFINE_ARCHIVE"
```

Pass `--write-joint` with a new path to save the complete 1724-bundle joint tape. The [four receipts](interleaved.jsonl) contain canonical hashes, per-round mask retention, scratch-version verification, exact protected-frame provenance on both headers, and four full reference executions per header per tape. [Producer details](../d3-d5-interleaved-producer.md)
