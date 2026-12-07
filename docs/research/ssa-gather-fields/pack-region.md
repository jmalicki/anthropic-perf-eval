# From packed gather readiness to a native hash issue

Packing the R9 group 16 gather mix makes its word ready at tick 493,
five ticks earlier than the scalar mix. On both exact fixed-register
regional models its first consuming hash FMA still cannot issue
before tick 498. All three selected whole tapes execute in 883 cycles.

| Implementation allowed | Regional ticks | First hash FMA | Mix ready in replayed witness | Deterministic time |
| --- | ---: | ---: | ---: | ---: |
| Scalar | 16 | 498 | 498 | 0.000357 |
| Packed | 16 | 498 | 493 | 0.000251 |
| Open | 16 | 498 | 498 | 0.002553 |

The open witness uses the scalar arm. Both arms attain the same objective.
Each query used one worker, seed 0 and a two-unit deterministic budget.
Both Machines replayed all selected tapes against the narrowed native
baseline, checking full memory and reference outputs across four seeds.
The [receipt](pack-region.json) records the objective bounds, clock
fingerprints and physical replay results.

## Source-bound local cost

The original cut is ticks `[487,503)`. It includes all eight gather
loads, the eight original XORs, the displaced VALU's scalar lanes, the
first consuming FMA and its immediate consumers. The original exterior
stays at its clock offset in each arm. The two physical exteriors can
use different scratch addresses, with equal lane-level operands and
memory effects certified by source IDs and reaching versions.

The experiment reconstructs only group 19961 from the open donor's
receipt. All other sites retain their original instructions and clocks
before regional optimization. Both tapes use the same scratch repacker.
The model uses the original possible memory footprints under both ABI
layouts, justified by identical reaching addresses, and preserves
potential alias order. It keeps the full pre-bundle read and write order
for every allocated scratch word. The optimum stays within the two
fixed allocations and this cut.

Both arms have 192 ALU issues, 96 VALU issues, 30 LOAD issues and 16
FLOW issues in the cut. Packing replaces eight XORs with one VALU and
splits a different VALU into eight scalar operations. The ALU, VALU and
FLOW counts each saturate the 16-tick cut. CP-SAT minimizes regional
length, then the clock of the common FMA at that optimum.

## Scratch reuse blocks the first hash

Both tapes touch 1,118 scratch words at their highest address. Their
physical reuse differs. On identical semantic issue IDs, the isolated
pack adds 316 WAR and 246 WAW edges touching the cut and removes 294 WAR
and 261 WAW edges. Repacking the scalar-only original changes 3,157
such edges relative to the unrecolored original, which also has the
same earliest FMA bound.

The packed graph's critical path to the FMA ends with the vector at
original slot `s497_flow_0`, followed by the write to shared scratch
893 at `s498_alu_8`. The latter needs a distinct cycle. Three
pre-bundle read-before-overwrite edges then connect
`s498_alu_8 → s498_valu_4 → s498_valu_0 → s498_valu_3`.
The final edge protects the old words 873–880 read by `s498_valu_0`
before the FMA overwrites them. That path reaches tick 498 even though
the packed XOR is ready earlier. The result leaves a different
register allocation or a different regional cut open.

## Relocating the FMA result

Move just the result definition at the first FMA and its nine reaching
operand uses. Both arms move the same logical result from scratch words
873–880 to 1021–1028. The surrounding program uses the same fixed
registers and clocks as their respective repacked tapes. The
[rebound receipt](pack-region-rebound.json) verifies the routing of all
146,316 source read lanes after this location change.

| Implementation allowed | Regional ticks | Whole tape | First hash FMA | Mix ready in witness | Deterministic time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Scalar with relocated result | 16 | 883 | 498 | 498 | 0.000358 |
| Packed with relocated result | 16 | 883 | 494 | 493 | 0.000570 |
| Open with relocated result | 16 | 883 | 494 | 493 | 0.008734 |

The open scheduler selects the packed arm. The same 16-tick lower bound
still holds from issue counts. The earliest precedence-only FMA date
for the packed arm moves from 498 to 493. Exact capacity scheduling
proves earliest FMA 494 at the regional optimum. Pinning the FMA at
493 forces seven VALU operations into tick 493 by the two-sided
precedence windows. The six original VALU issues at that tick and the
relocated FMA exceed the capacity of six. Each witness uses
1,118 scratch words and passes both Machines on the same four seeds,
with no idle padding.

The placement audit enumerates every contiguous width-eight base in
1,536 physical words. It preserves every other definition's read/write
lifetime and moves only the focus result's version and its uses. At the
donor clocks, 530 bases are legal for the scalar form and 538 for the
packed form. Restricting to the existing footprint leaves 119 and 127
bases respectively. Of these, 46 bases are free across the entire cut in
both layouts, in the intervals `[1021,1058)` and `[1071,1080)`.
The measured arm uses the first such base. Its graph, boundary domains,
and source clock hint match the allocation in an entirely unused
register range starting at 1118. The experiment prices this one result
relocation. Other result planes, other layouts and wider cuts remain
open.

## Reproduce

Use the pinned native SSA and kernel, the narrowed SSA and all-narrowed
tape used by the packing study, and the matched packing study's JSON
receipt `PACK_RECEIPT`. The driver rechecks the isolated transformation's
scalar semantics, instruction provenance, reaching operands, and both
scratch layouts before scheduling.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S \
  --who packed-gather-region --minutes 8 --purpose 'Matched regional optimization' -- \
  python docs/research/ssa-gather-fields/pack_region.py \
  "$SSA" "$KERNEL" "$NARROW_SSA" "$NARROW_TAPE" "$PACK_RECEIPT" --solve
```

Add `--rebind-fma` to regenerate the relocation receipt.
