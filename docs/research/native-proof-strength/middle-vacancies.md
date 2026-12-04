# Terminal store counts and middle vacancies at 882

The 882-cycle control must reserve six VALU slots and at least nine ALU slots for charged and compulsory work in every middle tick whenever its terminal store credit just meets the required rounded threshold. This condition applies to six different store-and-mode branches. The strongest branch has five charged options and two credit-bearing stores on each of ticks 880 and 881.

## Exact accounting

Let `P` and `D` be the actual compulsory arithmetic lanes issued in ticks [0,3) and [879,882). At horizon 882, the source-bound startup proof gives `P ≤ 74` and the three-tick drain proof gives `D ≤ 64`. The compulsory total is 52,655 lanes. The 876 ticks in [3,879) have 52,560 weighted slots, with one lane per ALU slot and eight per VALU slot. Each of the 323 certified charged literals contributes one distinct, noncore VALU issue when true, and that issue lies in the middle. Let `K` count these true literals. [Startup and drain certificates](README.md)

Let `I` be the actual weighted vacancies in the middle, and let `U` count the weighted middle work outside the compulsory and charged sets. Exact work conservation gives

```text
I + U + (74 - P) + (64 - D) + 8K = 43.
```

Thus `I + U` counts vacancies relative to the compulsory and charged sets. An uncharged arithmetic instruction uses physical capacity and still leaves a vacancy in this count. In particular, whenever `I + U ≤ 3`, no uncharged VALU issue fits in the middle. Each of the 876 ticks must carry six counted VALU issues and at least nine compulsory ALU issues.

The source audit independently reconstructs all 323 charged literals and checks their digest against the startup certificate. Their individual issue bounds lie within [4,846], inclusive. Tick 3 and ticks [847,879) therefore have only compulsory contributors to the counted arithmetic work.

## Rounded store staircase

Let `s₀` and `s₁` count the 32 eligible drain-owning stores that actually issue at 880 and 881, respectively. The checked owner credits give `D ≤ 8s₀ + 24s₁`. This is an upper bound on actual drain work. In particular, the actual work may have a scalar remainder. Substituting the owner credit and the prefix cap into the conservation identity yields

```text
s₀ + 3s₁ ≥ K + 3
q = s₀ + 3s₁ - K - 3
I + U ≤ 3 + 8q.
```

For example, with one eligible final store the model permits at most two charged choices. With two eligible final stores and one penultimate store, four charged choices force `q = 0`. Five charged choices require both eligible owner slots at each terminal tick.

| Charged choices K | Stores at 880 | Stores at 881 | Minimum actual drain lanes | Maximum counted middle vacancies |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 1 | 21 | 3 |
| 1 | 1 | 1 | 29 | 3 |
| 2 | 2 | 1 | 37 | 3 |
| 3 | 0 | 2 | 45 | 3 |
| 4 | 1 | 2 | 53 | 3 |
| 5 | 2 | 2 | 61 | 3 |

These are the tight cases with `q = 0`. They all require `P ≥ 71`. One unit of surplus credit permits at most one counted VALU vacancy across the entire middle. The optional model writer appends the rounded count inequality with an exact `makespan <= 882` guard and store events. It preserves the original model rows, variable domains, objective and hint values.

The independently checked FLOW window also gives `A + T₁ ≤ 23 + F` at 882, where `A + T₁` counts constant sites choosing FLOW and `F` counts FMA selects. At its upper edge `A + T₁ = 27`, the producer proof forces four FMA selects and one active shared subtract, hence `K = 5`. This startup count therefore forces the tight four-store branch. With at most one eligible final store, the staircase gives `K ≤ 2`. Each positive FMA count requires an active shared subtract, so `F ≤ 1` and `A + T₁ ≤ 24` in that terminal branch. [Source-bound FLOW window and producer count](../native-relative-engine-windows/README.md)

## Boundary checks

The archived optimal width-four forward projection attains 134 compulsory lanes. Its three-tick bound is 74, so the same projected assignment can use all 60 weighted lanes on tick 3. The first middle tick alone permits the tight branch's occupancy requirement in this projection. [Startup-width receipt](startup-widths.jsonl)

At the other boundary, the one-tick translation of the 883 hint yields 54 compulsory lanes at tick 878 and 64 in the drain. Moving three scalar issue clocks and one dependent completion clock from 877 to 878 yields 57 lanes at tick 878 while keeping the 64-lane drain. The replay checks all 43,568 rows in the five-tick reverse projection. Both ticks 877 and 878 then contain six VALU and nine ALU issues each. Their combined six vacancies still exceed the tight branch's entire middle allowance. These checks establish feasibility of individual boundary requirements in the corresponding projections. The joint middle vacancy condition and the full 882 decision remain open. [Source-bound accounting and replay](middle-vacancies-receipt.json)

## Reproduce

Run from the repository root with Python OR-Tools 9.15.6755. Both scripts compute and check their results directly. To write a strengthened proto, pass `--write-model` and a new output path to the first command.

```sh
src=docs/research/native-proof-strength/native-control.pb.gz
python docs/research/native-proof-strength/middle_vacancies.py "$src"
python docs/research/native-suffix-projection/middle_vacancy_witness.py "$src"
```
