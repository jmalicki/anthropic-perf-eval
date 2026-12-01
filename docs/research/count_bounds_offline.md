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
