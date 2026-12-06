# Pricing the last two store dates before choosing their owners

The last three ticks of this native export can issue at most eight compulsory vector operations. Which instructions use their vector encoding determines whether those eight opportunities even exist. Five implied linear constraints expose this dependence before CP-SAT chooses a store date. All original instruction choices, precedence constraints, resource limits and the full makespan domain remain in the optimization model. [Native terminal audit](exact-terminal-shifts.md) · [Startup mode prices](launch-vector-loss.md)

## Projecting the choice of owners

There are 32 mandatory store owners and at most two stores can issue per tick. For each owner, one short-path instruction can supply a drain vector if the store is final or penultimate. Two other instructions can supply a drain vector only for a final store. Each opportunity has a distinct source shift bit. A zero bit selects its vector encoding. The source audit checks all 96 guards and the eight complementary scalar lanes of every instruction. The three launch bits are disjoint from these guards.

Write `u` for the owner's short-path vector bit and `v` for its number of long-path vector bits. A final owner earns at most `u+v` vector opportunities and a penultimate owner earns at most `u`. Each owner can receive at most one role. At prices `a,b ≥ 0` for final and penultimate roles, respectively, any assignment earns at most

```text
2a + 2b + Σ max(0, u+v−a, u−b).
```

The two role budgets account for the first two terms. The maximum pays each owner's largest positive surplus. This is the dual of a bipartite capacity assignment. For the six integer owner types here, the checker also computes the primal maximum directly. It enumerates all choices of up to two final owners and fills the two penultimate slots from the remaining short-vector owners. Across all 435,897 histograms of 32 owners, the minimum of the six prices below equals that maximum. Each price supplies the unique minimum for at least one histogram. Further scheduling constraints can reduce actual drain service. [Exhaustive checker](terminal_owner_prices_cases.py) · [Goemans, lecture notes on bipartite matching, §§2–3](https://math.mit.edu/~goemans/18433S07/matching-notes.pdf)

Let `F` count all unshifted terminal bits, `U` count short-path vector bits, `L` count owners with both long-path bits vector, `Z` count all-scalar owners, and `G` count all-vector owners.

| Final price | Penultimate price | Upper bound on drain vector service |
| ---: | ---: | --- |
| 0 | 0 | F |
| 1 | 0 | 2 + U + L |
| 2 | 0 | 4 + U |
| 1 | 1 | 4 + F − 32 + Z |
| 2 | 1 | 6 + G |
| 3 | 1 | 8 |

## Lifting the bounds to the full objective

Let `M` be the makespan, `K` count selected optional vector work, and `R` count the original scalar shifts outside the three launch bits. The previously proved launch row gives `6M + R − K ≥ 6197`. Its slack pays for idle vector capacity, including each of the eight terminal opportunities the chosen modes make impossible. Consequently `6M + R − K + H ≥ 6205` holds for every row bound `H` in the table. This argument applies across the original makespan domain. [Resource accounting](saturated-drain.md)

At 882 cycles, the first price requires at least `817 + K` shifts outside the three launch and all 96 terminal choices. The third price requires at least `877 + K` shifts outside the three launch and 32 short-path choices. The two counts refer to different overlapping sets of instructions. At 905 shifts and zero optional work, all eight drain opportunities are needed. The role assignment can supply eight precisely when at least two owners have all three instructions in vector mode and at least four distinct owners have their short-path instruction in vector mode.

Both experimental arms include the previously priced launch row and the same uniquely defined measurements. The candidate adds five unguarded linear constraints. The first and third prices use complementary source shift counts so that their large overlapping sums cancel explicitly. The other prices use exact Boolean conjunctions of two or three source bits. The model builder independently extends and checks the archived 883 assignment.

## What CP-SAT deduced

At the native full-model root with `M ≤ 882`, every store identity, date and encoding remains free. The launch-priced control and the five extra constraints give these reported marginal domains.

| Source quantity | Launch-priced control | With terminal owner constraints |
| --- | ---: | ---: |
| Shifts outside launch and the 32 short-path instructions | 873–918 | **877–918** |
| Shifts outside launch and all 96 terminal instructions | 809–918 | **817–918** |
| All scalar shifts | 905–918 | 905–918 |
| Optional vector issues | 0–5 | 0–5 |

The unrestricted mode probes consumed 2.322472 and 2.322067 deterministic units, respectively. Each reported 8,434 branches. Under the additional common conditions of 905 shifts and zero optional vectors, the all-vector owner count rose from a lower bound of zero to two, and the short-vector count rose from zero to four. Both previously had marginal range 0–32. Both upper bounds stayed 32. Those probes consumed 1.035972 and 1.035789 deterministic units, respectively, and each reported 7,896 branches. All four returned `UNKNOWN` at the configured root stop. The native optimum remains in [882, 883]. [Solver receipts](terminal-owner-prices-root.json)

## Reproduce

```sh
study=docs/research/native-proof-strength
python "$study/terminal_owner_prices_cases.py"
python -m scripts.build_slot run --slot S --who terminal-owner-prices \
  --purpose "Measure full native terminal-owner prices" --minutes 4 -- \
  env PYTHONPATH=packages/cpsat_lab:. python "$study/terminal_owner_prices.py" new-receipt.json
```

Pass `--export new-model.pb.gz` to write the candidate with its original optimization objective and complete extended hint. The common 882 cutoff is applied only in the probes.
