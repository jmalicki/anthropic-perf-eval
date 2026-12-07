# Which fixed-tape windows survive native scheduling?

This study compares the fixed physical tapes from the [one-bank terminal ablation](https://github.com/jmalicki/anthropic-perf-eval/pull/861) with native CP-SAT exports of the corresponding packet plans. Both arms use height 10, batch 256, 16 rounds and the graded memory contract. The terminal arm replaces the last-round strided selects of groups 28–31 with the 12-leaf shallow scratch form. See the [one-bank plan](../../studies/stage1-graded-888-plan.json) and [original bank study](../../studies/dedicated-child-bank-888.md).

| Arm | Fixed tape cycles | Exact fixed-tape retiming floor | Native projected floor | Complete native hint |
| --- | ---: | ---: | ---: | ---: |
| One bank | 888 | 888 | 886 | 907, verified in protobuf |
| One bank, four terminal groups | 952 | 952 | 895 | 921, physically lowered and replayed |

The fixed retiming certificates count 2,779 VALU issues forced into ticks 181–643 at 887 cycles (2,778 slots) and 2,821 issues forced into ticks 417–886 at 951 cycles (2,820 slots). These are two-sided proofs using dependencies in the lifted, allocated tape. Removing scratch WAR and WAW ordering alone while retaining the physical encodings and the scratch RAW and memory order removes 77,338 and 62,801 edges, respectively. The same individual issue windows then certify none of the members of either original cohort as compulsory there. Searching for new windows on these relaxed fixed graphs gives floors 886 and 923. The 923 figure still requires the original physical encodings.

Native CP-SAT assigns fresh scratch after scheduling and permits alternative arithmetic encodings. At the same release and finish-lag thresholds used by each fixed certificate, the checked projection from the native source rows finds zero compulsory VALU issues and zero unconditional pooled arithmetic work. This describes what the projected dependency clocks prove at those thresholds. The native model already uses a two-sided pooled row in `makespan_rows.rs` that takes the minimum over legal encodings. It charges 52,991 or 53,547 lanes due between tick 1 and `makespan - 2`, at capacity 60 lanes per tick. This reproduces the native 886 and 895 floors; the resource-only domains start at 884 and 893. Neither export was freely searched in this study.

The reduced check gives one compulsory VALU issue and a second issue that can use either VALU or eight ALU lanes in the same tick. Both issue after tick 0 and leave one tick for the tail. At one VALU per tick, the valid added row is `makespan >= 3 + use_valu`, where `use_valu` is the second issue's VALU presence. At the same 0.25 deterministic time budget, one worker and seed 0, fixed VALU proves 4 cycles, open proves 3, and open with the conditional row also proves 3. This shows why a fixed arm's mandatory window can price an encoding without imposing its fixed-arm floor on the entire model. This study adds no native scheduling rows.

## The 921-cycle native replay

The terminal result comes from the complete native greedy hint. The checker validates this assignment against the original protobuf, including a domain-singleton completion for every omitted variable. The existing compiler replay path checks a byte-identical model and fixes the assignment before solving and lowering. The result uses 1,472 peak live scratch words and a maximum scratch address of 1,515. SSA scratch dataflow and the graded memory contract pass, and the local eight-word header and frozen seven-word header simulators both match the reference values and frame at seeds 123 and 9241. The 921 cycles give an upper bound for this emitted configuration, with no native optimality claim.

| Terminal tape | ALU | VALU | LOAD | STORE | FLOW | ALU + 8 × VALU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fixed physical 952 | 9,371 | 5,523 | 1,640 | 1,279 | 880 | 53,555 |
| Native hint lowered to 921 | 9,635 | 5,490 | 1,640 | 1,279 | 880 | 53,555 |

The native replay encodes 99 more XORs using eight ALU issues each, while 40 ANDs, 24 right shifts and 2 subtracts move the other way. The net 33 scalarized operations account for the extra 231 total issues. The change in encoding and fresh scratch allocation both distinguish this replay from retiming the 952-cycle tape.

[Follow-up on the 887-cycle boundary](granularity.md) checks which modes saturation forces off and shows that independent engine interval matching still permits 887.

## Reproduce

The [receipt](receipt.json) pins both native protobufs, both fixed tapes and the lowered terminal tape. The compiler was built from `1db82057a536e74584c40e87c2f48a0612342207` on macOS arm64 with native OR-Tools Homebrew formula `9.15_18`. The Python checks used Python 3.11.14 and OR-Tools 9.15.6755. The export uses one worker, seed 0, a 2-unit deterministic parameter, no greedy horizon/ALAP restriction, floor-only makespan rows and expanded precedence. Export-only does no search, and native replay fixes all variables. See [the exporter](export.py) for exact flags.

From a checkout containing this study, regenerate the tapes and models in a separate worktree. Run the step that imports the Python CP-SAT API separately from the processes loading the Rust CP-SAT extension.

```sh
study="$PWD/docs/research/native-two-sided-windows"
run="$(mktemp -d)"
git worktree add --detach "$run/compiler" 1db82057a536e74584c40e87c2f48a0612342207
(
  cd "$run/compiler"
  ./scripts/build_scheduler_rs.sh --release --features cpsat
  for arm in baseline terminal; do
    PYTHONPATH=. uv run --locked python "$study/export.py" "$arm" fixed-tape "$run/$arm-fixed"
    PYTHONPATH=. uv run --locked python "$study/export.py" "$arm" model "$run/$arm"
  done
)
export PYTHONPATH=.:packages/cpsat_lab
uv run --locked python "$study/check.py" fixed \
  --baseline "$run/baseline-fixed/kernel.json" --terminal "$run/terminal-fixed/kernel.json"
uv run --locked python "$study/check.py" native \
  --baseline "$run/baseline/model.pb" --terminal "$run/terminal/model.pb" \
  --terminal-assignment "$run/terminal/solution.json"
(
  cd "$run/compiler"
  PYTHONPATH=. uv run --locked python "$study/export.py" terminal replay "$run/terminal"
)
uv run --locked python "$study/check.py" physical --lowered "$run/terminal"
uv run --locked python "$study/check.py" reduced
```

Fixed-tape and lowered instruction hashes are SHA-256 of compact JSON for the instruction list in emitted engine-key order. The model hashes are over the binary protobufs. The fixed-tape proofs verify against both supported header layouts.
