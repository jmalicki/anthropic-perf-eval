# Why the pitch-four program needs at least 884 cycles

The four-word record layout with half of the R9 groups using the full bias has a physically replayed 885-cycle schedule. A case split on one shared R5 consumer raises its unrestricted native scheduling floor from 883 to **884**. The graph contains the original compiler's complete menu of instruction encodings, scratch limits, issue capacities, dependencies and possible issue dates. Other record layouts and upstream program rewrites have different feasible sets. [Native layout and replay](relative-stored.md) · [Machine-readable certificate](consumer-split.json)

## Where the reference saves work

The 885-cycle tape and the 861-cycle reference differ by 1,440 arithmetic lane slots over the whole run. On each of two frozen inputs, the native tape executes **1,274 more lanes** and leaves **166 more idle**. They execute identical amounts of hash arithmetic, hash correction and node mixing. Round 5 now costs 256 address lanes in both. The reference saves another 768 in R7, 128 in R9, 16 in R3 and 32 in R14. Together these account for 944 of the 1,274 extra operations. [Traced instructions and operands](consumer-roles.json) · [Reference provenance and memory usage](../reference-stage-gap/instruction-families.md)

| R7 work on the native tape | Executed lanes | Reaching operands |
| --- | ---: | --- |
| Copy the stored field into a vector operand | 256 | Scalar add of a lane loaded from a prior vector store and an initial zero |
| Form the digit | 256 | Multiply-add fed by two bit masks and an addition |
| Compute the pointer | 256 | Multiply-add fed by that digit, a broadcast, and the copied field |

The reference carries lane-specific addresses through stores and reloads, then reuses the reloaded word at R9. Reproducing the R7 arithmetic saving requires paying for that route and the downstream consumer. Even granting free removal of all 768 native R7 lanes would leave 52,005 arithmetic lanes, 405 over the machine's total capacity at 860. This counterfactual holds the rest of the native tape fixed.

## An encoding choice changes the latest issue date of its operands

The existing certificate counts 52,773 guaranteed lanes, at least 99 idle lane slots in the first three ticks and at least 100 in the last three. That gives 52,972 required slots. The last figure allows 16 lanes of setup work to execute in the drain because its use depends on the selected encoding. The startup projection reaches its 81-slot ceiling in the first three ticks.

The checker searches the native proto for choices with a priced interior instruction. It looks for opposite guards that each connect a potentially late producer to a consumer already required to finish before the drain. It ranks candidates by the smaller of the two producer reuse counts. On this model it picks one of 32 consumers of two shared R5 values. This screen only determines which Boolean to try. Each bound then comes from the original linear rows activated under that Boolean and the existing source-checked endpoint proof. [Case construction](consumer_split.py)

| Consumer encoding | Unowned drain credit remaining | Endpoint requirement | Additional interior arithmetic | Required slots |
| --- | ---: | ---: | ---: | ---: |
| FLOW vector select | 0 | 52,988 | 0 | 52,988 |
| VALU multiply-add | 8 | 52,980 | 8 | 52,988 |

The FLOW case needs the prepared select operand early. The VALU case can leave up to eight lanes of that preparation in the drain, but adds an eight-lane multiply-add strictly between the endpoints. The common consequence is `60 × makespan ≥ 52,988`. An 883-cycle schedule has only 52,980 slots. The proof uses the source's maximum horizon and covers every assignment to the other choices. Encoding-first analysis recovers a bound that independent minima for setup and instruction cost miss.

## Matched native solves

Every full-model run used one worker, seed zero and a two-unit deterministic budget. The original model, the earlier floor, and the split floor each returned the same complete physical 885-cycle assignment with 8,446 branches. Their reported bounds were 880, 883 and 884 respectively. Each consumed 2.1051 deterministic units. At a cap of 883, the first two models remained unresolved after 2.0859 and 2.0946 deterministic units. Adding the proved 884 floor let presolve reject that cap in zero branches. These solve budgets exclude the work to construct the certificate. Its receipt reports each startup projection separately.

## Reproduction

From the repository root, export the pitch-four model and replay its original full assignment with the commands in [the layout study](relative-stored.md). The case checker accepts an unmodified proto and the previously replayed assignment. Run solver commands in the S slot.

```sh
study=docs/research/ssa-gather-fields
PYTHONPATH=packages/cpsat_lab:. python "$study/consumer_split.py" \
  "$OUT/best/model.pb" "$OUT/best/charged/solution.json" "$OUT/consumer-split.json"
PYTHONPATH=. python "$study/consumer_roles.py" "$OUT/best/charged/kernel.json" > "$OUT/consumer-roles.json"
```
