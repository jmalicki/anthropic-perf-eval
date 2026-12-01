# Exact reduced scheduling of a public shallow packet fragment

This is a warm, one-group, read-only fragment of the pinned public 880 program, not a full benchmark or a complete D3→D4 computation. The reproducible input is the verified public archive, which is not committed. The selected slots are the even parity stream of the group-0 shallow overlap in [the consumer study](../studies/shallow-overlap-consumer.md): eight packet VLOADs, eight root XORs, and two VSELECTs. The original selected instructions span 16 bundle positions within a busy whole-kernel schedule; that span is not an isolated execution time or a whole-kernel improvement estimate.

At entry, eight pointers refer to readable eight-word packets; eight parent state words and eight boolean branch bits are ready. Packet word 2 is the root and words 0 and 1 are children. At exit, the eight root XORs and the even lanes of both selects are observed. Other scratch words and odd select lanes are dead, and memory is read-only. No hash, pointer generation, predicate generation, or final D5 index is included. The standalone replay alternates distinct eight-word memory blocks with aliased and overlapping packet windows, and randomizes the other scratch and memory words; it separately checks the output formula on every seed. This is a warm ABI and does not match a cold full-round ABI.

The extractor starts from pinned root-XOR and select endpoints, traces requested output lanes backwards to their last earlier physical writers, and stops at explicit live-in words or the start boundary. The warm branch bits are explicit cutpoints: their original producers are excluded and their values are ready at entry. It recovers the nine-operation even-only fixture as a regression check, then extracts both parity streams for the full-group result. Unselected stores in the original window are outside this isolated region; immutable input memory is an explicit assumption, not a proof that the full surrounding program has no aliasing stores. Control transfers in the extraction window are rejected. It derives every physical scratch-word RAW, WAR and WAW ordering between selected operations, including full eight-word writes and the simulator's read-before-commit rule. RAW has separation 1, WAR separation 0, and WAW separation 1. Conflicting same-bundle writes are rejected. It schedules the original instructions with fixed scratch placement, not an alternative program or allocation. The domain is finite: each of the 18 operations has a cycle in 0..17, and CP-SAT minimizes the last cycle plus one. Engine capacities are cumulative per cycle.

| Profile | ALU | VALU | LOAD | STORE | FLOW | Lower bound | Upper bound | Simulator cycles |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | 12 | 6 | 2 | 2 | 1 | 6 | 6 | 6 |
| Half, rounded up to at least one | 6 | 3 | 1 | 1 | 1 | 9 | 9 | 9 |

VLEN remains 8. Both solves report OPTIMAL and replay successfully for 128 deterministic seeds on `problem.Machine` with the corresponding capacity limits installed. The independent fragment oracle verifies the eight root and child outputs; replay also compares them with the original selected instruction order and checks memory. For the baseline, each parity stream has four overlapping writes that require distinct cycles, and both selects must follow their stream’s last load; with one FLOW slot the two selects cannot both finish before cycle 6. For half capacity, eight loads take at least eight cycles and a select must follow the last load, giving nine cycles. These lower bounds also follow independently of the solver. The even-only companion has optimal bounds 5–5 on both profiles. The full public 880-cycle benchmark and its frozen ABI are separate measurements; no whole-kernel result follows from this fragment.

## Reproduce

On macOS, from this checkout (the archive fetch checks source and emitted-program digests and sandboxes the public builder):

```sh
uv run python -m scripts.public_kernel_archive fetch 880
uv run python -m scripts.research.reduced_exact --kernel artifacts/public-kernels/880.kernel.json --spec scripts/research/reduced_880_group.json --seconds 30 --seeds 128 --out /tmp/ape-reduced-exact-result.json
uv run pytest -q tests/test_reduced_exact.py
```

See [the archive instructions](public-kernels/README.md) for importing an already verified capture. The JSON report includes solver bounds, issue times in sorted slot-reference order, profile capacities, and replay count. The public source and tape must remain local and must not be committed.

## Input contract for another reducer

`--kernel` is JSON with `instrs`, a list of bundles mapping engine names to slot arrays. `--spec` contains:

- `start_pc`: inclusive beginning of the backwards scan. `endpoints` contains objects with `slot` as `[bundle_index, engine, slot_index]` and `lanes` as output offsets to observe. The extractor recursively follows the last writer before each read, respecting same-bundle read-before-write. A `slots` list of unique references is also supported for already-reduced input.
- `live_in_words`: explicit scratch-word cutpoints, even if earlier writers exist within the scan; selected instructions may not overwrite them. These and values without a writer in the scan are ready at entry.
- `memory_immutable`: must be `true` for automatic extraction, an explicit caller assertion that no memory writes intervene in the isolated region. It does not establish non-aliasing with omitted original stores.
- `pointer_words`: scratch addresses of every selected memory-load pointer, initialized for replay to distinct aligned blocks on even seeds and overlapping, partly aliased windows on odd seeds in a 512-word random memory. Such loads must stay within those windows. Load offsets must be accounted for by the reducer.
- `boolean_words`: scratch addresses to initialize to random 0/1 for replay. Other scratch words receive arbitrary random u32 values.
- `observables`: scratch word addresses compared after original-order and rescheduled execution. Memory must remain unchanged. Inputs are live at region entry; unlisted scratch is not an exit observation.
- Optional `program_sha256`: canonical instruction-list digest checked by the archive verifier. `oracle` is reserved for the pinned 880 example.

The supported engines are ALU, VALU, read-only LOAD and straight-line `select`, `vselect`, or `add_imm` FLOW. There are no stores, control transfers, dynamic memory dependencies, external timing requirements, or interleaved external observers. The producer must establish that this selected region and its live-ins/live-outs are semantically appropriate, that all pointer values used by its loads are valid under this replay setup, and that omitted effects are dead. The physical dependency construction is conservative over *all* vector lanes, including dead lanes. Random replay is evidence for selected inputs, not a universal proof of an arbitrary reducer's semantic boundary. The 861 reducer's sampled dynamic memory and control graph needs an extended memory/control contract before it can be accepted here.

## Independent matched warm comparison

The [independent warm compiler](blind-reduced-kernel.md) implements the same four-lane P/S/B → X/C warm semantic contract and achieves 4 baseline and 5 half-capacity cycles, compared with the fixed original-instruction even-stream optimum of 5 and 5. It preserves the donor's five stride-two port base positions with no adapters and fits the identical 39-word compact layout, including state/packet aliasing and interleaved P/X ports. It passed 4,096 replay cases per profile. These are different implementation spaces: the original result fixes donor operations and placement; the alternative chooses new operations and scratch placement. Neither is a whole-kernel result.

The same independent study reports a compact 39-word allocation with five disjoint seven-word port spans: 34 distinct words touched and 18 peak-live words at baseline, and 28 touched and 14 peak-live at half capacity, for the exact donor layout. The donor touches 39 distinct words, which is not a measured peak-live value. Its minimum compact span is 39 under an injective remapping that preserves every original address identity and offset: packet/state occupies 0–14, B occupies 15–22, C occupies 23–30, P occupies 31, 33, 35, 37, and X occupies 32, 34, 36, 38. The 39 original distinct words give the matching injective lower bound. The public-fixture test replays that remapped witness under both capacities for 128 seeds; a smaller allocation that changes aliasing or reuses words at different times is not ruled out. Reproduce the alternative with the warm compiler.

```sh
uv run python -m scripts.research.blind_reduced_kernel --benchmark warm-packet --scratch-budget 39 --workers 1 --cases 4096 --emit-program
```
