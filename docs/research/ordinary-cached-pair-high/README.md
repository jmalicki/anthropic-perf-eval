# Automatic cached pair-high materialization

A cached BitsFlow pair can get its high vector from an existing scalar node
word or from the low vector and a uniform delta. Both are existing native
encodings. `--auto-cached-pair-high` compares their actual allocated schedules
on the same selected layout. The current encoding remains available, and
wins a tie. The trial receipt reports paid engines and peak live scratch.
The trial uses native greedy placement for both encodings. With the greedy
public entry, a fixed native bank route and physical scratch retiming as
its sole postpass, it ranks the resulting checked physical cycle counts.

| Input | Sum cycles | Broadcast cycles | Selected | Native arithmetic and peak change |
| --- | ---: | ---: | --- | --- |
| Ordinary h10/b256/r16, native | 932 | 932 | sum | −27 lanes, 1,402 → 1,407 words |
| Same input with the scratch postpass | 929 | 928 | broadcast | same native change |
| Independent h6/b96/r9, native wavefront with VALU shifting disabled | 290 | 289 | broadcast | −63 lanes, 677 → 669 words |
| Independent h5/b32/r5, native default | 139 | 139 | sum | −63 lanes, original kept |

The 928 tape comes from native compilation followed by checked physical
retiming. Both header layouts and seeds 123 and 9241 pass the frame and value
checks. Independently comparing native SSA to the final physical tape proves
all 504 potentially written words and matches all 13,065 loaded and 1,528
stored word address/value pairs on each ABI. The independent 290 and 289
native tapes also pass symbolic checks and the same four replays.

The 928 source has 52,950 weighted arithmetic lanes. For re-placement with
its fixed logical operations, exact scratch dependencies, the postpass's
memory chronology and supported atomic engine substitutions, an endpoint
capacity certificate yields 898. Keeping scratch dependencies alone yields
885. Neither floor applies to layouts that replace the operation graph.

## Reproduction

Run the setup from the repository root. The control omits
`--auto-cached-pair-high`. In the `--output-json` file, the native schedule
and postpass remain individually auditable and the comparison is reported
under `run_options.auto_cached_pair_high`.

```sh
python generate_ssa_kernel.py --use-greedy --index-form mirrored \
  --select-bit-source path --merge-hash-stages --cached-select bits-flow \
  --execution-contract graded --memory-contract frame-preserving \
  --greedy-priority wavefront --greedy-barriers none --greedy-groups-in-flight 32 \
  --greedy-stagger-cycles 9 --greedy-load-priority final-last \
  --pressure-inflation-threshold .95 --greedy-split-shift --auto-packet-band \
  --auto-cached-pair-high --physical-scratch-retime \
  --save-kernel selected.kernel.json --output-json selected.ssa.json
```

The reduced h3/b8/r3 native CP-SAT comparison uses one worker, seed zero
and 0.25 deterministic units per arm. Original sum, forced broadcast, and
open selection each prove 39 cycles and pass symbolic and dual-ABI physical
replay. Their actual deterministic times are 0.023614, 0.006302 and 0.006302.
The open compiler selects broadcast from a 46-versus-45 greedy screen, then
solves that emission. The solver's bound applies to its selected emission.
The two fixed solves independently prove 39 is also optimal across both
encodings in this reduced example. Run
`python docs/research/ordinary-cached-pair-high/reduced.py "$OUTPUT"`.
