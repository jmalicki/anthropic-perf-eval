# Terminal service bound for the 188-choice native scheduler

A capacity certificate raises the lower bound of the full native scheduling model from **880 to 881 cycles**. The verified incumbent remains **883 cycles**. At 12 deterministic units, a common makespan floor and a single implementation-dependent row both report 883/881. The 881- and 882-cycle schedules remain unresolved. The certificate applies to the instruction choices in this model for the graded 16-round, 256-item, height-10 kernel.

| Open native model | Incumbent | Lower bound | Branches | Deterministic time |
| --- | ---: | ---: | ---: | ---: |
| Original export | 883 | 880 | 22,577 | 12.001493 |
| Rounded terminal floor | 883 | 881 | 22,356 | 12.000119 |
| Implementation-dependent terminal row | 883 | 881 | 21,937 | 12.001960 |

All three runs returned `FEASIBLE` at their requested 12-unit budget on native OR-Tools 9.15.9999. They share the original solution hint, one worker, seed zero, interleaved search, linearization level two and probing level two. The floor arm changes the endpoint of the existing bound row. The implementation-dependent arm adds one linear row and keeps the original endpoint. All 188 choices remain open in every arm. The full assignments are byte-identical in canonical JSON. Each satisfies the source constraints, and the corresponding native tape returns the reference values and preserves the protected memory frame on both ABIs at seeds 123 and 9241. [Solver receipts and physical replay](receipt.json)

## Certificate

Read unit arithmetic issues directly from the original ALU and VALU cumulatives. One scalar issue counts as one lane and one vector issue counts as eight. Each tick can supply at most 60 lanes. The checker uses source clock domains, guarded precedence and clock differences projected from bounded linear rows. For each exactly-one implementation pair, a date proved in both arms holds with the pair open. It counts the minimum total charge for each independent shift or implementation choice, then keeps the excess under that implementation's selector. [Weighted issue inventory](../../../scripts/research/choice_window_inventory.py)

The band from tick 1 through `M − 2` must carry 52,629 lanes, where `M` is makespan. Of those, 51,861 are proved to issue by `M − 4`. The remaining 768 come from 32 terminal vector groups and their 64 parent groups. Each group can issue on VALU or as eight ALU lanes. The checker traces each terminal group to a distinct mandatory STORE, verifies the completion edges and checks the parent-to-consumer lane edges under both parent encodings.

- At `M − 2`, two stores at `M − 1` can account for at most 16 lanes.
- At `M − 3`, stores at `M − 2` account for at most 16 terminal lanes. Stores at `M − 1` account for up to 32 more lanes. For each lane, issuing its terminal operation at `M − 3` places both parent issues earlier, so at most two of its terminal and parent issues can use that tick.

The final two ticks in the band therefore supply at most 64 lanes of the counted work. At 880, the whole band can fit at most `60 × (880 − 4) + 64 = 52,624` lanes, five short. [Certificate checker](prove.py)

For each of the 124 FLOW-to-VALU alternate implementations, the VALU issue adds eight lanes and must finish issuing within the core band by `M − 4`. The 64 gather choices have equal lane charges in both implementations. With `k` equal to the number of FLOW-to-VALU alternatives selected, the row is `60M ≥ 52,805 + 8k`. It permits at most six such selections at 881, 14 at 882, and 21 at 883. It establishes a joint restriction on the selectors.

## Reproduction

The source digest is `198d792b2c659cd0c5f8b885ea572676959ee242dbae3b04ddca561e28301161`. Rebuild it in a separate full checkout from the following pinned changes. The origin certificate comes from #756, native gather alternatives and the driver come from #759, and the choice-aware clock projection comes from #758. The merge resolves the one conflicting pipeline hunk in favor of the gather branch's existing offer methods. [Origin certificate](https://github.com/jmalicki/anthropic-perf-eval/pull/756) · [Clock projection](https://github.com/jmalicki/anthropic-perf-eval/pull/758) · [Gather alternatives](https://github.com/jmalicki/anthropic-perf-eval/pull/759)

```sh
study_checkout="$PWD"
run_dir=$(mktemp -d)
git fetch origin refs/pull/756/head refs/pull/758/head refs/pull/759/head
git worktree add --detach "$run_dir/native" ef5d4938
cd "$run_dir/native"
git merge --no-ff --no-edit -X ours 08401f97
git cherry-pick 6f2fc521 bc4373cb 951a13a6 4d3a27d3 9dcc82d0
git show f014c26f:docs/research/native-gather-pack/run.py > "$run_dir/native-gather-run.py"
git show 69c993db:docs/research/native-origin-bridge/certificate.json.gz |
  gzip -dc > "$run_dir/origin-certificate.json"

./scripts/build_scheduler_rs.sh --release --features cpsat
PYTHONPATH=. uv run python -m scripts.build_slot run --slot S \
  --who choice-terminal-native --minutes 5 --purpose 'Regenerate the pinned native model and tape' -- \
  uv run python "$run_dir/native-gather-run.py" native open "$run_dir/source" \
  --certificate "$run_dir/origin-certificate.json"
```

Run the checker and matched comparison from the study checkout. Pass the native `sat_runner` linked against OR-Tools 9.15.9999. The comparison validates the source digest, replays the emitted tape independently and checks each complete solver assignment against its protobuf. The static checker needs only the exported source model.

```sh
cd "$study_checkout"
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/choice-terminal-service
uv run python "$study/prove.py" "$run_dir/source/model.pb"
uv run python -m scripts.build_slot run --slot S \
  --who choice-terminal-matched --minutes 12 --purpose 'Compare three endpoint formulations' -- \
  uv run python "$study/compare.py" "$run_dir/source/model.pb" "$run_dir/matched" \
  --tape "$run_dir/source/tape.json" --sat-runner /path/to/sat_runner
```
