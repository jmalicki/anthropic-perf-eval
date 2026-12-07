# Domain-only propagation at the native 53-cycle cutoff

The [native three-round compiler fixture](../cpsat-lab-three-round/README.md) has a replayed 54-cycle optimum. This test holds makespan at most 53, clears the solve hint, and leaves the original objective and every encoding mode in place. Both compared models have the same 10,970 constraints. They differ only in clock domains written back before solving.

- **Original closure** propagates the original difference constraints.
- **Implied-lag closure** propagates the same constraints with the 88 [implied mode precedences](../cpsat-lab-three-round/ternary.py) temporarily present. None of the 88 rows is added to the model used for solving.

The original closure sees 4,678 distinct difference edges and edits 1,944 original clock domains. The augmented closure sees 4,702 edges and edits 1,952. Relative to the original closure, it tightens 1,336 clock domains. For example, clock `c2` tightens from [0, 3] to [0, 1].

## Equivalence under the cutoff

The uncapped source's complete hint is only a nonnegative shortest-path potential. The propagator first validates it against all extracted active differences. A guarded row contributes only if **every** enforcement literal already holds by singleton input domains. A negative literal requires its underlying variable to be fixed to zero. A value carried only by the hint never enables a row. Each allowed edge propagates the inequality in both directions as lower or upper bounds, and the cutoff is an additional makespan upper bound for that computation.

For each clock the experiment intersects the original union of integer intervals with the proved hull, preserving holes and leaving all nonclock domains intact. The rebuilt proof models both contain the same unconditional H53 cutoff, so the cutoff-derived domains are valid throughout their feasible set. The script does not apply the derived domains to an unrestricted optimization. An unrestricted formulation could express each interval intersection as an integer-domain constraint guarded by `makespan <= 53`.

The [checker](check.py) exhaustively tests sparse integer intersections and has a fixture where a fixed negative guard propagates while a nonfixed, positively hinted guard does not. It also checks the actual compiler arms have identical objectives and constraints, preserve every nonclock domain, and contain no solver hint.

## Proof results

All four formulations proved H53 infeasible during presolve with zero branches and conflicts on all four seeds. The results were identical across seeds.

| Formulation | Deterministic effort |
| --- | ---: |
| Original model at H53 | 0.002213201 |
| H53 with all 88 appended precedence rows | 0.002215713 |
| H53 with original difference closure | 0.002174479 |
| H53 with implied-lag domain closure | 0.003874320 |

The original and row-only controls are reused from the companion cutoff study. The implied-lag domain-only arm used 1.78 times the deterministic effort of the original-domain arm. Its additional clock pruning made this already presolve-infeasible test slower. The no-cut optimization's seed sensitivity is a separate observation. [Exact hashes and per-seed receipts](receipt.json)

## Reproduce

Use the project Python environment from the repository root.

```sh
PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-three-round-domain/check.py
PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-three-round-domain/experiment.py
```

The proof command uses the CP-SAT Lab comparator with the same one-worker, four-unit deterministic budget and seeds 0–3 as the direct row comparison. The raw-cap and row-only proto hashes match those controls exactly.
