# Proof ledger for bounded instruction selection

The checker certifies an instruction count only when it has a full-width implementation and has excluded every cheaper shape in its declared straight-line grammar. The address example certifies a minimum of two. The separate exhaustive DAG study certifies a minimum of four for the hash expression with an unmasked input and exact output.

| 32-bit calculation | Cost of verified witness | Certified minimum | Structural evidence |
|---|---:|---:|---|
| Element address `base + 4*i + 12` | 2 | 2 | Three zero-cost forms and 45 one-instruction forms excluded |
| Input XOR followed by merged hash stages 2 and 3 | 4 | 4 | All 2 zero-, 9 one-, 162 two-, and 5,832 three-instruction shapes excluded in the exhaustive DAG study. |
| Same hash target with an absorbable odd-affine output decoder | 4 | 4 | 5,818 three-instruction shapes excluded by the initial checks and 14 by residue lifting or a mixed difference. All shorter shapes excluded. |

Both clients use independent input words, one exact output word, arbitrary prepared word constants and modular addition, XOR and multiply-add. Each declared operation costs one instruction. These assumptions omit constant setup, other instructions, address validity, scheduling and register allocation. The address consumer is a load with a required exact physical address. The hash consumer needs the full word for the following affine stage. A different live branch, output convention, instruction set or cost model requires its own contract.

## Interpreting a record

* **SAT** includes chosen constants and a full-width UNSAT check for any input on which the implementation and target disagree. Even when the implementation uses no fitted constants, this mismatch query must pass.
* **UNSAT** excludes every assignment of constants for that named template. A contradictory subset of legal examples suffices. A sample-based exclusion names its bit projection and gives the indices of a solver-produced UNSAT core in the exported input list. A fixed program may instead be excluded by a full-width counterexample. Cores need not be minimal.
* **UNKNOWN** preserves a solver timeout or resource limit. If a fitted candidate fails its full-width check, the row records the counterexample and the remaining parameter search stays open.
* **UNVISITED** describes a lower-cost obligation missing from the query results, or an explicitly registered structure still awaiting a query. The report also gives the range of cheaper instruction lengths beyond the independent coverage generator.

Operand names refer to inputs, earlier results (`@0`, `@1`, …), independent free constants (`$a`, …), or fixed integer literals. Repeating a parameter name ties its value everywhere it appears. The complete zero-instruction grammar can return any input or a constant. For one instruction the checker independently forms the Cartesian product of inputs and a fresh unrestricted literal for **every** operand position. This includes `multiply_add(i,$m,$b)`. A template with tied or fixed constants does not discharge this more general obligation. The original example command still reports its individual DAG checks. Use the exhaustive driver below to reproduce the minimum.

## Exhaustive two- and three-instruction hash search

The enumerator lists topological shapes with operands drawn from the input, earlier results, and one independent literal per slot. It orders the first operand pair of addition, XOR and FMA, which commute for these operations. It includes repeated operands, shared intermediates, independent branches and reconvergence. Every prior result must have a consumer. Dead code can be removed, and a constant-only subgraph can be replaced by a free prepared word. These rules cover every smaller program that could improve the minimum. The counts are topological templates, so different orderings of independent definitions can describe the same calculation.

The direct target is `F(x) = (33*(x XOR C1) + Lbias) XOR (16896*(x XOR C1) + Rbias)` on every 32-bit input. Addition, XOR and FMA commute with taking low bits. Any full-width solution would therefore satisfy the corresponding equations on the sampled low words. A Z3 UNSAT result for those equations excludes the shape at full width. For DAGs using addition and FMA alone, the order-eight forward difference at zero is 32 modulo 64. Every polynomial with integer coefficients has this difference divisible by `8!`, which is zero modulo 64. This excludes those DAGs directly.

An unconstrained preceding hash input yields every `x`. Its affine multiplier is odd, and the map `w -> w XOR (w >> R)` is invertible by recovering bits from most to least significant. A compiler with additional per-site invariants would need a separate input contract. The exclusion with arbitrary free literals also rules out shorter DAGs whose literals must come from the prepared constant bank.

The solver fits independent literals to recorded examples. After a fit it queries for an input where the instantiated DAG differs and adds any counterexample to the next fit. Hitting the iteration cap or resource limit leaves a shape open. A fit on the entire low-word domain is still a projection. The four-op witness is separately checked for mismatch over all 32 bits.

```sh
uv run python -m scripts.research.hash_small_dags \
  --widths 6 11 --rlimit 40000 --refine-rlimits 1000000 20000000 \
  --out /tmp/hash-small-dags.json
uv run python -m pytest -q tests/test_instruction_dags.py tests/test_instruction_ledger.py
```

