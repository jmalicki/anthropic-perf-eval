# A four-pair FLOW certificate for the reduced native model

The native three-round, batch-32 compiler export has a proved 54-cycle model optimum and a replayed 54-cycle assignment. Its original model retains all encoding choices. A source-checked capacity argument independently proves that no assignment of this model can use 53 or fewer cycles. It is a bound on this exported model and emission, not on all programs for the underlying task. [Original model and 54-cycle replay](../cpsat-lab-three-round/README.md)

## The contradiction at 53

Consider these four pairs of select issue clocks in the original proto:

| Pair | First | Second | Downstream final operation |
| --- | --- | --- | --- |
| 1 | `c234` | `c236` | `c315` |
| 2 | `c242` | `c244` | `c317` |
| 3 | `c250` | `c252` | `c319` |
| 4 | `c258` | `c260` | `c321` |

For each pair, let `a` and `b` denote the first and second clocks and let Boolean `x` and `y` denote their select modes. The original variable domains give `a >= 37` and `b >= 38`. A mode of zero activates that select's original unit FLOW interval. FLOW has capacity one. The source contains the select-mode channeling and precedence rows, followed by twelve unit-lag dependencies from the third clock to the pair's final operation, and a one-cycle final-operation-to-makespan row. These rows imply

```text
M >= a + 15 + x + y
M >= b + 14 + y
```

At `M <= 53`, the first inequality and `a >= 37` give `x + y <= 1`. At least one of the pair's selects therefore issues on FLOW. If the first select issues on FLOW, its clock is in 37–38; if the second does, its clock is in 38–39. Each of the four pairs contributes at least one FLOW issue in ticks 37–39. Four unit issues do not fit three ticks at capacity one. This argument keeps the mode variables free; it does not assume a particular encoding assignment.

## Equivalent unconditional bound

The same checked premises give a formulation of the argument valid for **every** makespan, including schedules longer than 53. For each pair, `a >= 37` gives `M - x - y >= 52`. The first and second tail inequalities also put every active select between 37 and `M - 14`, inclusive. Their FLOW window has at most `M - 50` slots. Of the eight selects, `8 - sum(modes)` use FLOW, giving

```text
M + sum(eight modes) >= 58.
```

Summing the four pair rows with this capacity row eliminates the modes: `5M >= 266`, hence integer `M >= 54`. The source-checked path also gives `M >= 52`, so the stated window has nonnegative length. The bound is implied by the original model; no hard cutoff or chosen instruction mode is needed.

## Checks and reduction

[`certificate.py`](certificate.py) checks the input digest, the original variable domains, every select channel and mode-lag row, all twelve edges per chain, the final makespan rows, the eight distinct guarded unit intervals, and the FLOW capacity. It identifies **113 original constraint rows** supporting the argument. Mutation tests confirm that the checker rejects a changed clock release, FLOW capacity, select lag, or interval guard. The checker only reads the model and needs no solver.

A separate constraint-family deletion study also found a sufficient infeasible relaxation. It removes scratch equations and cumulative, the static capacity rows, the ALU/VALU/LOAD/STORE cumulatives, FLOW no-overlap, and the shift, lane, max, CSE, constant, unnamed and other families. It retains original variable domains, all original interval definitions, the FLOW cumulative, the completion, precedence, makespan, consumer and select families, and the H=53 cap. The relaxation remains INFEASIBLE. In that progressively relaxed model, dropping FLOW, completion, precedence, makespan, consumer, or select in the order tested produced a 52-cycle witness. These are not claims that each family is individually necessary in the original model; redundant constraints can substitute for a removed family. [Family receipt](family-receipt.json)

An assumption-core pass reduced the retained linear rows to a sufficient **112 source-row** subset, keeping all original interval definitions, original variable domains, the FLOW cumulative and H=53. A fresh feasibility solve of that subset returned INFEASIBLE in 0.000044205 deterministic units with zero branches. It is a sufficient core, not a minimality claim. The arithmetic certificate above is independently checked directly against the original proto rather than relying on that solver core. [Core receipt](core-receipt.json)

