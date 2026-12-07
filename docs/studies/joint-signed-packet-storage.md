# Storage for a direct signed D5-to-D7 carry

A uniform multiply-add can reuse the physical signed D5 pointer if the D7 records follow D5's physical order. This saves the need to carry a separate D3 coordinate or load an anchor. In the original 512-word indices-and-values lease, this representation cannot fit its D3, D5 and D7 payloads at the same time. The minimum occupied extent is **576 words** at D7 stride three and **639 words** at stride four. The bounds allow setup stores to initialize fields from multiple tables and ignore padding read by vector loads. They apply to direct physical-address carry with the layouts below.

## Address and payload constraints

D3 has eight three-word records. For each of the four R5 path pairs, a D5 record starts at `P3 + S[h] × (l − 2)`, where `P3` advances by three words for each D3 ordinal. Consequently each D5 band contains 24 contiguous payload words. The source and both signed steps are free. No anchor word is stored. Each D5 record has four D7 descendants with three consecutive live words. Their pitch t is three or four, and one shared bias and multiplier map D5 to the D7 layout. Both orientations are allowed. Independent tree words must have distinct addresses. The solver prices the complete 504 live words before considering stores, scratch, or precedence.

The packed ordering gives a D7 advance of `4t` for a three-word D5 increment. The modular multiplier is therefore `±4t/3`. At stride four, a common affine map over bounded offsets also forces the D5 band starts to agree modulo three. Since the two offsets in either high-bit arm differ by its signed step, both steps are multiples of three. An integer bias in the model is then sufficient even though the machine multiplier uses modular division. The proof permits the hypothetical bias origin outside the represented storage.

| D7 stride | Orientation | 512-word cutoff | Deterministic units for cutoff | Proven minimum | Deterministic units for minimum |
| ---: | --- | --- | ---: | ---: | ---: |
| 3 | Increasing | Infeasible | 0.263460 | 576 | 2.442390 |
| 3 | Decreasing | Infeasible | 0.220810 | 576 | 1.962661 |
| 4 | Increasing | Infeasible | 0.003758 | 639 | 0.651841 |
| 4 | Decreasing | Infeasible | 0.007954 | 639 | 0.864951 |

Each solve requests eight deterministic units. An independent check expands each minimizer to all 504 addresses and verifies its signed offsets, shared bias and disjoint payload. The positive stride-three minimizer places D3 at 240, chooses signed steps `24` and `−36`, and starts the four D5 bands at `192,216,312,276` and D7 bands at `0,96,480,336`. It uses 64 more words of address span than the native lease provides. The stride-four layout needs 127 more. These are simultaneous-storage bounds. Restored tree storage, temporal overlap and loaded anchors use different lifetimes or address inputs.

## R9 and the paid budget

With the earlier path bits fixed, increasing the D3 ordinal advances the raw D9 address by 64, while this D7 ordering advances its pointer by `4t` in magnitude. At width four, a unit addition or subtraction of that pointer therefore cannot produce the canonical raw address. Requiring a 64-word ancestor advance with the same uniform rebase would space consecutive D7 band starts by at least 512 words, since their D5 starts are at least 24 apart. The ordinary width-four producer gets its unit slope from a different, canonical D7 ordering. The public-facing two-anchor strategy instead supplies addresses from loaded fields and has already demonstrated the R5 arithmetic saving. [Canonical width-four order](../research/ordinary-packet-coordinates/README.md) · [Two-anchor dual16 source and replay](../research/interleaved-pooled-retiming/README.md) · [Existing signed layout with one loaded anchor](signed-d5-handoff.md)

At a target of 882 cycles, the measured 892-cycle ancestor arm needs at least 85 fewer arithmetic lanes even with full issue utilization. Keeping the pinned 883 tape's 325 unused arithmetic lanes would require 410 fewer lanes. It also has only six spare FLOW issues. A replacement that removes two R7 FMAs per group frees 512 lanes before producer, scratch transfer and restore costs. The paid budget for those extras is 102 lanes if it keeps the same idle capacity. A full four-way R9 palette adds two FLOW issues per group, which exceeds the six spare issues on the ancestor arm and the 22 on dual16. These counts leave the placement and timing of a different representation open. [Ordinary 883 and reference issue counts](../research/reference-stage-gap/README.md)

```sh
for stride in 3 4; do
  for orientation in 1 -1; do
    python -m scripts.research.joint_signed_packet_storage --stride "$stride" --orientation "$orientation"
    python -m scripts.research.joint_signed_packet_storage --stride "$stride" --orientation "$orientation" --limit 800 --minimize
  done
done
```

Run the layout solves under the shared solver lease.
