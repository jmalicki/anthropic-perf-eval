# Packing arithmetic after a gather

Eight scalar loads need eight LOAD issues, but their consumers can sometimes share one VALU instruction. The unplaced SSA pass discovers commutative binary operations whose gathered inputs each have a single explicit user and whose other inputs occupy corresponding lanes of an existing vector. It creates a vector alias for the gathered words, unions the original dependencies, and redirects consumers to the vector result. The pass uses no issue dates, physical addresses, or group IDs from a reference. A wrapping ADD workload exercises mixed operand order and replays on both supported machines. In the independent scheduling control, packing cuts the proven optimum from seven ticks to six under ALU pressure. Under VALU pressure the ordering reverses, and open scheduling retains the scalar program. [Matched ADD controls](pack-controls.md)

On the narrowed 883-cycle compiler input the pass found 64 XOR groups. It emits all 64 as a logical alternative, with equality proved on 512 output words per ABI. Physical selection is a separate question. The pinned experiment compares rescheduling the eight scalar instructions, forcing the single vector instruction, and allowing either choice. The objective is the first tick when all eight result words can be read. Each arm at each site uses one worker, seed zero and 0.2 deterministic units. The original physical tape attains every scalar optimum.

## What the calendar admits

All 64 groups have at least one date at which all eight operands and result locations line up. Every VALU slot at every such date is occupied. Within the measured reaching-version windows, no occupant can move directly to a free VALU slot. The exchange model allows an eligible binary occupant to execute as eight scalar operations, dating each lane with CP-SAT. It keeps other instructions fixed and recolors the combined result. For 58 groups the forced arm was infeasible in these windows. Moving several occupants together, extending live ranges, and choosing a different allocation are outside this bound.

| Result vector | Original ready | Forced ready | Open optimum |
| --- | ---: | ---: | ---: |
| 19043 | 275 | 273 | 273 |
| 19961 | 498 | 493 | 493 |
| 22204 | 203 | 201 | 201 |
| 22890 | 370 | 370 | 370 |
| 24066 | 676 | 675 | 675 |
| 24360 | 735 | 736 | 735 |

Every finite objective equals its CP-SAT bound. For combined replay we use the original on a tie and retain it when a forced exchange loses. The four improving groups coexist in the same tape.

| Replayed full tape | Groups packed | Scratch words after recoloring | Cycles |
| --- | ---: | ---: | ---: |
| Original | 0 | 1,118 | 883 |
| All individually placeable | 6 | 1,124 | 883 |
| Open, original on ties | 4 | 1,118 | 883 |

All three tapes execute 10,471 ALU and 5,273 VALU issues. Each exchange moves eight scalar XORs to VALU and splits one displaced vector instruction across ALU. The combined checks compare 69,700 original lane definitions and memory effects, verify 146,316 recolored scratch reads, and replay full memory and reference output on both ABIs and five seeds. The temporal SSA checker proves all 512 compared output words on each ABI for each rewritten program. Local readiness measures the intermediate value. Full-program makespan depends on the subsequent consumers and resources.

The three executed instruction mixes need at least 879 cycles at six VALU slots per cycle. Allowing arbitrary binary ALU/VALU rebinding still leaves 52,655 arithmetic lanes at 60 lanes per cycle, a floor of 878. An 860-cycle tape with these arithmetic semantics needs to eliminate at least 1,055 net lane operations even at perfect occupancy. This count applies to lane-preserving packing and splitting of this source. It gives no bound on a pass that eliminates work, such as changing the representation of an address used in several rounds.

## Reproduce

Use the pinned native SSA and kernel and the unplaced SSA and tape produced by the [gather-narrowing experiment](narrow-origins.md#reproduce). The first command runs the semantic pass alone. The second measures physical placement. The optional export directory must be new.

```sh
PYTHONPATH=. python -m solver.gather_packing "$OUT/narrow.ssa.json" "$OUT/packed.ssa.json"
PYTHONPATH=. python -m scripts.build_slot run --slot S --who gather-packing --minutes 3 \
  --purpose 'Compare gather packing on both arithmetic engines' -- \
  python docs/research/ssa-gather-fields/pack_gather_consumers.py \
  "$SSA" "$KERNEL" "$OUT/narrow.ssa.json" "$OUT/tapes/all.json" \
  --export "$OUT/packed-tapes" > "$OUT/packed-receipt.json"
cmp "$OUT/packed-receipt.json" docs/research/ssa-gather-fields/packed-gather-users.json
```

The [receipt](packed-gather-users.json) contains all 192 statuses, deterministic work and finite bounds, per-site witnesses, compiled tape hashes and physical replays.
