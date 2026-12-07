# Native origin-certificate bridge

The origin planner produces a whole-program displacement witness, including
per-operation lane shifts, selected single-word loads and changed literals.
The opt-in native builder validates that witness against its own unplaced SSA;
it does not trust a rewritten SSA import. The gate checks vector ownership,
all observed lanes, original full-window bounds on both benchmark layouts,
constant and broadcast encoding values, literal identities and the complete
modular displacement equations. Unsupported effects or affected vector-constant
alternatives fail closed. It retains the original VLOAD memory annotation as a
conservative footprint, reconstructs and compares source dependencies, applies
the candidate transactionally, then rebuilds memory and SSA dependencies.
The proof preserves the displacement under each `SelectChoice` encoding.
Equal arm shifts cancel in the explicit subtraction, and a cached delta
must stay unchanged. A choice that relies on a zero false arm permits only
unchanged operands. The compiler's original SSA contract establishes
equivalence among the encodings. External makespan certificates apply to
the model that produced them.

The native argument `origin_certificate_json` and CLI option
`--origin-certificate PATH` are opt-in. `scripts.origin_choice.choose` is a
separate outer comparison: it independently compiles the original and the
narrowed program, chooses lower `(cycles, peak_live)`, and retains the original
on an exact tie or a reported candidate refusal. A failed speculative build
preserves the error export from any ordinary build. A caller using CP-SAT
must give each build a deterministic budget and acquire the shared solver lease.

On the source used in [the origin study](../ssa-gather-fields/narrow_origins.py),
the proof covers 512 selected loads and three shared literal changes. The
planner reported `OPTIMAL` for its load-selection objective at deterministic
time 0.000229492. The
ordinary public native entry point, with one greedy compile per arm, produced:

| Arm | Cycles | Peak live scratch | LOAD | FLOW | VALU | ALU | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 883 | 1224 | 1655 | 861 | 5273 | 10471 | 95 |
| Narrowed | 883 | 1192 | 1655 | 861 | 5273 | 10471 | 95 |

The outer chooser selected the narrowed arm on scratch after the cycle tie.
Both compiled tapes matched each other's full memory and the reference values;
the protected frame was unchanged on both ABIs and seeds 123 and 9241.
The [receipt](receipt.json) records the native source export, options, plan,
decompressed certificate and canonical tape hashes for this greedy comparison.

Build the native extension with `./scripts/build_scheduler_rs.sh --release`.
Replay both arms with the pinned
[options](options.json), [emission plan](../../studies/stage1-graded-883-plan.json)
and [full certificate](certificate.json.gz). The replay uses greedy scheduling
and needs no solver lease. Use a new path for each output.

```sh
study=docs/research/native-origin-bridge
plan=docs/studies/stage1-graded-883-plan.json
uv run python -m scripts.research.origin_native_compare --options "$study/options.json" \
  --plan "$plan" --certificate "$study/certificate.json.gz" --out new-receipt.json
```

To regenerate a witness, acquire the shared solver lease and give the planner
a deterministic budget. The native export includes the complete auxiliary-use
inventory. The planner maximizes narrowed loads with a literal-edit penalty,
and the native compiler verifies the witness before installing the rewrite.

```sh
uv run python -m scripts.research.origin_native_compare --options "$study/options.json" \
  --plan "$plan" --export-source --out new-source.json
uv run python -m scripts.narrow_gather_origins new-source.json new-result \
  --bundle --budget 2
```

Bundle mode publishes both files with one exclusive directory rename on Linux and macOS. The new directory contains `program.json` and `certificate.json`. Single-program mode accepts a new file path. Speculative CP-SAT builds suppress both single-model and per-section model file exports.

For the native gather-packing study, use the verified input certificate above
or generate the two-file bundle with the current planner. The earlier
gather study used a separate certificate-output argument. With both features
integrated, the checked-in witness can be replayed directly:

```sh
gzip -dc docs/research/native-origin-bridge/certificate.json.gz > certificate.json
python docs/research/native-gather-pack/run.py native open out-open --certificate certificate.json --budget 12
```

Run this CP-SAT command under the solver lease. For a newly generated bundle,
the equivalent certificate argument is `new-result/certificate.json`.
