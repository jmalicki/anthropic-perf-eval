# What the native vector choices reveal at 882 cycles

The full native model charges one vector issue for each selected FMA and one for each active shared subtract producer. Write their combined count as `K`. At 882 cycles the certified service bound `60 M − 8 K ≥ 52877` gives `K ≤ 5`. This small budget has consequences that the original producer constraints communicate poorly at root. The [global service certificate](../native-proof-strength/global-service-certificate.json) identifies the source.

## An exact count relation for the full model

The [checker](../native-proof-strength/producer_parity.py) reads both activation arms of every producer. The active arm requires at least one FMA in its group, and the inactive arm requires zero. All 256 FMAs belong to exactly one group. Three producers serve 64 FMAs each. The other 64 producers serve one each.

Let `B` and `T` count active large and singleton producers, respectively. A singleton costs exactly two issues. An active large producer costs any integer from 2 through 65. Summing those integer intervals proves the full count relation. When `B = 0`, `K = 2 T`. Otherwise every integer from `2 (B + T)` through `65 B + 2 T` is achievable within the selector subsystem for any specific set of active producers. Timing and other constraints can still rule out individual assignments.

The candidate gives the solver two integer coordinates with a unique extension, `K = 2 Q + O` with Boolean `O`. It adds the bounds `B + T ≤ Q`, `O ≤ B`, `T + O ≤ Q` and `K ≤ 65 B + 2 T`. The odd-cost row on `T` follows by reserving at least one pair for a large producer whenever the total is odd. These rows are valid at every horizon. For an 882-cycle decision they imply at most two active producers across all 67 groups, while all native instruction choices stay free. At `K = 3` they require precisely one large group, two of its FMAs, and no singleton. At `K = 5` at least one large group must be active and at most one singleton can be active.

### What CP-SAT propagates

The two full-model arms share the certified weighted-service row and counting definitions for `K`, `B`, `T` and `B + T`. The candidate adds two variables and five rows. Both accept the archived 883-cycle assignment. For each root experiment we ask about `M ≤ 882`, clear the objective and hint, preserve all feasible solutions in presolve, request tightened original domains and stop after root propagation. Each run used one worker, seed zero and a budget of four deterministic units. The domains below are those reported on the submitted variables. The time includes presolve and probing. [Six matched root receipts](../native-proof-strength/producer-parity-receipt.jsonl)

| Optional cost | Baseline active producers | With parity | Singleton producers fixed false, baseline → parity | Their FMA choices fixed false, baseline → parity | Deterministic units, baseline → parity |
| --- | --- | --- | --- | --- | --- |
| Free | 0–67 | 0–2 | 0 → 0 | 0 → 0 | 2.307340 → 2.308691 |
| 3 | 0–64 | 1 | 0 → 64 | 1 → 64 | 2.408467 → 1.368256 |
| 5 | 0–67 | 1–2 | 0 → 0 | 0 → 0 | 2.303138 → 2.314018 |

At cost five CP-SAT also tightens the singleton count from 0–64 to 0–1. With cost free, each individual producer can still be selected in an abstract assignment with just two optional issues, even though selecting any three producers together is impossible. This explains the different behavior of individual domains and aggregate bounds. All six probes reported UNKNOWN, as expected for root-only runs on an undecided feasibility problem.

## An exact three-bit interface for the startup test

The [startup projection](README.md) asks whether the necessary service fits in the first seven ticks at `K = 5`. Only the three large-producer guard bits connect the timing model to the remaining selectors. The [interface checker](choice_interface.py) uses [CP-SAT Lab’s Boolean separator projection](../../../packages/cpsat_lab/docs/boolean-separator.md) to audit every row touching the 576 private variables, including enforcement literals. These variables occur in 391 linear constraints and 256 clauses. It asks Z3 about all eight assignments of the three shared bits, then replays each satisfying extension against the original integer rows. Exactly the six masks with one or two active bits extend. Replacing the detached component with this one sum constraint gives 8,085 variables and 28,383 constraints, down from 8,661 and 29,029. This substitution applies in the startup projection, where the later issue dates have already been projected away.

The six-tick witness also exercises both directions. Dropping its 576 private bits passes the compact model. Z3 reconstructs a completion for its boundary mask `101` and the reconstructed assignment passes every original six-tick row.

The seven-tick experiments used one worker, seed zero, linearization level two, the same 4,900 shared soft hints and a budget of 12 deterministic units per arm. The restricted experiment additionally required the 45 positive issue memberships in the first four ticks of the known six-tick witness. Every other issue membership stayed free. [Run receipts](choice-interface-receipt.jsonl)

| Seven-tick question | Original | Compact |
| --- | --- | --- |
| Calendar free | UNKNOWN, 12.000598 units, 48,667 branches | UNKNOWN, 12.000329 units, 44,499 branches |
| Keep the 45 earlier issues | INFEASIBLE, 0.164307 units, 7,365 branches | INFEASIBLE, 0.178283 units, 6,247 branches |

The existing six-tick witness has an early commitment that prevents it from reaching seven ticks. This proves a dead end for those 45 memberships taken together. It leaves other six-tick calendars and the full 882-cycle question open. The smaller encoding used fewer branches but more deterministic work on the decided instance.

## Reproduction

Run from the repository root with the project environment active, OR-Tools 9.15.6755, and Z3 installed. The lift check uses the archived witness without a new CP-SAT search.

```sh
export PYTHONPATH=packages/cpsat_lab:.
python docs/research/native-k5-startup/choice_interface.py --check-w6-lift
python -m scripts.build_slot run --slot S --who selector-interface --purpose 'seven-tick comparison' --minutes 5 -- python docs/research/native-k5-startup/choice_interface.py --budget 12
python -m scripts.build_slot run --slot S --who producer-counts --purpose 'native root domains' --minutes 8 -- python docs/research/native-proof-strength/producer_parity.py
```