With Z3 4.15.8, the finite difference excluded 3,383 shapes. The 40,000-unit pass excluded 2,560 more at six bits and five at 11 bits. The 1,000,000- and 20,000,000-unit passes at 11 bits excluded the final 49 and eight shapes. The report records each final query width, sample set, outcome and attempted resource limits.

The driver also accepts `--input masked` for an input that already includes `XOR C1`. Its minimum is three once that word is available. It has the existing three-op witness, and prepending the mask to any hypothetical two-op implementation would contradict the unmasked minimum of four.

The optional `--output-form affine` searches for an encoded word `G` and an odd `m` with `F = m*G+b`. The target difference `dF = F(1)-F(0)` is odd. The search requires `dG = G(1)-G(0)` odd and checks `(F(x)-F(0))*dG = (G(x)-G(0))*dF`. Because both differences are invertible, this is exactly the decoding condition with `m = dF/dG` and `b = F(0)-m*G(0)`. It keeps the two decoder coefficients out of the sample constraints.

The next affine hash stage can absorb the decoder as coefficients `9*m` and `9*b+C4`. The normalized Z3 search covers all shorter forms and closes 5,818 three-op shapes, with 14 resource-limited queries. Four of those have a bit-separable core, but the target mixed difference `F(3)-F(2)-F(1)+F(0)` is 1024 modulo 2048. The remaining ten reduce to the following coefficient families.

| Encoded core before the output decoder | Shapes | Coefficient residues after ten bits | After 11 bits |
|---|---:|---:|---:|
| `(a*x+b) XOR r` | 8 | 1,024 | 0 |
| `(a*x+b) XOR x` | 1 | 8 | 0 |
| `(a*(x XOR k)+b) XOR r` | 1 | 157,056 | 0 |

Each residue lift adds one bit to every coefficient and checks the anchor equations on legal inputs. The last family forces odd `a` by parity. Complementing `k` can be absorbed into `a,b`, and complementing `r` into the decoder, so the checker keeps both mask coefficients even. At width `w >= 2` it also clears the top bit of each coefficient. Toggling one of those bits changes only the top output bit, either uniformly or according to input parity, which can be absorbed into another odd-affine decoder. The next width restores every possible choice of the old top bits before pruning. The finite scan excludes all residual shapes at low 11 bits. The exact four-op hash witness also satisfies the affine-output contract with the identity decoder.

```sh
uv run python -m scripts.research.hash_small_dags --output-form affine \
  --widths 6 11 --rlimit 40000 --refine-rlimits 1000000 20000000 \
  --out /tmp/hash-small-dags-affine.json
```

Other opcodes, branch outputs and representations remain separate cases. [Enumerator](../../verification/instruction_dags.py) · [Replay driver](../../scripts/research/hash_small_dags.py) · [Residual coefficient checker](../../scripts/research/hash_affine_families.py)

## Replay and adversarial checks

```sh
uv run python -m scripts.instruction_ledger_examples
uv run python -m scripts.instruction_ledger_examples --json
uv run python -m pytest -q tests/test_instruction_ledger.py
```

The address witness computes `multiply_add(i,4,base)` then adds 12. Its lower-cost grammar has two inputs and a literal, giving 9 shapes each for addition and XOR, and 27 for the three-input FMA. In a separate regression the target is `4*i+12`. Omitting FMAs with two constants leaves a verified two-instruction program but no certified minimum. Restoring that one-slot FMA yields a full-width witness with coefficients 4 and 12, and a certified minimum of one. Other tests exercise an actual Z3 resource-limit result, verify a sample-fitting false candidate against its returned counterexample, and exhaust the cheaper zero/one-slot hash obligations without promoting them to a minimum. [Tests](../../tests/test_instruction_ledger.py)

The hash client reuses the merged stage constants and the 880/897 expression from the earlier study. On the public 880 workload a hypothetical one-equivalent saving at 512 sites has considerable arithmetic headroom, but the 1,724 issued loads would still need 862 cycles. At 860, that workload needs at least four fewer load slots; at 840, at least 44 fewer. The maintainer reports a published verified 860 score. The proof ledger gives neither the mechanism of that implementation nor a lower bound on future benchmark scores. [Hash study](hash-fanout-absorption.md) · [880 capture and counts](../REFERENCE_880_KERNEL.md)

A client supplies the specification, named word operations with their arity and cost, inputs, consumer and example points. Reports are regenerated from solver queries. A recorded minimum applies to that client’s grammar alone. [Checker](../../verification/instruction_ledger.py) · [Example clients](../../scripts/instruction_ledger_examples.py)
