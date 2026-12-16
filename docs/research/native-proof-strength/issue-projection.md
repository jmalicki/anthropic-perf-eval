# Proving the reduced affine-select optimum with a projected issue schedule

The five-round, batch-32 compiler program with four affine-select offers has optimum **77 executed cycles**, both with its original instructions fixed and with all four equivalent FMA implementations available. The compiler generated both source models from the same address layout and 110-tick makespan hint. The fixed arm kept the original instruction selections and retained the freedom to reschedule them. The open arm also allowed CP-SAT to choose an implementation at each matching select. All stages start from those ordinary compiler inputs. [Compiler options and source digests](issue-projection-input.json) · [Independent affine program, 15 versus 9 cycles](../native-boolean-select-fma.md)

| Search stage | Fixed instructions, incumbent / bound | Open selection, incumbent / bound |
| --- | --- | --- |
| Direct makespan optimization | 78 / 65 in 8.063369 deterministic units | 77 / 67 in 8.000070 |
| Direct optimization with the certified 77 floor | 77 / 77 in 2.086372 | 79 / 77 in 8.000094 |
| Projected issue schedule, original-model completion and final optimization | **77 / 77 in 0.336039** | **77 / 77 in 0.337104** |

The current compiler emits the 77-cycle floor in both programs. The staged runs use these exports directly. To reproduce the original direct comparison, the controls remove that row before testing with and without the independent certificate.

Each arm had an eight-unit deterministic budget, one worker and seed zero. CP-SAT can slightly overrun its configured stopping limit. The table reports the bounds the final solver returned in each run. The separate resource proof applies to both original models, so it also proves the direct open arm’s 77-cycle witness optimal. Adding that floor to direct search improved the reported bound but changed the search enough to lose the 77-cycle incumbent in this run. [Complete solver and physical receipts](issue-projection-results.json)

## What transfers between stages

Thirty-two mandatory LOADs must issue from tick 39 through makespan minus 23, inclusive, on two load ports. They need sixteen ticks, which proves makespan ≥ 77 independently in each original program. The first stage uses that horizon to schedule compulsory operations on the original instruction graph. It retains unconditional precedence paths, unit engine intervals and capacities. It tightens the time window on each date using resource demand among its ancestors and successors, then excludes other jobs from windows already filled by a compulsory cohort. The first CP-SAT solve starts without a schedule hint and takes 0.330716 deterministic units. [Projection driver](issue_projection.py)

A feasible calendar on the smaller model can still violate scratch or conditional instruction constraints. Completion temporarily fixes the matching dates in each full model, including both arms’ 535 original issue clocks. A source-row replay checks every coordinate of each completed assignment. The final solve restores unrestricted dates, scratch and instruction choices, supplies the completed assignment as a hint, and adds the independently proved makespan floor. The comparison charges the projection, completion and final solve to each arm. Static analysis and physical replay are outside the solver budget.

Native lowering and allocation produce the same 77-cycle tape in the two primary arms, with no FMA selected and peak live scratch of 325 words. A third query asked whether an implementation using a different hinted arm could attain the same floor, while retaining that calendar. It selected one FMA, completed and proved 77 in 0.336970 deterministic units total, and produced a different 77-cycle tape with the same peak scratch. Thus the FMA preserves an optimal solution on this benchmark. Fixed rescheduling already attains the floor. Each tape passed kernel-to-SSA stored-value verification for the benchmark inputs on both header layouts, and reference and frame checks on two seeds per layout. [Source-indexed assignments](issue-projection-assignments.json.gz)

The result measures this input, these four offers and this seed. Constructing a calendar that fails full-model completion would leave the true optimum open. The current dense ancestor and successor calculations target reduced instances.

## Reproduce

Use the repository’s native CP-SAT extension and Python OR-Tools 9.15.6755. The first command regenerates both source models from compiler inputs and compares them with their expected digests. The second runs the staged proof and the matched controls. The third regenerates the original models and lowers the resulting assignments through the native compiler. Choose fresh output directories.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-proof-strength
python "$study/issue_projection_replay.py" new-inputs --export-only
python -m scripts.build_slot run --slot S --who projected-proof --purpose 'Compare reduced compiler scheduling stages' --minutes 4 -- \
  python "$study/issue_projection.py" new-inputs/fixed.pb new-inputs/open.pb new-search --budget 8 --check-tie --controls
python -m scripts.build_slot run --slot S --who projected-replay --purpose 'Replay optimal schedules' --minutes 2 -- \
  python "$study/issue_projection_replay.py" new-tapes --search-output new-search
```

Omitting `--search-output` from the replay command regenerates and checks the complete published physical receipts directly from the archived assignments.