## Reproduce

The uncompressed source proto SHA-256 is `fcbf5951f3ed721bade7d1a87326ff0f8c95ccbf9fefdb123a0da33dbd24ba34`. From the repository root with OR-Tools 9.15.6755:

```sh
python docs/research/cpsat-lab-three-round-core/certificate.py
python -m pytest tests/test_reduced_h53_core.py -q
```

To verify the recorded sufficient solver core under slot S:

```sh
python scripts/build_slot.py run --slot S --who h53-core-check \
  --purpose 'verify reduced original row core' --minutes 2 -- \
  env PYTHONPATH=. python docs/research/cpsat-lab-three-round-core/core_check.py
```

`experiment.py` reproduces the family deletion study under slot S. Its per-run budget is 0.2 deterministic units with one worker, seed 0 and a 120-second wall-clock backstop. `UNKNOWN` is not evidence of feasibility or infeasibility.

## What the unrestricted optimizer deduces

Let `M` be makespan and let each of eight Boolean variables be one when its select uses the extra-latency encoding. For each of the four pairs, the source precedence path implies `M - x - y >= 52`. All eight clocks start at or after tick 37 and finish early enough that their issue time is at most `M - 14`. The first path also ensures this window has nonnegative length. Exactly `8 - sum(modes)` of these distinct intervals require FLOW. Its capacity of one across the inclusive window gives the fifth inequality, `M + sum(modes) >= 58`. Summing the five rows cancels every mode and gives `5M >= 266`. Integer makespan must be at least 54. These implications hold at all makespans and require no cutoff or new variables.

The checked [model builder](relative_flow.py) appends the five rows, or appends only their sum. The [Z3 regression](../../../tests/test_relative_flow_proof.py) searches for a counterexample to every emitted inequality with no upper bound on makespan. It also checks the archived 54 assignment and verifies byte-for-byte equality of the source model after removing the appended rows.

In CP-SAT Lab's feasibility-preserving root probe, the original model and the five-row model both returned the makespan domain [52,322]. The summed row returned [54,322]. Fixing the optimal lower bound at the root still leaves CP-SAT the task of finding a schedule that attains it.

| Seed | Original dtime | Five rows dtime | Summed row dtime |
| ---: | ---: | ---: | ---: |
| 0 | 1.578333 | 4.000025† | 1.593052 |
| 1 | 1.198168 | 2.368432 | 3.636695 |
| 2 | 0.610877 | 1.614519 | 1.981654 |
| 3 | 0.601261 | 1.500739 | 0.591667 |

† The five-row model returned incumbent 55 and bound 54 at its budget. Every other entry reached OPTIMAL 54. All runs retained the original objective, modes and hint, used one worker, and had four deterministic units per arm. Original timings come from the previously measured identical model and solver settings. In the attached paired optimization report, the five-row arm is labeled `baseline` and the summed-row arm is labeled `candidate`. [Original control](../cpsat-lab-three-round/README.md) · [Root and optimization receipts](relative-flow-receipt.json)

To regenerate the root comparisons and the unrestricted solves from the repository root:

```sh
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who three-round-relative-flow --purpose 'check relative FLOW proof on the original objective' \
  --minutes 5 -- python docs/research/cpsat-lab-three-round-core/relative_flow.py --budget 4
```

The [automatic path search](../discover-flow-pairs/README.md) recovers the four-pair bound from the three-round export without naming its operations. On a separate five-round export it finds a valid bound of 56, below that export's ordinary path bound of 67. A [complete enumeration over eight mode bits](../cpsat-lab-flow-pattern/README.md) gives an exact relaxation of these four pairs. Seven inequalities reproduce the minimum for every one of the 256 mode patterns. The full optimizer consumed more deterministic work with this formulation than with the original at all four tested seeds.
