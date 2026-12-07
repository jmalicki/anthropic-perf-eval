# A guarded endpoint floor for the native three-arm packet bank

The unrestricted site-14 model has a verified 887-cycle assignment and now has a proved **885-cycle lower bound**. The proof covers bank, direct FLOW and copied vectors, and every original arithmetic, constant and scratch allocation choice. It uses the original 73,379-coordinate model with SHA-256 `e3ba517411c38491889f23f658180ad334814a5d51f7f20adf5eb2db8228eae5`. [Original joint model and assignment](README.md) · [Proof and matched results](service-receipt.json)

## Arithmetic required before the drain

The Boolean projection keeps source implementation groups, presence relations and integer Boolean encoding constraints. It counts every active ALU slot as one lane and every active VALU slot as eight. Whole-horizon issue limits apply on the same mode assignment. At a cap of 886 the minimum is 52,859 lanes for bank, 52,859 for direct and 52,891 for copies. The complete unrestricted projection also proves 52,859.

The drain projection gives a possible arithmetic issue credit only when its known mandatory STORE owners can fit later in the endpoint. Owners and their arithmetic dependents compete for their original ports. Positive path lags come from the source difference rows, either unguarded or under the issue's own presence literal. The owner relaxation grants service to issues with unproved owners. At a cap of 884, the projected lower bound on arithmetic outside the final three ticks is **52,783**. The STORE service uses 32 source clocks.

## Removing the startup credit

The guarded threshold projection gives at most **75** lanes of compulsory balanced or unguarded arithmetic in the first three ticks. The remaining optional intervals can add at most **16** lanes. This second charge considers whether each mode's native clock window intersects startup and takes the larger cost of complementary literals.

Every assignment with `makespan <= 884` would therefore require at least **52,692** lanes between the endpoint windows. There are **52,680** slots. The resulting exclusion needs no selected arm or fixed issue clock.

As a separate check, the shared five-tick LOAD/FLOW startup and three-tick STORE drain projection excludes 883 by 23 interior lanes. Its relaxation admits an 884-point at 52,547 lanes, so the tighter startup proof is necessary for the 885 floor above. The attempted 886 projections do not close the remaining gap.

## Reduced controls and native comparison

| Native fixture | Bank floor | Direct floor | Copies floor | Open floor |
| --- | ---: | ---: | ---: | ---: |
| Ordinary | 44 | 47 | 36 | 36 |
| 96 extra output rows | 74 | 58 | 58 | 58 |

The reduced service derives these floors from the original branch predicates, implied issue presences and resource windows. Both open floors equal verified copied-vector schedules. Removing the presence implications weakens the same controls to 20 and 55.

| Full unrestricted comparison | Incumbent | Lower bound | Deterministic units |
| --- | ---: | ---: | ---: |
| Original native rows | 887 | 883 | 2.001056 |
| One added service floor | 887 | 885 | 2.001056 |

Both solves returned the same complete 73,379-coordinate assignment as the checked hint. Only the scalar makespan floor differs between the models; the original implementation choices and scheduling constraints remain open.

## Reproduction

Generate `full.pb` and use the complete archived bank assignment from the [joint payload study](README.md). Run the solver comparisons under the S slot with one worker, seed zero, and the same two requested deterministic units per solver call.

```sh
study=docs/research/joint-packet-payload
export PYTHONPATH=packages/cpsat_lab:.
python "$study/reduced_service.py"
python "$study/compare_service.py" "$OUT/full.pb" "$study/887-assignment.json.gz" --target 884 --budget 2
```
