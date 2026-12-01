# Joint arithmetic binding and local phase contraction on the native 895 tape

A compensated ALU-to-VALU binding fits at 895 cycles on both header layouts.
The two candidate arms each pack a witnessed eight-lane hash operation and
lower one incumbent binary VALU operation to eight scalar issues. They retain
10,613 ALUs, 5,330 VALUs, 1,684 LOADs, 1,087 STOREs, 782 FLOWs, and 1,501
addressed scratch words per arm. The entry guard adds four ALU issues per path,
one FLOW issue on the eight-word path, and six scratch words. The resulting
1,786-bundle image executes 895 cycles. It passed the strict frozen suite,
as well as two benchmark and 16 full-u32 output/frame replays per ABI with
zero initial indices.

The schedule choices come from the [focused 894 shift core](native-core-guided-retiming.md).
Its bounds involve source ticks 28 and 882. The local model keeps the
incumbent ticks before the chosen contraction point and subtracts one tick
at and after that point. Only issues inside the selected source windows can slide
relative to this phase. Each scratch word retains its reaching definition
and overwrite order. Memory alias ordering, scratch assignments, all
non-arithmetic operations, and the store ordering within a bundle follow
the source. A new pack has one common tick for its eight scalar lanes.
Existing binary VALUs may stay packed or issue each lane independently as a
scalar. Other operations keep their original binding. Each complete schedule
must satisfy all per-tick engine capacities, including at the phase boundaries.

The witnessed sites came from the two- and three-group shallow scratch
rebuild audit, which matched hash SSA and physical slots across builds. Both
rehomed controls retain contiguous operands at those sites. The audit
contributes nine distinct sites to the early source window on header 7 and
eight on header 8. It contributes no sites in the terminal window. Direct
discovery there requires a lane-wise match of the opcode, destination and
both operands, with each source issue within three ticks of lane zero.
The [local site receipt](core-local-binding-sites.json) binds the matched
early-site coordinates to the rehomed instruction digests.

| 894-cycle phase and movable source windows | Included arithmetic alternatives | Result |
| --- | --- | --- |
| Early, `[12,45)`, header 7 | 115 original VALUs may lower, 9 witnessed scalar packs | INFEASIBLE |
| Late, `[866,895)`, both headers | 102 original VALUs may lower, 17 direct scalar packs per header | INFEASIBLE |
| Late, `[850,895)`, header 7, relative slack increased from 8 to 12 ticks | 156 original VALUs may lower, 34 direct scalar packs | INFEASIBLE |
| Late, `[866,895)`, header 7, relative slack increased to 24 ticks | 102 original VALUs may lower, 17 direct scalar packs | INFEASIBLE |
| Late with both windows `[12,45)` and `[866,895)`, header 7 | 217 original VALUs may lower, 9 witnessed and 32 additional direct scalar packs | INFEASIBLE |

The early phase has a port-count obstruction independent of arithmetic
binding. With eight ticks of local slack, every issue from source ticks 0
through 52 is constrained to the first 52 target ticks. That prefix needs 106
LOAD issues and 53 FLOW issues against capacities of 104 and 52. The late
header-7 model with eight ticks of slack has an ALU/LOAD capacity core. Its
restricted replay is infeasible with every other engine's per-tick caps
relaxed. Dropping either ALU or LOAD as well admits a solution to the
relaxed model. Extra VALU capacity alone cannot admit this phase using the
listed arithmetic alternatives. To escape these obstructions, the search
would need to change the affected ALU/LOAD phase or its eligible bindings
in the tail, or give the startup LOAD and FLOW issues a different calendar.
The tests leave other phase choices and instruction-selection changes open.

The retained gated 895 image has normalized instruction digest
`c83f5d389fe0d324fe5008a7c62f7a35155c2b6a33dbe29b142bc77a711105ba`.
The selected pack and the compensating VALU lowering are logged in each arm's
schedule report. A different parallel solve may pick a different witness.

## Reproduce

Build both rehomed controls and their focused cut reports with the
[shift-core reproducer](native-core-guided-retiming.md). Use the local site
receipt with the 895 control. The late phase also accepts direct physical
packings via `--direct`.

```sh
root=artifacts/retiming-arms
sites=docs/studies/core-local-binding-sites.json
for header in 7 8; do
  uv run python -m scripts.research.core_local_binding "$root/$header.rehomed.json" \
    --cut-report "$root/$header.894-report.json" --site-report "$sites" \
    --header "$header" --horizon 895 --side earlier --require-rebind --keep-counts \
    --report "$root/$header.binding-895.json" --out "$root/$header.binding-895.kernel.json"
  uv run python -m scripts.research.core_local_binding "$root/$header.rehomed.json" \
    --cut-report "$root/$header.894-report.json" --header "$header" --horizon 894 \
    --direct --report "$root/$header.binding-894.json"
done
```

Use `--explain` to extract the capacity core and replay it separately. Add
`--site-report "$sites" --other-radius 16` to the late solve to open both
windows. The solver defaults to 30 seconds per solve, including each core
replay. An infeasible solve or a timeout exits with status 1 and records its
solver status in the JSON.
