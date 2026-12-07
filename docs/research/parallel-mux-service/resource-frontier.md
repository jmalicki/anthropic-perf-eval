# Joint resource frontier for the banked 887 program

The fixed ALU/VALU representation cannot fit 860 cycles for these choices. Every allowed route still needs 5,162 original VALU issues, and six ports provide 5,160 slots at 860. For this fixed encoding the resulting lower bound is 861. Allowing arithmetic to move between engines yields a separate, more permissive frontier. [Native 887 program](README.md) · [Model receipts](resource-frontier.json)

## What the model charges

The source is the same combined 887-cycle tape used by the pointer-input and bank-observer studies, with ordered instruction SHA-256 `a08ce810a8276121cd1202431daeed5b26aaf3f54e8aa7b0d9f8c93b5ec6d5e8`. Keeping every original arm reaches all 10,515 ALU, 5,293 VALU, 1,671 LOAD, 1,279 STORE and 844 FLOW issues. [Original donor and address proof](pointer-inputs.md) · [Bank observers and native arm prices](../store-routing-887/README.md)

The choices cover 64 shallow lookup/readout regions, 32 R5 pointers, 32 R9 pointers and 32 R7 data ports. Each output can keep its original issue or request the dynamic input versions for its chosen replacement. R5 requests the existing R3 row address and the two lane predicates. R9 requests its two lane predicates. Shallow readout retains the established key, predicate and running-value inputs. Prices of zero for a replacement leave its new materialization and setup free. The original producers for its input versions still count, and shared producers count once.

The R7 observer proof identifies four possible data words and two actual predicates for every lane in both layouts. When the original arm remains, its existing reload and the 32 STOREs dedicated to that result stay in the model. Each replacement requests the same dynamic donor versions and pays the following additional issues. The remaining original effects stay as roots.

| Replacement | ALU | FLOW | STORE | LOAD |
| --- | ---: | ---: | ---: | ---: |
| Register copies with vector selects | 32 | 3 | 0 | 0 |
| Scalar selects with a final vector select | 0 | 17 | 0 | 0 |
| Hybrid route | 0 | 17 | 16 | 1 |

The R5 prices of 24 or 32 STORE plus one LOAD and the optional R9 price of eight STORE plus one LOAD are sensitivity parameters for pointer materialization. The full work and scratch requirements of combining the shallow and pointer routes are still open.

## Whole-horizon and interior capacity

Each solve receives two deterministic units with one worker and seed zero. The objective counts changed groups across the four families. The whole-horizon rows enforce each issue port directly. The pooled rows use 60 arithmetic lanes per tick to permit redistribution between ALU and VALU while keeping the other port limits.

The interior rows also limit arithmetic to 51,480 lanes across ticks 1 through 858 at a horizon of 860. An original arithmetic issue is charged there only when every allowed operand route requires an earlier real issue. Every observed root is a real STORE or a store-retention gate whose incoming edges are all real STOREs, so any live arithmetic issue also has a later real use. The register-copy arm has 32 additional interior ALU issues. The proved data versions all require earlier real producers, and the copies serve its later FLOW selectors.

To obtain the fixed-engine lower bound independently of CP-SAT, accumulate the ancestors required by each arm, intersect those sets at each selectable output and take the union at the roots. This retains the 5,162 unavoidable VALU issues even with all R7 forms and all pointer and shallow choices open. The receipt pins the identities of these issues by digest.

| R7 and pointer prices | Whole-horizon minimum changes | Interior minimum changes |
| --- | ---: | ---: |
| Source only, both pointer costs granted | 89 | 103 |
| Source only, R5 price 24 | 108 | Infeasible |
| Register copies available, R5 price 24 | 108 | Infeasible |
| Register selects available, R5 price 24 | 99 | 113 |
| Hybrid available, R5 price 24 | 108 | 120–124 |
| All R7 arms, R5 price 24 | 99 | 113 |
| All R7 arms, R5 price 32 | 110 | 120 |
| All R7 arms, R5 price 24 and R9 price 8 | 99 | 114 |
| All R7 arms, R5 price 32 and R9 price 8 | 110 | 123 |

Pointer prices name STORE fees. Each priced pointer also pays one LOAD. Other new pointer work remains free. The hybrid-only interior row has a checked 124-change witness and a lower bound of 120 changes after its deterministic budget.

At R5 price 24 with free R9 and the interior row enabled, one minimum solution chooses 32 R5, 11 register-select R7, six R9 and 64 shallow groups. It uses 51,479 interior arithmetic lanes, 1,695 STOREs and 735 FLOW issues. At R5 price 32 and R9 price eight, the optimum needs 123 changes. Its witness uses all 51,480 interior arithmetic lanes and all 860 FLOW issues, with 1,719 of the 1,720 STORE slots.

## Paying the existing shallow XORs

The paid shallow scenario retains the real XOR of the selected tree word with the incoming hash at each shallow root port. Both arms use its original ALU issue cost. This preserves all 512 existing XORs whenever their outputs are reached. All 512 belong to the unavoidable interior set.

With all R7 options open this gives **51,757** mandatory interior lanes, 277 over the 51,480 slots at 860. The resulting floor is **865 cycles** even with pooled arithmetic and unknown supplier work still free. The lower bound comes from the shared ancestor intersection, independently of search. The joint CP-SAT solve at 860 also reports infeasible. The paid row keeps the original ALU issue total when all original arms are selected.

The witnesses satisfy the modeled inequalities and are checked by rebuilding their selected dependency graph. They leave exact issue dates, scratch placement, unpriced new pointer/shallow work, and the combined memory schedule open.

## Reproduction

Use the normal banked combined build from the native 887 study. Run the frontier with the original SSA and physical kernel in the same directory. Use the repository's S slot.

```sh
study=docs/research/parallel-mux-service
PYTHONPATH=. python scripts/build_slot.py run --slot S --who resource-frontier --minutes 8 \
  --purpose 'Compare joint bank routes at 860' -- python "$study/resource_frontier.py" \
  "$OUT/combined" "$OUT/resource-frontier.json" --matrix
```

Use `--pay-shallow-xor --pooled --interior` instead of `--matrix` for the paid XOR case.

The general solver is tested against all nine arm selections and 64 simultaneous capacity settings on a separate nested DAG. The independent enumeration checks witness membership, exact shared source work, explicit arm prices and optimum change counts. The previous single-resource `frontier.json` and `pointer-inputs.json` receipts regenerate byte for byte.
