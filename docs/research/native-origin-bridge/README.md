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
Each SelectChoice encoding is preserved against its own original encoding; equivalence among alternative encodings remains the existing compiler-valid SSA contract. The original program remains available without the certificate. Externally
certified makespan floors cannot be reused on the changed model.

The native argument `origin_certificate_json` and CLI option
`--origin-certificate PATH` are opt-in. `scripts.origin_choice.choose` is a
separate outer comparison: it independently compiles the original and the
narrowed program, chooses lower `(cycles, peak_live)`, and retains the original
on an exact tie or a reported candidate refusal. It does not add alternatives
to one CP-SAT model. A caller using CP-SAT must give each build a deterministic
budget and acquire the shared solver lease.

On the source used in [the origin study](../ssa-gather-fields/narrow_origins.py),
the proof covers 512 selected loads and three shared literal changes. The
ordinary public native entry point, with one greedy compile per arm, produced:

| Arm | Cycles | Peak live scratch | LOAD | FLOW | VALU | ALU | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 883 | 1224 | 1655 | 861 | 5273 | 10471 | 95 |
| Narrowed | 883 | 1192 | 1655 | 861 | 5273 | 10471 | 95 |

The outer chooser selected the narrowed arm on scratch after the cycle tie.
Both compiled tapes matched each other's full memory and the reference values;
the protected frame was unchanged on both ABIs and seeds 123 and 9241.
The [receipt](receipt.json) records exact input and tape hashes. This is a
matched greedy result, not a CP-SAT optimum or a global performance claim.

To reproduce, first build the native extension with this branch. `SSA` is the
matching native unplaced export, including its complete auxiliary-use inventory, `OPTIONS` the source build's result
JSON, and `PLAN` its emission plan. The first command uses CP-SAT; acquire S
for it and supply the deterministic budget. Both outputs must be new paths.

```sh
python scripts/narrow_gather_origins.py "$SSA" NEW_UNPLACED.json \
  --certificate NEW_CERTIFICATE.json --budget 2
PYTHONPATH=. python scripts/research/origin_native_compare.py --source "$SSA" --options "$OPTIONS" \
  --plan "$PLAN" --certificate NEW_CERTIFICATE.json --out NEW_RECEIPT.json
```

The planner's selection maximizes narrowed loads with a literal-edit penalty;
the chooser prices the actual schedules. The source and candidate are not
claimed equivalent merely because the planner emitted a witness: the native
verifier checks it again before any rewrite is installed.
