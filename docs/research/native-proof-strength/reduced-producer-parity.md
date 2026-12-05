# Producer parity on a reduced compiler export

The h10, batch-32, three-round `recipe891` compiler export has the producer/FMA motif used by the full native parity study. Its 23 positively guarded VALU issues comprise 16 FMA consumers and seven subtract producers. Source activation rows partition the consumers among the producers: three producers each serve four FMAs and four each serve one. These are facts about this export, not the full native model's 64-consumer groups.

The experiment reads the actual OR arms and constructs exact counts `K` (selected producers plus selected FMAs), `B` (active four-consumer producers), `T` (active singleton producers), and `P` (all active producers). Those counting definitions extend every source assignment uniquely. The candidate adds the unique coordinates `K = 2 Q + O`, with `O` Boolean, and the source-implied rows `P ≤ Q`, `O ≤ B`, `T + O ≤ Q`, and `K ≤ 5 B + 2 T`. It imports neither the full-size fanout nor the native service right-hand side. The checker enumerates all 65,536 assignments of the 16 abstract FMA selectors, computes the source-required producer ORs and the unique `Q, O`, and verifies every lifted row. Every source assignment therefore extends to the lift; the lift retains the count-only constraints, so projecting its new variables recovers the count-only model. Both arms retain all original variables, constraints, choices, makespan objective, and the 54-cycle source hint; the original makespan domain remains 23–211.

The input is the [checked compiler export](../reduced-choice-clock/README.md), which uses the `checked` symmetry restriction. Its 37-cycle optimum is for that particular compiler model. The measurements below do not set the objective, the makespan, or a lower bound to 37.

## Matched measurements

The 4-deterministic-unit unrestricted optimization keeps the original objective and 54-cycle hint. With one worker and seed zero, every arm proved `37 / 37` OPTIMAL:

| Formulation | Deterministic units to proof | Branches | Conflicts | LP iterations |
| --- | ---: | ---: | ---: | ---: |
| Untouched compiler export | 0.155090 | 6,347 | 176 | 1,110 |
| Source plus exact counts | 0.155090 | 6,347 | 176 | 1,110 |
| Counts plus parity lift | 0.164877 | 6,866 | 208 | 1,633 |

The raw-source and count-only controls reproduced identical counters. The parity lift took more deterministic work in this one-seed proof; it did not speed up proving the optimum. This makes no claim about other seeds or larger models.

The separate `K = 3` root query reported `UNKNOWN` in both arms and used no makespan cap. It shows a narrower reported domain, not a feasible complete schedule under that query:

| Reported root domain | Count-only | With parity |
| --- | --- | --- |
| Active shared producers `B` | 0–3 | 1 |
| Active singleton producers `T` | 0–4 | 0 |
| All active producers `P` | 0–7 | 1 |
| Each of four singleton producer bits | 0–1 | 0 |
| Each of their four FMA bits | 0–1 | 0 |

The original instruction choices remain represented in both probes. They took 0.000938 and 0.001299 deterministic units respectively, with four units available per arm. The positive root-domain improvement transfers to this real compiler graph, while the unrestricted optimum proof does not improve in this test. [Full receipt and reported domains](reduced-producer-parity-receipt.json)

## Reproduce

The driver builds all counts and rows from the source graph, checks every producer arm and the complete original hint, and exhaustively verifies the selector lift. An untouched-source versus count-only optimization pair measures the cost of introducing count coordinates; a second count-only versus parity pair isolates the lift. The paired `K = 3` root query is a separate conditional diagnostic: it clears the objective and hint, keeps the remaining original choices free, and imposes no makespan cap. The optimization runs retain the original objective and hint. Run from the repository root in slot S.

```sh
scratch=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:docs/research/native-proof-strength:. python -m scripts.build_slot run --slot S --who reduced-producer-parity --minutes 5 --purpose 'reduced compiler producer parity' -- python docs/research/native-proof-strength/reduced_producer_parity.py --out "$scratch/run" --budget 4
```
