# Where public 861 saves work over native 895

On all nine sampled paths, public 861 executes **1,771 fewer arithmetic lanes** than portable 895 and **1,724 fewer** than the woven guarded 895. The D5–D9 cone plus the D10 address supplies most of that advantage. The largest additional gains are in the two shallow packet visits. Their exclusive issue counts suggest 568–578 arithmetic lanes of credit, but the best sampled combination of closed exterior cones recovers **294–297 lanes** after shared work and the existing R14 provider are charged once. With the D8 and D9 conversions priced, the combination still needs **167 more lanes on the seven-word arm and 157 on the eight-word arm**.

## Full issue ledger

Nine frozen inputs use seeds 1, 123, 9241, 0, 2, 7, 17, 42 and 2026. Each path is traced at its executed PCs with pre-bundle scratch semantics and the reaching store version of each loaded word. Each hash input and tail is matched to one of the 4,096 logical item-round cells by reference operand signatures. The fixed 895 paths use both header layouts. The public replay uses the published seven-word layout. All paths compare the 256 final Values words against the independent reference.

The ledger charges an entire physical issue when any of its lanes belongs to a cone. It walks both scratch inputs of observed data selects and tracks actual memory versions and indirect targets. A slot receives the exact set of semantic roots that reach it, and all slots with multiple owners share one bucket. The common ten-operation hash is matched separately and occupies complete issue slots. C5 deviations have their own owners. Executed slots with no path to a tracked value or effect retain their issue cost in the residual, including stores to a routing sink with no later observed reader. As a result, the partition sums to the complete physical tape on every input. The physical owner masks describe observed use; replacing a set also requires the closed-cut check below.

| Whole path | ALU | VALU | LOAD | STORE | FLOW | ALU + 8 × VALU |
|---|---:|---:|---:|---:|---:|---:|
| Public 861 | 10,307 | 5,149 | 1,684 | 1,434 | 849 | 51,499 |
| Portable 895 | 10,614 | 5,332 | 1,684 | 1,087 | 846 | 53,270 |
| Woven 895, 7 words | 10,631 | 5,324 | 1,684 | 1,087 | 782 | 53,223 |
| Woven 895, 8 words | 10,631 | 5,324 | 1,684 | 1,087 | 783 | 53,223 |

| Exclusive physical attribution, pooled lanes | Portable 895 | Public 861 | Paired credit |
|---|---:|---:|---:|
| Common hash core | 40,960 | 40,960 | 0 |
| C5 corrections | 1,024 | 768 | +256 |
| R0–R2 | 776 | 768 | +8 |
| R3–R4 | 768 | 512 | +256 |
| R5–R9 and D10 address | 5,038–5,048 | 3,427–3,439 | +1,603–1,614 |
| D10 payload and mix | 256 | 256 | 0 |
| R11–R13 | 777 | 769 | +8 |
| R14–R15 | 1,536 | 1,214–1,224 | +312–322 |
| Hash-only setup | 96 | 19 | +77 |
| Work with multiple owners | 2,019 | 2,474–2,504 | −485 to −455 |
| Dispatch-only work | 0 | 48 | −48 |
| Protected-effect ancestry only | 0 | 30–60 | −60 to −30 |
| Residual issued arithmetic | 10–20 | 201–213 | −195 to −186 |

The paired differences sum to 1,771 on each path. The seed-specific site masks carry the correlations between rows. Output stores have no arithmetic in their exclusive bucket. The common hash arithmetic excludes the extra C5 operation, so the 256-lane correction advantage already associated with the donor's encoded D8 node stays in the deep comparison. It supplies no separate exterior credit. On the portable side the two shallow visits each have 768 exclusive XOR lanes. The first visit contains eight parent XORs and sixteen child-arm XORs per group. The public first visit has 512, with 245 exclusive LOAD and 54 exclusive FLOW issues against 256 and 32 for the portable path. The public late visit has 509 exclusive XOR lanes on seed 1 plus its remaining address and key arithmetic. Its setup, dispatch and bank versions also appear in the shared and control rows. D10 uses exactly 256 LOADs and 256 mix lanes in both, after the address is supplied.

## Closing the cuts

The starting hybrid keeps the native woven hash and exterior, charges the exact physical public deep cone, and supplies the previously verified three raw tree slots on the seven-word path. It includes the native two-group all-field R14 provider, its separate startup literal rebindings, and 512 D8/D9 conversion lanes. At 860 it has one LOAD and nine FLOW slots available, with an arithmetic deficit of 463 or 453 lanes. The D10 reader accepts the donor address at zero extra issue cost under the [verified endpoint contract](d5-d9-boundary.md).

For each subset of six exterior sections, the checker removes a native issue only when every observed non-port scratch or memory consumer is also removed or already belongs to the replaced deep cone. The existing native startup and hash stay charged. The donor adds its backwards cone, including the actual D5 entry dependencies when R3–R4 is replaced. A whole late replacement includes the separately verified two-arm dispatch tables and target cone. The checker removes donor issue IDs already in the paid deep set. This also keeps the independently measured −11 LOAD startup literal credit disjoint from the R14 field provider. A whole late choice supersedes only the field provider's +160 arithmetic, −16 LOAD and +36 FLOW. Each subset is evaluated on all nine common paths. [Prior count for the native shared field provider](d5-d9-boundary.md#combined-860-screen) · [Late case ownership](two-region-stage1-dispatch.md)

