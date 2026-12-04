# Exact terminal shift choices

On the archived native export, every possible compulsory ALU issue in the final three ticks is a lane of a shifted vector operation. Its original positive shift bit, mandatory store owner, and eligible terminal store dates match the complementary VALU issue. This supplies an ALU upper bound and therefore a **lower bound on the original shifts among the terminal owners**. [Two unconditional native resource inequalities](global-service.md)

## Source audit

The audit reconstructs the two resource rows and checks their original model digest. It extracts both cumulative payloads from the original protobuf, checks unit demands, and counts exactly 3,239 fixed core ALUs and eight core ALUs per positive native shift bit. It verifies these bits against the unconditional definition of `total_shifted_ops`.

Translate issue and store clocks by the difference between the source makespan upper bound and the actual makespan. The original precedence differences and presence guards still hold. Reclosing the translated graph finds 864 compulsory issue intervals that could reach the last three ticks. All 96 VALU and 768 ALU intervals have a positive-lag path to one mandatory store each. The audit finds no clock requiring a separate broadcast or capacity exclusion. It groups by owner, relative store date, and original shift bit. Every group comprises one negative-guard VALU and eight positive-guard ALU lanes. Each of the 32 owners has one group if penultimate and three if final. The penultimate group is among the final three.

For each eligible triple, the added Boolean is true exactly when the store has that date and the original positive shift bit is true. The timing check is an equality and its complementary domain. Three Boolean clauses enforce the conjunction. Call the sum of these Booleans `X` and the sum of eligible choices over the actual store dates `C`. The latter is one per penultimate store and three per final store. Native store capacity gives `C ≤ 8`. Every source assignment uniquely determines the new variables. The archived makespan-883 hint has `C = 8` and `X = 0`, and replay checks every constraint of the augmented model under its extended hint. A second full 883 assignment changes only `shift_878` and the original total shift count, from 904 to 905. The eight ALU lanes for this middle operation issue at tick 8 with the source clocks. It also replays against the augmented model and keeps all eight actual drain VALUs, with `C = 8` and `X = 0`.

## Demand and terminal choices

Let `M` be makespan, `S` the original shift count, and `K` the 323 original optional VALU choices counted in the middle of the two-row proof. Realized compulsory drain issues satisfy `A_drain ≤ 8X` and `V_drain ≤ C − X`. Some eligible operations may issue earlier; the inequalities use upper bounds on drain service. With at most 12 ALUs per tick before the drain, at most 14 compulsory VALUs in the first four ticks, and six VALUs per subsequent middle tick, the exact core demand counts imply

```text
3239 + 8S ≤ 12(M − 3) + 8X
6177 − S + K ≤ 14 + 6(M − 7) + C − X
```

These rows apply across the original makespan domain. At H882 the vector row gives `905 + K + (8 − C) ≤ S − X` and the ALU row gives `S − X ≤ 913`. In the branch `S = 915, K = 5, C = 8`, the vector argument allows `0 ≤ X ≤ 5`, while the ALU row requires at least two terminal shifts. The earlier pooled vector row in #557 gives the same upper bound on X under these fixed store dates. [Pooled terminal vector choices](https://github.com/jmalicki/anthropic-perf-eval/pull/557)

### The five-choice branch and the four-tick frontier

Let `A₄` and `V₄` count actual core ALU and VALU issues in ticks 0–3. At H882 the exact startup counts give `8(S − X) ≤ 7261 + A₄` and `S − X + V₄ + C ≥ 927 + K`. For `K = 5`, combining these inequalities and `C ≤ 8` gives `A₄ + 8V₄ ≥ 131`. If `V₄ ≤ 10`, physical ALU capacity gives at most 128 weighted lanes. At `V₄ = 11`, the independently proved A₄ ceiling of 42 gives at most 130. The remaining cases all give `S − X + V₄ ≤ 924`.

| Actual `V₄` | Proved upper bound on `A₄` | Upper bound on `S − X` | Required `X` at `S = 915` |
| ---: | ---: | ---: | ---: |
| 12 | 38 | 912 | 3 |
| 13 | 30 | 911 | 4 |
| 14 | 22 | 910 | 5 |

The vector demand also gives `S − X + V₄ ≥ 924 + (8 − C)`. Thus every H882 schedule with five optional VALU choices must have `C = 8` and `S − X + V₄ = 924`. The listed pairs are necessary and have no full schedule witness here. The paired probe below uses the simpler two-row formulation without adding the four-tick frontier. [Four-tick service frontier](https://github.com/jmalicki/anthropic-perf-eval/pull/556) · [Width-14 ALU accounting](https://github.com/jmalicki/anthropic-perf-eval/pull/553)

## Reproduce

Both arms of the root probe set `M = 882`, `S = 915`, `K = 5`, and translate the four actual terminal store owners from the 883 hint to their equivalent relative dates. The original shift bits for those owners remain free. Both arms contain the exact date/shift channels and the vector row. The candidate adds one scalar row. The control reported `X` in `[0, 5]` and the scalar row narrowed it to `[2, 5]`. All eight original shift bits individually retained domain `[0, 1]`. OR-Tools 9.15.6755 used one worker and seed zero. Both arms returned `UNKNOWN` at the requested root stop with zero branches and consumed 0.286033 deterministic units each out of four. These are marginal domains under the fixed branch conditions. [Matched root receipt](exact-terminal-shifts-root.json)

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/exact_terminal_shifts_cases.py"
python scripts/build_slot.py run --slot S --who native-exact-terminal-shifts \
  --purpose 'Matched H882 S915 K5 terminal choice root probe' --minutes 5 -- \
  env PYTHONPATH=packages/cpsat_lab:. python "$study/exact_terminal_shifts.py" \
  "$study/native-control.pb.gz" --probe --budget 4
```
