# Stage 1 reaches 935 cycles with two packet rewrites

The saved values-only plan runs in **935 simulator cycles, 933 scheduled**, on the full height-10, 256-input, 16-round benchmark. It improves the 950-cycle selective-CSE seed by 15 cycles. Two compiler-discovered changes target the packet address and the consumer of the packet’s child words. Stage 1 chose their coverage. Shaped greedy scheduled each measured proposal. [Winning plan](stage1-packet-935-plan.json) · [Measured trials](stage1-packet-joint-trials.json)

| Two-level packet comparison | Address sites | Packet-XOR sites | Simulator cycles | Peak live words |
|---|---:|---:|---:|---:|
| Selective-CSE seed | 0 | 0 | 950 | 1,361 |
| Address rewrite alone | 32 | 0 | 943 | 1,465 |
| Packet-XOR alone | 0 | 66 | 942 | 1,417 |
| Both at complete coverage | 32 | 66 | 936 | 1,483 |
| Saved stage 1 selection | 28 | 66 | **935** | 1,513 |

**Address representation.** The compiler discovers an exclusive three-bit path whose result forms the address of a packet read. It selects among shared address offsets on the flow engine, then forms the final address on VALU. The first rewritten site alone costs two cycles. At 32 sites, setup is shared and shifting work away from arithmetic saves seven cycles. The transformation keeps the addresses, access widths and memory footprints of the loads.

**Consumer representation.** At each eligible site, the original program spends sixteen scalar moves assembling two vectors, selects one vector, and applies the node XOR. The rewrite computes the XOR as it assembles each input to the select. It trades sixteen scalar adds for sixteen scalar XORs and eliminates one vector XOR. The saved plan applies this to two sites in consumer round 4 and 32 each in rounds 6 and 15. The selection remains free to use the original legal flow or arithmetic encodings. [Packet-XOR matched comparisons](packet-consumer-xor.md)

## Search and checks

The study driver used 18 calibration builds across three packet configurations. It recorded emitted engine counts and the number of legal sites in each consumer round. Stage 1 CP-SAT chose 16 joint proposals from a bounded domain of coverage counts, including partial coverage in each window. Its estimate pooled ALU and VALU capacity, charged the once-per-plan address setup, and charged flow for replaced address arithmetic. Each proposal was compiled, scheduled and simulated. Five proposals tied at 935. We retained the first of the ties with minimum measured peak scratch. The 950 seed used its signed 33-class CSE mask. The two changed graphs used all 34 classes available on those graphs.

The cheaper estimate alone would have preferred full coverage at an estimate of 924 and a measured 936. The selected partial-address plan had an estimate of 925 and measured 935. The colocated arithmetic and load work, flow occupancy and scratch lifetimes all affect the schedule. No full stage 2 CP-SAT schedule was required for this experiment.

In a separate comparison, a stage 1 solver sampled 33 combinations of direct scalar selects into scratch for the two consumer windows. The best measured 950 cycles. At 29 sites, selecting only in round 6 or only in round 15 cost 1,040 or 956 cycles respectively, despite nearly identical coarse engine estimates. Both produced the selected value with eight scalar selects per site. Feeding the original vector select with the XOR-adjusted lanes was the faster consumer design in the combined study. The scratch-only experiment is archived on local branch `study/joint-packet-windows`, commit `1b315c5`.

## Remaining gap

The 935 plan issues **11,058 ALU, 5,554 VALU, 1,793 load, 47 store and 814 flow slots**. Its fixed-encoding capacity floor is 926, including a 897-cycle load floor. Even with ideal scalar/vector balancing and perfect issue, fitting into 880 cycles requires eliminating at least 336.25 arithmetic equivalents and 33 load slots. These are necessary net reductions for this measured program.

Extending a third packet level to eight groups did meet the load budget. With both rewrites at full coverage, it issued 1,746 loads and took 945 cycles. Comparing the extra arithmetic and live ranges at those newly covered groups is a concrete next experiment. The large remaining arithmetic target also motivates testing address-state carry across consecutive deep reads. Either direction needs an end-to-end net reduction after setup and extraction are counted. [Baseline attribution](950-to-880-attribution.md)

## Reproduction

Build the native extension from this branch and run these commands from the repository root. The driver keeps Python CP-SAT and native kernel compilation in separate processes.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.compose_packet_choices calibrate "$STUDY_DIR"
uv run python -m scripts.compose_packet_choices propose "$STUDY_DIR"
uv run python -m scripts.compose_packet_choices measure "$STUDY_DIR"
uv run python -m scripts.emission_structure refine --budget 0 \
  --seed-plan docs/studies/stage1-packet-935-plan.json \
  --out "$STUDY_DIR/replayed-plan.json" --save-kernel "$STUDY_DIR/replayed-kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/replayed-kernel.json"
uv run python -m verification.kernel_dataflow \
  --kernel "$STUDY_DIR/replayed-kernel.json" --scheduler "$STUDY_DIR/winner.ssa.json"
uv run python -m verification.ssa_equivalence "$CONTROL_SSA" "$STUDY_DIR/winner.ssa.json" \
  --values-only --temporal-memory
```

Generate the control SSA by rebuilding the checked-in selective-CSE 950 plan as described in the baseline attribution study. The 935 machine replay and temporal equivalence checks cover both supported header layouts under benchmark inputs and zero initial indices. Temporal equivalence checks the 256 output values and memory outside index storage. The strict frozen harness covers its value-output contract.
