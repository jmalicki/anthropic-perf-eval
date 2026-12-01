# Offline Stage 1 row proofs

The existing count model projects each exact schedule to its Boolean choice and setup variables and its integer makespan. The offline verifier uses a subset of the same Stage 1 rows at a declared cutoff. It never solves an endpoint problem. Certificate production can be repeated for different compiler workloads, capacities, and windows.

## Inference rule

Let each authoritative source row be `a_i · x <= b_i` under the query guard. For nonnegative integer weights `w_i`, summing preserves the inequality. Let `d` be a positive integer. If the checked sum of coefficient vectors is exactly `d * c`, and the variables still appearing in `c` are integral, then

```text
c · x <= floor((sum_i w_i * b_i) / d).
```

The checker tests coefficient equality across every source variable, including those absent from the target. A removed variable must cancel. Coefficients, weights and division use exact integer arithmetic. This rule requires no fixed resource names, machine dimensions, or application topology.

The adapter reconstructs authoritative rows from the original count model. Stage 1 derives resource demand by aggregating per-operation lower charges over an issue interval from release and latency bounds. The capacity is the matching half-open sum after fixed background use. The Stage 1 resource definitions supply weights with matching units, including vector instructions that may issue on the scalar engine. The same code builds resource coefficients and capacity for the solver and offline checker. The verifier binds the certificate to the entire instance and feasible witness makespan, and rebuilds only the cited resource rows.

At the feasible cost `U`, the row set describes every exact schedule of cost **at most** `U`. A derived `x <= 0` can remove a Boolean alternative. A row with an empty left side and strictly negative right side instead proves infeasibility at the separate query horizon `L < U`. It yields the lower bound `L + 1` because makespan is integer. A nonnegative right side provides no contradiction, and an absent proof gives an unknown result. A feasible schedule of cost equal to `U` remains admissible. Release times, stage identifiers, resource capacities and window scope come from the original instance. The certificate supplies row names and weights, never authoritative coefficients.

## Commands

```sh
python -m solver.count_bounds bounds solver/count_bounds/instances/adv_tie_at_U.json \
  --offline --out /tmp/count-proof.json
python -m solver.count_bounds solve solver/count_bounds/instances/adv_tie_at_U.json \
  --proof-in /tmp/count-proof.json
```

For compiler output, use the same scheduler JSON and `--window T0:T1` in both commands. The default witness for a compiler window is the original placement. A window certificate applies only to its pinned boundary. The existing Stage 2 solver checks any returned schedule against the original instance after the proof has been checked and folded.

## Evidence and scope

The exact fixed-assignment oracle confirms both admissible vectors in the annotated tie example at makespan 3. A second exact example excludes an alternative solely by subtracting mandatory work from a capacity row. When the greedy witness is 4 on `synth_quota`, the default strict query yields no lower bound; querying horizon 2 proves a floor of 3. Invalid row references, substitutions, weights, instance fingerprints and cost guards are rejected.

The same energy schema verifies a lower bound of 6 on the source-derived window `[1, 6)` for ordinary two- and three-round, batch-16 compiler builds. The windows contain 29 and 40 ops respectively. Exact Stage 2 confirms both optima under the pinned boundary. These cases prove lower bounds without pruning any alternatives. The implemented constructor offers source paths and single resource rows with mandatory group minima. Arbitrary count endpoints and resource combinations may remain unknown.

## The checked resource projection

Exact Stage 2 and Stage 1 read the same issue modes. For a shiftable vector operation they are one VALU slot or eight ALU slots in its issue cycle. Stage 1 assigns each operation the minimum price among those modes. Its arithmetic price vector charges 8 per VALU and 1 per ALU, so either physical mode costs 8. The fixed-VALU price charges 1 per VALU and 0 per ALU, so a shiftable operation costs 0 under that projection.

The registered rule is `count-bounds/interval-energy@1`. Consider any feasible Stage 2 schedule with makespan at most the inclusive cutoff U. For a resource price vector with nonnegative integer prices, every counted operation with head at least r and tail at least q issues in `[r, U-q)`. Its minimum charge is at most its actual charge. Sum over selected operations, then engines and cycles. Per-engine usage plus pinned background fits capacity. The sum of minimum charges therefore fits the weighted free capacity in that interval. This is a necessary condition for every selected encoding, including ties at U. The induction starts with an empty sum of zero. Shared setups contribute once when present.

The CI theorem `CE1-interval-energy` refutes five symbolic counterexamples over mathematical integers and Booleans. They cover minimum-mode selection, interval containment, dropping uncounted nonnegative charges, weighted capacity and the finite-sum induction step. The model adapter supplies the graph-dependent premises from checked issue modes, timing and setup presence. The law applies to the unit-latency count-bounds model. Memory/scratch ownership and caller-attested layout evidence remain premises of the exact witness validator. The resource law grants no lease.

Reprove and compare the checked-in manifest with `python -m verification.count_energy`. Regeneration uses `--write` and requires review of the updated digest in `solver/count_bounds/energy_projection.py`. The manifest records the target contract and hashes of the Z3 counterexample formulas. It is a trusted, CI-reproved build artifact. The independent runtime check is of sparse integer row algebra and problem/witness identity; checking hashes alone does not verify a Z3 proof term. New `count-bounds-offline/2` certificates carry the registered rule ID and manifest digest. Earlier version-1 combinations can be rechecked from their row references against the current model.

Run `python tests/test_interval_energy.py` for both concrete instantiations. It blocks imports of Z3 and OR-Tools before importing compiler code, derives/checks the rows, folds the checked restrictions, and validates the supplied witness again.

| Model and boundary | Proved lower / feasible upper | Checked restriction |
|---|---:|---|
| Two-stage vector reduction, all three VALU cycles occupied, 8 free ALU slots/cycle | 3 / 3 | Excludes the fixed-VALU FMA. The expanded multiply and add each issue on eight ALU lanes. |
| Archived traversal SSA window `startup_const_2r16_w0_3.json`, 14 sites, pinned background/readers | 4 / 4 | Excludes `alu:add:2:2` and `alu:shl:2:1` at site 2. Three mandatory choices appear in the arithmetic proof for head 2, tail 1 at the strict query U=3. |

The stored traversal witness came from the unrestricted Stage 2 model and is bound to the archived instance digest. Both bounds describe their own model instances. The traversal result covers its pinned startup window.
