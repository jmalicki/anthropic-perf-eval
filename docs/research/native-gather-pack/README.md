# Native SSA gather packing

The native CP-SAT scheduler can retain eight scalar ALU rows fed by a gather or schedule one equivalent vector operation. The compiler discovers candidates from canonical SSA definitions and assembled vector lanes, then uses the existing alternative scheduler to select an implementation. Gather loads still perform the original memory accesses. The packed input occupies a contiguous scratch block from its first lane write through its last read. Discovery rejects unsupported operations and shapes whose reaching definitions or lane order cannot be established. This pass is opt-in through `--cpsat-gather-pack-choice` and is independent of the benchmark-specific inputs below.

Discovery requires a direct reaching definition for every scalar load, an unambiguous lane mapping for the other operand, and a reader for every issued scalar result. A select that uses the assembled result as its conditional delta or as an input to a potentially shared subtraction retains its original scalar producers. The scratch model reserves an independently assembled operand in both implementations. Pool-based scratch, section solves and programs with unsupported control flow retain their existing forms.

## Reduced physical controls

Each arm uses a budget of 1 deterministic unit, one worker, seed 0 and a zero gap target. The table reports optimal makespan and consumed deterministic time. Every arm reached a lower bound equal to its objective, allocated within its scratch budget, lowered to physical instructions and replayed against expected memory. The fixtures cover a vector consumer and an individual lane consumer.

| Fixture | Original scalar | Forced packed | Open | Open selection |
| --- | ---: | ---: | ---: | --- |
| Gather with one ALU slot | 11 / 0.016636 | 8 / 0.000986 | 8 / 0.020356 | Packed |
| Gather with a competing chain and one VALU slot | 13 / 0.236573 | 14 / 0.132254 | 13 / 0.000885 | Scalar |

The reduced tests also replay three input patterns, including unsigned wraparound. Run the `original_and_packed_choices_both_lower_and_replay` and `competing_vector_chain_keeps_the_original_choice` tests in [`gather_pack.rs`](../../../scheduler_rs/src/kernel_builder/transform/gather_pack.rs). The first fixture forces the packed selector in the alternative model. The second compiles the packed implementation as fixed SSA before scheduling it.

The current-main reconciliation also checks a reader of one result word issued at tick 20 or later. Both fixed implementations lower with a second, independently assembled source vector, reuse scratch across a read and write in the same tick, and replay three memory patterns. A native pipeline test covers both a shared-subtraction arm and a delta equal to the false arm. Each retains the scalar operations through scheduling, allocation and physical replay. With the option off, the 2-round, batch-16 default, shift-valu, const-load and makespan-objective controls produced byte-identical model and kernel files relative to the merged compiler.

### Hint-free reduced controls

All six cold solves reached the same optima as the native physical controls. In scalar/packed/open order, they consumed 0.017439/0.001851/0.118969 deterministic units on the ALU-constrained input and 0.241360/0.251131/0.105009 on the VALU-constrained input. Every solve used one worker, seed zero and a budget of one deterministic unit. The [receipts](reduced-cold.json) include the open model digest and bound for each arm.

To reproduce, set `CPSAT_EXPORT_MODEL_DIR` to a fresh directory for each native fixture and run each fixture in a separate test process. The first fixture above writes its open model as `model_002.pb`. The competing-vector fixture writes its open model as `model_001.pb`. Run the following for each open model, with a fresh output directory.

```sh
python docs/research/native-gather-pack/run.py cold "$open_model" "$results" --expected-gathers 1 --expected-groups 1 --budget 1
```

## Historical whole-kernel native CP-SAT

The full results below depend on the separately developed origin-certificate importer. The public 889-cycle source instead has 256 vector loads at R8 and no scalar gather loads at that stage. This transformation requires scalar load producers and therefore offers no R8 gather packing on that source.


