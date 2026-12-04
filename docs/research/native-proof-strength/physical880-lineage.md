# Transferring verified 880 clocks to the different native proof model

The [880-cycle packed tape](../packed-pooled-880/README.md) and the [883-cycle native proof export](README.md) execute the same benchmark shape. Their issue inventories differ. The original proof model requires at least **52,655 arithmetic lanes**, using eight lanes per VALU issue, one per ALU issue and the smaller demand of each original Boolean mode pair. The entire 880 executable issues **52,622 arithmetic lanes**, 33 fewer. A direct same-resource transplant cannot supply all original arithmetic intervals, even before checking their precedences and dates.

| Source executable | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Byte-verified native 883 | 10,471 | 5,273 | 1,655 | 861 | 95 |
| Verified physical 880 | 10,502 | 5,265 | 1,658 | 859 | 95 |

## Exact roles and native clock coordinates

The source uses the original [factored shallow-address control](https://github.com/jmalicki/anthropic-perf-eval/pull/512). The checker replays all of its hinted values on the archived CP-SAT proto. It verifies the exact source tape and scheduler output digests and uses the native scheduler's physical IDs, SSA order and expanded lane IDs to match all 18,355 source slots to their original, active unit resource intervals. Engine, source-hint date and the physical slot all agree. This setup uses the existing verified source export and scheduler output.

The join symbolically executes both physical tapes with the machine's bundle-snapshot semantics on each of the two supported header layouts. It pairs slots only when the engine and opcode, symbolic operand terms and resulting terms agree on both layouts. STORE keys include the written addresses and values. Scratch addresses and issue dates are independent of the key. The count includes **10,180 exact role matches with multiplicity**, of which **10,179 are unique on both tapes**. The join compares terms under the repository's checked symbolic constructors. It is a sufficient test for these role matches. For example, all 256 final index terms agree, while final value terms have different representations under these constructors. The physical tapes have their separately checked correctness and frame results.

An atomized VALU comparison also identifies six source vector operations whose exact operand and result roles occur in eight distinct donor ALU slots. Five packs issue their eight lanes together, and one splits them across dates. The converse comparison yields zero direct matches. These are candidate encoding relationships. The clock-only trial leaves the original scalarization and all other modes free.

## Cutoff-compatible timing guidance

Of the 10,179 unique matches, only two donor times fall outside original clock domains. `c153` at donor tick 1 has a native lower bound of 2. `c16` at tick 2 has a lower bound of 4. The former also clashes with the proposed `c3` date of 22 under the original unconditional lag of one. The rest jointly pass the signed source clock relaxation with makespan at most 882. This checks unconditional difference paths and source hulls, including original complementary-arm hull bounds. Solver feasibility must additionally satisfy the original selected-mode, resource and scratch constraints.

The [portable sparse hint](physical880-clock-hint.json.gz) records **10,177 original variable indices and dates**, including 9,998 date changes from the native hint. Its entries cover 5,629 ALU, 3,075 VALU, 880 LOAD, 530 FLOW and 63 STORE clocks active in the source reference assignment. Of its dates, 8,522 advance by two to four ticks. It covers 215 dates before tick 14 and none at tick 879 or later. It supplies neither mode selections nor a full incumbent. The [lineage receipt](physical880-lineage.json) records exact inputs, rejected matches, and the hint digest.

The earlier [physical 881 warm transfer](../881-constant-issue/warm-scratch-transfer.md) transported a complete calendar between matching operation placements after scratch relayout. Here the two executables use different placements and instruction inventories. Unique semantic roles provide direct date guidance even across those changes, with unambiguous original-index binding before any solver call.

## Full native decision

Both arms use the byte-verified [two global service rows](global-service.md) and the same `makespan <= 882` restriction. The baseline clears the incumbent hint. The other arm supplies only the 10,177 original issue-clock hints. Both arms leave every date and mode free within the common full model. They use one worker, seed zero, and the same requested deterministic budget.

| Arm | Status | Requested deterministic units | Consumed deterministic units | Branches | Conflicts | LP iterations |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| No hint | UNKNOWN | 16 | 20.012239 | 8,242 | 7 | 1,000 |
| Physical 880 clock hint | UNKNOWN | 16 | 16.002556 | 9,093 | 7 | 38,260 |

Both runs ended on the deterministic limit and reported the same lower bound of 882. The solver overshot the configured limit by different amounts, and the counts describe the observed runs at matched settings. CP-SAT still reported 10,177 hinted values after presolve in the second arm. Neither run produced a schedule. [Matched receipt](physical880-hint-trial.jsonl)

## Reproduce

Use the original factored shallow-address control's tape and scheduler output for `--native-tape` and `--native-schedule`. The expected uncompressed scheduler SHA-256 is `f3853800d6767eaef7c6e4a3681a318f07dd1fa874b0ab4af18b7acf79cbc655`. The lineage step does not invoke CP-SAT. The physical hint archive suffices to run the subsequent matched decision without access to those larger scheduler outputs. The trial pins the checked clock hint and augmented two-row model by digest, and creates a fresh directory before invoking the solver.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=.:packages/cpsat_lab python "$study/physical880_lineage.py" \
  --native-tape "$control/native.kernel.json" --native-schedule "$control/schedule.json" \
  --write-hint /tmp/physical880-clock-hint.json.gz
run=$(mktemp -d)
PYTHONPATH=.:packages/cpsat_lab python -m scripts.build_slot run --slot S \
  --who native-from-physical880-clock-hint --purpose 'Matched full native H882 clock guidance' --minutes 18 -- \
  python "$study/physical880_hint_trial.py" "$study/physical880-clock-hint.json.gz" "$run/trial" --budget 16
```
