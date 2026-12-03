# Physical operand sharing after scratch allocation

The pass replaces scratch operands with equal values already available at their original issue cycles. It then removes producers whose definitions no longer serve a retained instruction. It preserves the cycle and destination of every retained slot. The native generator exposes it as the optional `--physical-operand-sharing` stage for a straight-line graded build with the normal scratch budget and full benchmark tree.

## Equality, producer choices, and memory

The pass runs a temporal symbolic replay under the frozen seven-word and local eight-word headers. An alternative must match the original scalar word or all eight vector lanes on both layouts. Every alternative records the original reaching writer for each word at that cycle. A same-cycle write is never a producer for any read in that cycle. Overlapping vector regions are compared lane by lane, and a selected operand may read the old version of a destination written later in its own bundle.

The dependence model requires every original reaching writer of a selected operand to be retained. It applies that rule to the operands of those writers as well, so a producer cannot survive with an invalid indirect input. Removing a newer writer does not silently make an old value into an eligible alternative. A `load_offset` exposes the effective word at base plus lane offset to the equality analysis, and emission encodes the chosen address minus the same offset.

Nonconstant loads and stores are retained as observers, at their original cycles and with their original address and data terms. Potentially trapping arithmetic is also retained. Straight-line inputs have no debug or control observations. The transformed tape is independently replayed to prove identical final memory and the complete set of written addresses under both header layouts.

## Objective and when CP-SAT is needed

The pass minimizes the positive weighted count of retained slots. VALU slots weigh eight and other slots one. It first closes the required producer set by intersecting the writer sets of each retained operand's alternatives. If a required operand already has a choice whose writers are all forced, additional producers cannot improve that operand. Remaining reachability then identifies which optional instructions might still be useful.

If reachability finds zero optional producers, the forced set is itself a feasible certificate and every one of its slots is necessary within the enumerated choices. That establishes the optimum directly. Otherwise CP-SAT jointly selects producers through disjunctive requirements, including alternatives that need several writers. The one-worker solve uses seed 0 and a deterministic budget. A wall-interrupted solve is labeled with the consumed deterministic time. If no feasible response is reported, the original tape is retained.

## Measured controls

| Source | Cycles after sharing | FLOW removed | LOAD removed | ALU removed | Rebound reads | CP-SAT decisions |
|---|---:|---:|---:|---:|---:|---:|
| [Affine repair](882-affine-flow/README.md) | 882 | 4 | 2 | 1 | 35 | 0 |
| [Scalar-lane setup](https://github.com/jmalicki/anthropic-perf-eval/pull/419) | 882 | 4 | 2 | 1 | 35 | 0 |

The output compact instruction SHA-256 values are `98442981e8fd5e1ed5c2effa9f760fff3117489d8fb38dcaff81aba37af88481` and `5d595d842050e1912e8dd6ad1855953471e5d658af7c4ed5704d4d8d79e699ae`. Each run removes a FLOW literal at tick 0. Both have no residual producer choices and consume zero CP-SAT deterministic time. [Complete selected changes](physical-operand-sharing-results.json)

A separate native 3-round, batch-8 greedy integration run did have four residual producer decisions. CP-SAT proved the optimum after 0.00000001 deterministic units on the configured two-unit budget. The pass removed four ALU slots and the simulated cycle count remained 57. The generated kernel passed native parent dataflow verification, final simulator validation, and both-layout memory-frame replay.

## Reproduction

Run the standalone pass on a pinned tape. The report includes the original and result instruction digests, retained objective and bound, solver limits and stop reason, every deleted slot, and each rebound argument and its original writer indices.

The generator and standalone command reject paths that alias an input or another artifact, including symlinks and hard links. Empty exclusive reservations let the destination filesystem resolve missing names, including case aliases, before any artifact contents are written.

```sh
uv run python -m scripts.research.physical_operand_sharing \
  docs/research/882-affine-flow/kernel.json.gz \
  --deterministic-time 2 --out /tmp/882-shared.kernel.json --report /tmp/882-sharing.json
scripts/check_upstream.sh --strict --kernel /tmp/882-shared.kernel.json
```

The native entry point starts a separate Python process, so pip OR-Tools never loads beside the Rust scheduler. The native scheduler JSON continues to describe the original placement, and the generator labels it as pre-sharing. It saves the original kernel next to that JSON, along with the sharing report. The final tape includes pointers to these artifacts and both instruction digests. The generator checks the parent tape against the native SSA, then validates the emitted tape using the reference simulator.

```sh
uv run python generate_ssa_kernel.py --execution-contract graded --use-greedy \
  --rounds 3 --batch-size 8 --physical-operand-sharing 2 \
  --output-json /tmp/native-shared.ssa.json --save-kernel /tmp/native-shared.kernel.json
```
