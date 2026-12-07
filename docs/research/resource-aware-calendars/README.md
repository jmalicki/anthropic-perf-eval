# Resource-work priorities for native calendars

On the open seven-round native model, two generic priority policies produce **128 cycles**, one cycle below the [129-cycle checked priority hint](../native-calendar-hints/README.md). The transitive resource-work policy and its path-only ablation reach the same makespan and the same early LOAD band. The work term changes the emitted calendar, with no measured makespan advantage in this source.

| Policy | Distinct proposed calendars | Best proposed | Verified native replay | Peak live scratch words |
|---|---:|---:|---:|---:|
| Prior native priority hint | — | 129 | 129 | 513 |
| Structural priorities with no hint dates | 32 | 150 | — | — |
| Source hint and path priority, with resource-work terms omitted | 24 | 128 | 128 | 507 |
| Source hint, path priority and positive transitive resource work | 88 | 128 | 128 | 512 |

The experimental constructor counts distinct predecessors or successors of each issue by engine, converts their demands to service time at that engine's capacity, and uses the largest service time alongside precedence path length in the priority. The fixed portfolio compares serial earliest-slot placement and ready-at-tick dispatch, with reverse and forward justification. Both placement methods check the selected engine capacities at every issued tick. When enabled, the input model's own ordinary compiler hint provides a relative priority. The experiment uses neither the existing 129-cycle assignment nor a per-operation deadline as a scheduling input. It adds no compiler defaults.

The first strict candidate from each of the two successful arms passed the entire original native model, including scratch. Each completion fixed the proposed issue dates and the source hint's live resource membership. The original model has all seven implementation choices, and both resulting assignments use the seven original alternatives. Each completion consumed 0.00000368 deterministic units of its 0.1-unit allowance with one worker and seed zero. Native lowering and symbolic stored-word checks passed on both benchmark headers, as did full simulation on seeds 123 and 9241 under each ABI.

## Early LOAD band diagnostic

The [H123 VALU conflict](https://github.com/jmalicki/anthropic-perf-eval/tree/9c9eead4) rules out eight simultaneous early LOAD deadlines at that horizon: they would confine 247 VALU issues to ticks 3–43, with capacity for 246. We applied those diagnostics after generating the calendars. The two new 128-cycle tapes have the same dates for all eight LOADs, advancing six, holding one and delaying one relative to 129. Their actual early VALU use rises from 236 to 238. All eight LOAD dates remain later than the H123 deadlines. The experiment therefore produces checked 128-cycle incumbents while leaving the H123 feasibility question open.

| Eight LOADs in source order | Dates |
|---|---|
| H123 conflict deadlines | 37, 41, 45, 49, 53, 57, 60, 63 |
| Prior 129-cycle witness | 41, 46, 51, 55, 59, 63, 66, 69 |
| Both 128-cycle witnesses | 38, 45, 49, 54, 58, 62, 66, 70 |

## Reproduce

Run from the repository root in the project Python environment. Use the shared solver lease for the last two commands. The assignment output files must be new.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/resource-aware-calendars
source_model=docs/research/late-bit-affine-join/open.pb.gz
python "$study/search.py" "$source_model" --incumbent 129
python "$study/search.py" "$source_model" --incumbent 129 --use-model-hint --omit-work \
  --complete 8 --assignment "$OUT/path-only.json"
python "$study/search.py" "$source_model" --incumbent 129 --use-model-hint --require-work \
  --complete 8 --assignment "$OUT/work.json"
```

For replay, use the [native lowering procedure](../native-calendar-hints/README.md#reproduce) with `--offer`, the original offered `model.pb`, and either archived assignment as `solution.json`. [Assignments](assignments.json.gz) · [Completion, physical and window receipts](receipt.json)
