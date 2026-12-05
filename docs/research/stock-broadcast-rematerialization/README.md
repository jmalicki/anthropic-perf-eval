# Recomputing one broadcast on a stock kernel

The benchmark compiler generated 212 SSA operations for tree height 4, 31 nodes, batch 16 and three rounds. Its ordinary greedy schedule used 60 ticks and peaked at 242 schedulable scratch words. The broadcast matcher found one proposal at late consumer 168. At the ordinary CP-SAT budget of 1,535 usable words, the production admission check skipped it. The ordinary compiler enables VALU shifting and its greedy schedule fits in scratch. With shifting disabled and 241 usable words, one word below the measured peak, the admission check offered the proposal. [Matcher and admission criteria](../broadcast-rematerialization.md)

For each budget, the fixed arm retimed the original instructions and the open arm also offered sharing or recomputation at that one consumer. Both used the stock greedy encodings for all 18 constants (ten AddImm and eight LOAD), all eight selects (vselect), and zero VALU shifts or eliminated broadcasts. Both started from the same greedy hint and minimized makespan with one worker, seed zero, zero optimality gap and a one-unit deterministic limit. The open arm at ordinary capacity measures the cost and effect of explicitly supplying the proposal. [Native test harness](../../../scheduler_rs/src/kernel_builder/transform/tests_stock_rematerialization.rs)

| Usable scratch | Arm | Selected | Optimum / bound | Physical issues | Allocator peak including zero | Branches | Deterministic units |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1,535 | Fixed | Share | 56 / 56 | 210 | 243 | 215 | 0.032480 |
| 1,535 | Open | Share | 56 / 56 | 210 | 243 | 605 | 0.080961 |
| 241 | Fixed | Share | 56 / 56 | 210 | 236 | 1,556 | 0.326400 |
| 241 | Open | Recompute | 56 / 56 | 211 | 236 | 1,244 | 0.319217 |

Retiming the original program regained enough scratch to reach the same 56-tick optimum at both budgets. At 241 words, recomputation produced an equal-length optimum with one additional physical instruction. Each fixed model had 524 variables and 1,744 constraints. Offering the alternate increased these to 536 and 1,773. These optima apply to the measured instruction choices.

The address allocator checked all four schedules for conflicts. Each lowered tape ran on the physical machine with both supported header layouts in 56 ticks. All 200 memory words matched the original SSA interpreter in each of the eight runs. The updated value array also matched the independent scalar reference. The stock kernel leaves input indices in place. Two SSA barriers constrain scheduling and generate no physical issues. [Captured tapes and solver measurements](evidence.json.gz)

## Reproduce

From the repository root, replay the archived tapes with the project Python environment:

```sh
python docs/research/stock-broadcast-rematerialization/replay.py
```

With the native scheduler toolchain configured, capture the four native solves and replay the resulting tapes:

```sh
transcript=$(mktemp)
BUILD_FROM_PROJECT_ROOT=1 python -m scripts.build_slot run --slot S --who stock-broadcast-study \
  --minutes 2 --purpose 'matched stock retiming' -- \
  cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat --lib \
  stock_broadcast_retiming -- --ignored --nocapture > "$transcript" 2>&1
python docs/research/stock-broadcast-rematerialization/replay.py --native-log "$transcript"
```
