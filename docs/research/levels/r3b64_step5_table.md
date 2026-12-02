# r3b64 pattern-library experiment

These historical runs compare the capped and uncapped constant generators on the r3b64 benchmark
recipe with the same open-all settings and the OR-Tools default seed. The capped export came from `0bd32582` and matches the
original bucketed-rows export byte for byte. The `f90798a7` export came from the development branch
that expands one-op derivations and applies the operand-subset filter from
[the dominance ledger](../../DOMINANCE_PRUNING.md). CA1 and CA2 specify the filter's dominance
conditions. The measured change combines cap removal and filtering. A filter-only measurement
would hold the uncapped generator fixed and toggle the filter.

The pre-#342 symmetry detector inserted four anchors in the capped model and none in the uncapped
model. The two solver results therefore also reflect different symmetry rows. Both runs reached
54 cycles with a bound of 49. The uncapped export offered 49 N-way encoding literals compared with
14 in the capped export. The time to 54 was 6.208 deterministic units versus 24.693 for one seed.
The benchmark emission's LP floor was not carried over to the changed alternatives.

| Level | Step | vars | domain width | cons | intervals | choice literals | status | best | bound | dtime used | to best | to OPTIMAL | restrictions |
|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---|
| 5 | 5a. Capped alternatives, historical open-all control (0bd32582) | 3317 | 1233754 | 16228 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 54 | 49 | 30.079 | 24.693 |  | old ConstChoice count and value caps (H)<br>checked symmetry before #342 (bug) |
| 2 | 5b. Uncapped alternatives with the subset filter (f90798a7) | 3345 | 1233796 | 16294 | 2527 | const_choice 11, const_choice_enc 49, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 54 | 49 | 30.846 | 6.208 |  | const-alt dominance filter (D) |

SHA-256 of `open-all-main.pb` (5a): `9b906796a96dc526bbe03c126c4b831ec0c7228cfba8e61677ec91f93fd3fbb0`.

SHA-256 of `open-all.pb` (5b): `bc7c200da65d49febb719bdeec40364c813ab44687a30631be77fc026d571e3c`.