The [graded plan](../../studies/stage1-graded-883-plan.json) uses 16 rounds, batch 256 and height 10. Both ordinary builds use the narrowed SSA from the same [native origin certificate](https://github.com/jmalicki/anthropic-perf-eval/pull/756), which selects 512 narrow loads. With the flag enabled, CP-SAT sees 64 gather choices and 124 Boolean select choices. These runs use the scalar incumbent from the production warm start, one worker, seed 0, interleaving, makespan with a zero gap target and native OR-Tools 9.15.9999. The integrated compiler revision was `d07ccde6`, corresponding to gather-branch revision `951a13a6` plus the certificate bridge.

| Native arm | Variables | Constraints | Status and stop | Incumbent | Lower bound | Gap | Deterministic time used / budget |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| Original scalar | 72,396 | 348,333 | Feasible, deterministic budget | 883 | 880 | 3 | 12.000037 / 12 |
| Gather choices open | 75,148 | 352,845 | Feasible, deterministic budget | 883 | 879 | 4 | 12.000065 / 12 |

Both builds chose the scalar gather form throughout and emitted the same tape (`5c09684d7d2f5b400a3518946e75f515368226a09d1243e9d156dff4b0d49b02`, compact JSON SHA-256). Both used 1,186 peak live scratch words and reached address 1,256. The tape matched the reference values and preserved the protected memory frame on both ABIs with seeds 123 and 9241. With packing available, the solver kept the 883-cycle incumbent and left a four-cycle proof gap. The stronger bound of 880 applies to the scalar-only model.

## Matched cold CP-SAT

The three arms share the native open export (`a139b4a25de226ec191c4675797239b98622e6dd4213a0965f308abc618bd44b`, SHA-256). Each removes the solution hint and uses the same OR-Tools version and search settings at 12 requested deterministic units. Scalar and packed fix the corresponding selector at every gather site. The open arm leaves all 64 selectors free. Boolean select choices remain free in all three arms. The first two arms compare uniform choices, while the open arm can choose a different implementation at each site.

| Cold arm | Status and stop | Incumbent | Lower bound | Gap | Deterministic time used / budget |
| --- | --- | ---: | ---: | ---: | ---: |
| Fixed scalar | Unknown, deterministic budget | — | 879 | — | 12.086659 / 12 |
| Fixed packed | Unknown, deterministic budget | — | 879 | — | 13.805712 / 12 |
| Gather choices open | Unknown, deterministic budget | — | 879 | — | 13.272499 / 12 |

All three interleaved runs consumed more than the configured deterministic limit. Each returned the same lower bound, and none found a feasible schedule from a cold start. The 883-cycle native tape remains a verified feasible schedule for the open and scalar arms via the warm runs above. The cold runs leave the relative whole-kernel makespan of the uniform implementations unresolved.

## Combined model with choice-aware bounds

With the clock bounds from [#758](https://github.com/jmalicki/anthropic-perf-eval/pull/758) and the gather choices from [#759](https://github.com/jmalicki/anthropic-perf-eval/pull/759), the ALU and VALU capacity row requires 52,629 ALU-equivalent lanes to issue in cycles `[1, H − 1)`, at 60 lanes per cycle. A makespan of 879 supplies 52,620 lanes, nine too few, so the combined model has a lower bound of 880. At 880 the row has 51 lanes of slack. At 860 only 51,480 lanes fit, a shortfall of 1,149. This is a capacity proof from the combined export. Its model was byte-identical before and after the explicit scratch-input change in #759 (`198d792b2c659cd0c5f8b885ea572676959ee242dbae3b04ddca561e28301161`, SHA-256).

With this row enabled, native CP-SAT returned 883 with bound 880 in 12.001493
deterministic units, versus 883 with bound 879 in 12.000065 without it.
The 883-cycle tape is byte-identical and replayed on both ABIs and seeds.
The lower bound moved while the schedule stayed the same.

A separate test gave presolve the known 883-cycle upper bound directly.
On the combined export above, set the upper endpoint of the sole objective
variable's domain to the verified hint value 883, leaving the complete hint
and all constraints intact. Run the native solver with the same parameters.
Its initial makespan interval changed from [880, 12217] to [880, 883]; both
solves then had the same incumbent and remaining [880, 882] search interval.
At 12.000471 deterministic units the upper-bound treatment returned 883/880
with the same solution fingerprint. Earlier access to the incumbent narrowed
presolve domains but did not close another cycle in this comparison.

## Reproduction

Use a full checkout with this branch and the changes from [#756](https://github.com/jmalicki/anthropic-perf-eval/pull/756) integrated, then install the release extension with `scripts/build_scheduler_rs.sh --release`. For the recorded experiment the [driver](run.py) expands the committed graded plan with the native option overrides in `compile_native`. The `ssa` arm exports the matching transformed SSA before scheduling. The native builder verifies the certificate against the SSA on import. With the compiler and solver versions above, the measured certificate has SHA-256 `7b88140cdbeb0d1ae487be195ca322e3c5efbb3d44b144be759b47e14f721293`.

From the root of that checkout, use newly created output paths. Run the certificate planner and CP-SAT commands under the shared `S` lease where applicable (`python -m scripts.build_slot run --slot S ... -- COMMAND`), using the installed native `sat_runner` for the cold comparison.

```sh
export PYTHONPATH=.
study=docs/research/native-gather-pack/run.py
python "$study" native ssa out-ssa
python scripts/narrow_gather_origins.py out-ssa/ssa.json out-ssa/narrowed.json \
  --certificate out-ssa/certificate.json --budget 2
python "$study" native scalar out-scalar --certificate out-ssa/certificate.json
python "$study" native open out-open --certificate out-ssa/certificate.json
python "$study" cold out-open/model.pb out-cold
```

The native receipt records the verified tape and CP-SAT status, incumbent, lower bound, gap, consumed deterministic time and model size. The cold receipts come from the exported scheduling model. A response without a solution has no incumbent or gap, even if its CP-SAT summary prints an `objective` value. An external time stop makes an arm incomplete at its consumed deterministic time.
