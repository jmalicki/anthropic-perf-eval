# Paid D5–D9 frame and backing capacity

The six-section mixed cut still needs a frame repair for the paid D5–D9 setup. Its separate [late routing repair](cut-frame-effects.md) eliminates the 44 marginal protected write events. The deep setup clobbers **496–512 distinct protected words** on the nine ownership paths, through 64–66 STORE issues. The new partial provider restores **24 of those words** from already-paid chained scratch definitions on the frozen seven-word ABI.

## Packet backing and release times

The physical control counts every physically loaded lane in every selected issue. The demanded control takes the exact deep word cone, the exterior demand before issue rounding, and the independently checked late two-arm table. For each model a memory version must remain available from the end of its selected producer until its final pre-bundle observation. Initial Values and already-disposable live versions share the same backing pool.

| Nine six-section paths | Physical lanes | Demanded lanes on the observed path |
|---|---:|---:|
| Read events from paid protected writes | 2,005–2,047 | 515–517 |
| Peak combined live backing | 827–844 words | 495–538 words |
| Protected fields at demanded peak | | 264–298 words |
| Existing disposable fields at demanded peak | | 231–240 words |

The omitted 1,488–1,532 read events are overfetch **for the observed path**. Some lanes with multiple readers can have both an observed semantic use and an overfetch use. No all-input dead-lane rule follows from this accounting. At the demanded peak, the abstract frame interpreter tags every live protected field as an XOR-encoded original tree word. The tags are value identities in the certified frozen layout. Every currently encoded field still has a memory address and a physical reader. The calculation permits arbitrary placement of individual demanded words, so it omits alignment, contiguous `vload` spans, span overlap and coherent base translation across different inputs.

Seeds 7, 17 and 2026 need 538, 515 and 518 words respectively. The 538-word result requires at least **26 words outside** the 512-word disposable frame at the sampled fixed calendar, even if the captured physical padding is removed. There are 512–546 free individual donor scratch words and 22–28 free aligned eight-word donor scratch windows at the sampled demanded peaks. This is pre-bundle scratch liveness, including indirect target latches. Scratch capacity by itself supplies no placement witness. A displaced packet role needs a matching direct scratch selection, reconstruction from a valid raw source, a coherent memory lease, or a changed calendar. The VM has no indirect scratch read corresponding to those memory operands.

The observed selected reads allow 0–8 protected destinations to be restored by tick 116 with the exact physical width. Disregarding the observed padding raises this to 195–233, with zero all-input credit. The complete donor's abstract all-input memory envelope retains a possible observer through tick 707 for the main protected table. Its later accesses require separately checking each address and the chosen epoch. The restore checker uses full-width footprints and orders an added store after the last original store. It allows a restore to coissue with the last original read because the VM samples memory before the bundle commits.

## In-place partial provider

The address range is frozen absolute **`[14,38)`**, in three width-eight stores. All eight words in each group are clobbered by the selected paid deep setup on all nine paths. Their recovery sources are 24 surviving late table fields in scratch. The symbolic interpreter certifies each one as the exact corresponding entry word XOR the mask in scratch 944. The complete physical ancestry of these fields and mask occupies 37 issues already present in the selected cut on every sampled path. Existing original-tree load reuse remains conditional on the native values being forwarded to the same semantic ports.

At the selected donor epoch the 24 decoded lanes occupy one 24-word dead scratch span, with three temporary destination pointers. The static analysis covers all certified late case alternatives. It proves that the restore writes exact original values and that no original donor load or store references the restored range afterward. The widening from the original scratch-plan's one-bundle late trampoline uses the two adjacent empty PCs. The gather and pointer setup are issued before the corresponding VSTORE reads them. The frame and address proof applies to this frozen donor prefix and dispatcher. The mixed image must still place the roots, confirm its retained observers and map the original-tree destinations for each ABI.

| Partial option | ALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|
| Immediate-base late rebasing | +5 | 0 | 0 | +1 |
| Recover 24 paid-deep words | +24 | +3 | +3 | 0 |
| Combined | +29 | +3 | +3 | +1 |

The combined donor witness executes **864 cycles** and passed 18 paired frozen replays, including randomized disposable Indices. It preserves every original protected word outside its explicit restore range relative to the late-rebased donor, subject to the unchanged deep clobbers. It restores the 24 declared words from the actual input and keeps all donor memory issue payloads and final Values identical outside the intentional late relocation. No tape is written by the checker.

The 24 words use three of the width-eight restores in the in-place screen, so 59–61 further store issues are needed if those other original targets stay potentially clobbered and every restore has its payload ready. This partial late restore does not reduce the backing pressure near ticks 122–127. If applied to the ranked seven-word 860 six-section count row with gross slack of 43 pooled lanes, 26 LOAD and 19 FLOW, the combined additions leave **14 pooled lanes, 23 LOAD and 18 FLOW** before any further frame or port cost. The fixed-engine placement and remaining frame stay open.

## Reproduce

Apply the frame interpreter from `da41b79e` and the certified layer builder from `999827a8`. The frame and word-demand checks use the pinned donor issue image and the original ownership receipt.

```sh
python -m scripts.research.cut_frame_effects "$PUBLIC/861.kernel.json" \
    "$OUT/whole-tape-stage1-nine.json.gz" --all-six \
    --woven "$OUT/woven-native.kernel.json" > "$OUT/cut-frame-effects-six.json"
python -m scripts.research.deep_cut_frame "$PUBLIC/861.kernel.json" \
    "$OUT/whole-tape-stage1-nine.json.gz" --all-six --partial-restore \
    > "$OUT/deep-cut-frame-six.json"
python -m pytest -q tests/test_cut_frame_effects.py tests/test_whole_tape_ownership.py \
    tests/test_frame_placement.py
```
