# How much work disappears when only the output values matter?

On the ordinary 883 and packed 880 programs, removing the requirement to preserve the header and tree did not eliminate a single instruction. A program built to use extra memory differently could still benefit. On the balanced 902-cycle table program, the same relaxation eliminated 32 stores. It eliminated no additional arithmetic. The remaining 51,983 issued arithmetic lanes exceed the pooled 860-cycle limit by 383. [Per-arm counts, instruction digests, retired issues and physical replays](slicing.json) · [Public comparison and machine capacity](../target860-resource/README.md)

| Input and observation at exit | Issued cycles on the compacted input calendar | ALU | VALU | LOAD | FLOW | STORE | Header or tree words changed in replay |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary, either contract | 883 | 10,471 | 5,273 | 1,655 | 861 | 95 | 0 |
| Packed, either contract | 880 | 10,502 | 5,265 | 1,658 | 859 | 95 | 0 |
| Balanced, original | 902 | 10,512 | 5,185 | 1,720 | 860 | 621 | 0 |
| Balanced, header, tree and Values | 901 | 10,503 | 5,185 | 1,717 | 854 | 621 | 0 |
| Balanced, Values only | 901 | 10,503 | 5,185 | 1,717 | 854 | 589 | 256 |

The balanced program had 18 dead setup instructions before relaxing the output contract. Removing them empties one bundle. Both compacted arms preserve the ordering and physical scratch operands of the surviving instructions. Pooled arithmetic counts each scalar issue once and each eight-lane vector issue eight times.

## Fixed-instruction retiming

Each returned operation clock vector matched its source calendar. The emitted candidates also matched the tapes produced by replaying the source clocks through the same emitter. The original incumbent and lower bound were 902 and 889 cycles. The protected and Values-only slices both had a 901-cycle incumbent and an 888-cycle lower bound. The Values-only graph had 9,157 fewer memory precedence edges than the protected graph. These bounds apply to the fixed instruction encodings and scratch addresses under the audited finite-address constraints for both layouts. Each run used one worker and a configured limit of two deterministic units. OR-Tools reported 3.046 to 3.062 units at the deterministic stop. [Matched retiming receipt](fixed-retiming.json)

## Method

The input is a checked straight-line program on the complete height-ten tree, with 256 inputs, 16 rounds and zero initial indices. The existing abstract interpreter bounds all source memory addresses separately for each supported header layout and verifies the original header and tree at exit. Starting from the required output words, a backwards pass follows live scratch lanes and possible memory reads. A store kills an earlier value only where every possible destination overwrites that word. Reads in a bundle see the state before that bundle's writes. The pass retains whole physical instructions. It also retains division, remainder and left shift with all their operand lanes.

A second symbolic execution checks equality of all requested final words between the source and each candidate on the frozen seven-word and local eight-word headers. Both candidates were then executed on both simulators on seeds 123 and 9241 against the reference Values, including a check of untouched trailing memory and a count of changes to the header and tree. The reported instruction counts are for these three programs. A different table representation, a new use for a setup operand, or a different memory layout calls for a fresh analysis. [Source address interpreter](../scatter-alias-retiming/source_frame.py) · [Benchmark memory contracts](../../EXECUTION_CONTRACT.md)

## Reproduction

Run from the repository root. The optional `--retime-dtime` argument runs the fixed-instruction control on all three arms with one worker, seed zero, each arm's source calendar as its hint, and audited finite-address memory constraints for both layouts. The receipt pins the balanced tape producer, the graph builder commit, and the two driver files by digest. The command checks the source and candidate instruction digests and checks the returned operation clocks and the emitted per-tick slot lists against the source. Run the solver command in a research slot. To regenerate the balanced tape, use the pinned producer from [PR #779, commit dd6f62eb](https://github.com/jmalicki/anthropic-perf-eval/blob/dd6f62ebfc3840a19f80dff55f735a57e36f0d28/docs/research/shared-d7-staging/sparse-splats.md).

```sh
export PYTHONPATH=.
python docs/research/observable-output-comparison/compare.py docs/research/target860-resource/native.kernel.json.gz --retired
python docs/research/observable-output-comparison/compare.py docs/research/packed-pooled-880/kernel.json.gz --retired
python docs/research/observable-output-comparison/compare.py "$BALANCED_902" --retired --out "$NEW_ARM_DIRECTORY"
python -m scripts.build_slot run --slot S --who observable-output --purpose "matched fixed-instruction controls" --minutes 15 -- python docs/research/observable-output-comparison/compare.py "$BALANCED_902" --retime-dtime 2 --verify-retiming-receipt docs/research/observable-output-comparison/fixed-retiming.json
```
