# Choosing whether to keep or recompute a pure SSA value

A whole-program scheduling choice can preserve an early use of a pure expression while allowing a later use to recompute it. The existing Rust alternative-group representation suffices for a single ordinary late consumer. A regression uses the native SSA scheduler, resolves its selected instructions, allocates physical scratch addresses and checks them for conflicts. [Native regression](../../scheduler_rs/src/cpsat_scheduler/alt_groups.rs)

The distinction matters for compiler-generated programs. On batch 32, three rounds, sharing pure expressions changed the optimum of the two allocated, fixed instruction tapes from 67 to 68 ticks. Rescheduling their value graphs and allocating fresh scratch instead produced sampled, replayed tapes at 62 and 61 ticks. These comparisons motivate offering both programs before scheduling and allocation. They leave unconstrained compiler optimality open. [Cross-shape CSE measurements](https://github.com/jmalicki/anthropic-perf-eval/pull/636)

## Stage boundary

After the SSA value-equivalence analysis recognizes a deterministic, side-effect-free operation, retain its first definition and ordinary early readers. For a later ordinary consumer, offer two implementations of **that consumer**. One reads the first definition. The other issues a fresh copy of the pure operation on its original SSA operands and then runs the same consumer. Both implementations define the consumer's original result through the group's output mapping. The native scratch model retains reads of the shared result only in implementations that use it, and extends the operands' lifetimes in the recomputing implementation. [Pure operation eligibility](../../scheduler_rs/src/kernel_builder/transform/pure_cse.rs) · [Alternative-group contract](../../scheduler_rs/src/cpsat_scheduler/alt_groups.rs)

Grouping the consumer gives each arm an actual definer for the group's output. A group consisting solely of a duplicate expression would need to forward an external value in its sharing arm, which fails the current output-definer validation. The tested case has direct SSA operands, a single late consumer, ordinary fixed-width native instructions and no special alias metadata. A producer-only global CSE rewrite would discard one of the alternatives. The whole-kernel scheduling pass already accepts, resolves and passes these groups downstream. The subsequent automatic matcher offers this transformation at one late consumer in a pressured whole program. [Automatic discovery and replay](broadcast-rematerialization.md) [Whole-kernel pipeline](../../scheduler_rs/src/kernel_builder/pipeline/passes/cpsat.rs)

## Independent optimum and scratch oracle

The fixture has an eight-operation dependence chain. It initializes a pointer, loads a scalar, broadcasts it into an eight-word vector, stores that vector, loads and stores a middle vector, adds the broadcast vector to itself and stores the result. The original operation order constraints are kept on both implementations of the late add. Recomputing broadcasts the captured scalar again. The early store writes the original scalar back to the first memory lane. For any input word the last store writes its doubled value to every lane under native word arithmetic.

Every schedule takes at least eight ticks. At eight ticks the chain issues at 0 through 7. Shared values occupy scratch from write through the tick before their final read, allowing read-then-write reuse within a tick. The shared vector, the middle vector and the still-live pointer overlap on the middle load in **every** shared schedule, requiring 17 words regardless of makespan. Recomputing introduces one freely scheduled broadcast. It reads the scalar after tick 1 and supplies the add at tick 6. All four candidate issue ticks fit the available VALU lanes.

| Extra broadcast tick | 2 | 3 | 4 | 5 |
| --- | ---: | ---: | ---: | ---: |
| Peak simultaneously live words | 17 | 17 | 17 | 10 |

At tick 5 the middle vector has its last read, releasing its eight words for the new broadcast. While the middle vector is live the pointer and captured scalar use the other two words. The same ten-word budget also covers the early broadcast. The oracle therefore gives an eight-tick feasible recomputation and excludes sharing at a ten-word budget.

| Whole-SSA query | Status | Makespan | Branches | Deterministic time |
| --- | --- | ---: | ---: | ---: |
| Share, 17 words | OPTIMAL | 8 | 0 | 0.0000290133 |
| Share, 10 words | INFEASIBLE | — | 0 | 0.0000252061 |
| Share or recompute, 10 words | OPTIMAL | 8 | 22 | 0.0000706184 |

The table records the native solver response from the measured run. The scheduling API returns `None` for multiple unsuccessful statuses. Independently of that return value, the regression checks the actual operation dependence chain, intersects prefix definitions with strict suffix reads at the middle vector write, and asserts a 17-word lower bound. Each solve used one worker, a one-unit deterministic budget and zero optimality gap. The last arm selected recomputation; its resolved native operations passed the real scratch allocator at ten usable words, with zero reserved words and no conflicting addresses. The original measurement checked SSA scheduling and allocation. The automatic-discovery follow-up also checks lowered tape execution on three inputs.

Run the focused test from the repository root in the configured Rust and OR-Tools environment.

```sh
BUILD_FROM_PROJECT_ROOT=1 cargo test --manifest-path scheduler_rs/Cargo.toml \
  --features cpsat --lib pure_recomputation_preserves_early_use_and_releases_shared_vector -- --nocapture
```
