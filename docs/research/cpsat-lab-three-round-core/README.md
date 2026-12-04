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