| Exterior replacement | Arithmetic credit | LOAD credit | FLOW credit | Worst remaining arithmetic deficit, 7 / 8 words |
|---|---:|---:|---:|---:|
| D10 payload and mix | 0 | 0 | 0 | 463 / 453 |
| Final Values publication | −39 | −2 | 0 | 502 / 492 |
| R0–R4 | −118 | −10 | −2 | 581 / 571 |
| R14–R15 | −212 to −205 | +1 | +10 | 668 / 658 |
| R11–R15 together | +21–29 | −5 | −9 | 434 / 424 |
| **R0–R4 and R11–R15 together** | **+294–297** | **−2** | **+9** | **167 / 157** |

The largest union releases 5,648 native arithmetic lanes, 544 LOADs and 510 FLOW issues, then adds 5,511–5,514 donor lanes, 530 LOADs and 537 FLOW issues before applying the existing provider adjustment. Its worst remaining slack is −1 LOAD and +18 FLOW. On each sampled path the additional donor cone produces 44 protected write events at 12 distinct addresses and 360 input-frame write events. A compatible memory epoch, preserved frame and scratch placement are still required. Adding D10 or the final publication ties the largest sampled score and does not help its limiting resource.

Three original shallow tree VLOADs can be supplied by the retained native startup in the value-identity relaxation. They cover logical windows `[7,15)`, `[15,23)` and `[23,31)`. They are disjoint from the prior deep donation. Providing them at zero marginal issue cost gives the largest exterior replacement two LOAD slots of slack, while its arithmetic shortfalls stay 167 and 157. Readiness and allocation for sharing these raw vectors are open. The tested menu therefore leaves work in either the shallow replacement, the exact D8/D9 representations, or another independent exterior computation.

An independently emitted one-group native R4 child-readout provider saves eight lanes with either one extra vector FLOW issue or four scalar FLOW issues. It keeps LOAD and STORE totals fixed. The one-extra-FLOW version runs at 896 cycles and the four-extra-FLOW version runs at 895 on both layouts. These are physical one-group observations, so they cannot be added to an exterior union that has already replaced that R4 group. Even granting the +1 FLOW, −8 arithmetic trade to every group in the same family, nine spare FLOW slots could buy only 72 lanes while retaining the current late provider. The one-group witness was built from local research revision `84ed8ecb`.

The 861 path itself has only 101 pooled lanes free at 860, before dependency restrictions. Its separate fixed-graph endpoint certificate excludes ≤860 even with a relaxed scheduler. The full path's arithmetic advantage is therefore localization evidence. The mixed count screen binds its specific sampled cones and leaves other representations and scheduling choices open. The fixed-graph certificate was produced at local research revision `999827a8`.

## Reproduce and use the ownership receipt

Use the [paired captures](d5-d9-slot-budget.md), the [pinned woven image](woven-native-dual.md), and the two per-arm original-tree overlap receipts from the [two-region reproduction](two-region-stage1-dispatch.md#reproduction). The commands leave the public instruction archive in its ignored local cache.

```sh
python -m scripts.research.whole_tape_ownership "$PUBLIC/861.kernel.json" \
    "$OUT/graded/graded.kernel.json" --woven "$OUT/woven-native.kernel.json" \
    > "$OUT/whole-tape-nine.json"
python -m scripts.research.whole_tape_ownership "$PUBLIC/861.kernel.json" \
    "$OUT/graded/graded.kernel.json" --woven "$OUT/woven-native.kernel.json" \
    --arms "$OUT/arms" --woven-recipes docs/studies/native-woven-recipes \
    --budget "$OUT/d5-d9-860.json" \
    --setup-coverage "$OUT/861-matches-7.json" "$OUT/861-matches-8.json" \
    --joint --export-membership --export-ports | gzip -n -1 > "$OUT/whole-tape-stage1-nine.json.gz"
python -m pytest -q tests/test_whole_tape_ownership.py tests/test_d5_d9_boundary.py
```

The nine-seed receipt above has decompressed JSON SHA-256 `aade264b62a3ef7d8a757e0d8bfa3bb62a5cd645dc349fc3605f38a384601e23`. The receipt gives canonical prehash port witnesses `(round, item)`, the original and donor issue identities, and the preexisting deep and late sets. Issue identities are executed tick, engine and within-engine slot. The PC maps recover instruction addresses without storing the program. Membership groups are disjoint by construction. A hexadecimal mask includes an issue in trial `i` exactly when bit `i` is set. The trial's original and donor digests can be recomputed from the corresponding sorted issue list. Port matches are sampled. The receipt records slot ownership and transfer obligations for Stage 1 and leaves all-input compatibility and machine placement to subsequent checks.
