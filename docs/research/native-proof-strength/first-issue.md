# How the first arithmetic choice affects total scalarization

Let B be the original `shift_10` Boolean. At tick zero the only eligible compulsory arithmetic group is operation 10. Its vector interval is present when B = 0. Its eight scalar lane intervals are present when B = 1. The operation may start later. Three optional scalar constant materializations also have loose start domains covering tick zero. The startup objective counts the compulsory arithmetic and retains the optional instructions in their native resource capacity and dependency constraints.

## Measured effect on the full optimizer

The four previously certified resource constraints leave the original shift count at [905, 915] at the root under either value of B at M = 882. Adding three unconditional linear constraints produces the following [matched measurements](first-issue-receipt.json.gz). All clock dates, terminal store identities and the 323 optional vector decisions are free. Each feasibility probe stopped at root with UNKNOWN, zero branches and a two-unit deterministic limit per arm.

| Source mode | Four-row control | Three additional constraints | Deterministic units, control / candidate |
| --- | --- | --- | --- |
| B = 0, vector | [905, 915] | [905, 914] | 0.196742 / 0.196742 |
| B = 1, scalar | [905, 915] | [906, 915] | 0.196743 / 0.196743 |

The new constraints are valid for all makespans in the original domain.

```text
3M − 2S + 2B ≥ 817
9M − S − K + B ≥ 7020
6M + S − K − B ≥ 6197
```

At 882 cycles these imply S ≤ 914 + B, S + K ≤ 918 + B and S ≥ 905 + K + B. For example, if K = 5, the original first instruction must use the vector arm at S = 910 and the scalar arm at S = 914. The constraints also apply when K is free. At S = 905 they force K = 0 and the vector arm. At S = 915 they force the scalar arm. The original native 883-cycle hint satisfies every added constraint.

The six pairs of prices below were specified before the experiment. The table gives exact maxima in the four-tick projection. Every solve used one worker and at most four deterministic units. The largest consumption was 0.296768 units.

| Scalar and vector prices | B = 0 | B = 1 |
| --- | ---: | ---: |
| 1, 0 | 34 | 42 |
| 1, 2 | 58 | 64 |
| 1, 4 | 82 | 86 |
| 1, 6 | 108 | 110 |
| 1, 8 | 134 | 134 |
| 0, 1 | 14 | 13 |

To select rows, enumerate the counts allowed by the four control rows at M = 882 and keep the smallest set of tested prices excluding the same triples (S, K, B) as all six prices. The three selected prices are (1,0), (1,4) and (0,1). They exclude 12 triples from that arithmetic relaxation, including two with K = 1, which the original Boolean encoding already rules out. The remaining ten count triples also violate the new inequalities. This is a comparison of necessary conditions. None of the triples was established to have a complete source schedule.

## Matched optimization

With the original objective and complete 883-cycle hint, both full models finished FEASIBLE at an incumbent of 883 and a lower bound of 882 after a requested 16 deterministic units each. The control took 16.001145 units and explored 19,097 branches. The candidate took 16.000266 units and explored 20,050 branches. Both reported zero conflicts. The added constraints exposed an inference at the root. This budget showed no improvement in the objective bound or incumbent. [Original-objective receipt](first-issue-optimization.json)

## Deriving constraints on the original variables

For nonnegative integer prices a and v, maximize a times the number of compulsory scalar issues plus v times the number of compulsory vector issues over ticks 0–3. Use the [four-tick projection](startup_scalar_vector_price.py) at the original makespan upper endpoint 12,027. Solve once for each value of B and denote the two proven upper bounds by H(0) and H(1). Each projection keeps the original Boolean encoding, resource limits and relevant guarded precedence implications. Every original schedule restricts to an assignment in its own branch. The [measurement](first_issue_service.py) checks each maximizing assignment against the projected constraints.

Let S be total shifts, K the number of optional vector issues and M the makespan. The source audit places every optional vector strictly between the four startup ticks and the three drain ticks. With L = 12a + 6v units per middle tick and T the maximum priced drain service from the [terminal ancestry bound](priced-service.md), every native schedule satisfies

```text
a(3239 + 8S) + v(6177 − S + K) ≤ H(B) + L(M − 7) + T
```

For each branch, divide by the common divisor of the coefficients of M, S and K and round the right-hand side of the resulting lower bound up. Call the two rounded bounds R0 and R1. Since B is Boolean, a single unconditional constraint can use the right-hand side R0 + (R1 − R0)B. The construction adds no variables, and the original objective, hint and every original constraint remain in the optimizer. The test uses Z3 to check that the rounded constraint follows in both branches for unequal bounds in either order.

## Reproduce

Use the two original-objective binary models produced by the joint and scalar-only commands in the [priced service study](priced-service.md). The script checks their hashes. It puts both previously certified constraints on the same baseline. Each root comparison then fixes only M and B. To export the resulting optimizer, replace `--probe 2` with `--model-only` and use a fresh binary output path. Use `--compare 16` with a fresh JSON output to repeat the original-objective run.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who first-issue --minutes 8 \
  --purpose 'compare original shift counts under both first instruction modes' -- \
  python "$study/first_issue_cut.py" "$study/native-control.pb.gz" \
  "$scratch/joint-export.pb" "$scratch/scalar.pb" "$scratch/first-issue.json.gz" --probe 2
```

The [three-operation launch proof](launch-vector-loss.md) measures shifts 10, 11 and 12 jointly and derives their additive price on vector capacity.
