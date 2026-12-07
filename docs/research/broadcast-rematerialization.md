# Automatic broadcast rematerialization under scratch pressure

The whole-kernel scheduler can keep an early scalar broadcast and recompute it at one later VALU consumer. When the greedy schedule fits the CP-SAT scratch budget and the greedy scheduler reports no budget overrun, the compiler keeps the inline program. When the greedy schedule exceeds either limit and the CP-SAT budget is active, the compiler searches the SSA graph for a candidate. Greedy and CP-SAT can have different budgets. A greedy schedule whose measured peak exceeds the CP-SAT budget cannot supply a feasible upper bound for that solve. [Whole-kernel scheduling pass](../../scheduler_rs/src/kernel_builder/pipeline/passes/cpsat.rs)

## Which graph can match

The matcher looks for a pure broadcast of one defined scalar with two distinct direct readers. The readers must straddle another vector definition in program order. This inexpensive test suggests that splitting the live range could release eight words during other vector work. It imposes no cycle ordering on the resulting schedule. The late reader must be a supported pure VALU instruction with a used result. The alternate arm broadcasts the original scalar and executes a clone of the late reader, substituting the new vector in every matching operand. Both arms define the original consumer result. The original broadcast and early reader stay in place. [Matcher](../../scheduler_rs/src/kernel_builder/transform/rematerialize.rs)

The compiler tries at most one group per solve. It skips cut programs, window probes, existing alternative or shared-subtract groups, enabled VALU shifting, and incompatible makespan formulations. These restrictions keep existing instruction choices available. The source checks reject redefinitions, ambiguous aliases, traces, hidden reads and non-value outgoing order constraints on the replaced reader. The native alternative-group validator checks the proposed group before admission. Candidate construction adds two template operations and two fresh VRegs. The native model accounts for both the shortened vector lifetime and the longer lifetime of the scalar operand.

## Evidence

The fixed-instruction controls retain the original instruction graph. The open arm runs the greedy and whole-kernel CP-SAT passes and discovers the alternative automatically. All three native queries used one worker and a one-unit deterministic budget.

| Whole-SSA query | Scratch available | Result | Deterministic units | Branches |
| --- | ---: | --- | ---: | ---: |
| Fixed sharing | 17 words | OPTIMAL, 8 ticks | 0.0000290133 | 0 |
| Fixed sharing | 10 words | INFEASIBLE | 0.0000252061 | 0 |
| Automatic offer after a 17-word greedy peak | 10 words | OPTIMAL, 8 ticks | 0.0000874569 | 19 |

An eight-operation dependency chain proves the time lower bound. At the middle vector write, the shared program must simultaneously retain two vectors and the pointer. Those 17 words exceed the ten-word budget at every makespan. The open arm selected recomputation, passed conflict-free native address assignment at ten words and lowered to physical instructions. Bundle replay compared all 16 memory words against the expected output for three initial words, including an input with modular overflow. [Regression and independent scratch oracle](../../scheduler_rs/src/cpsat_scheduler/alt_groups.rs)

Two additional controls exercise discovery independently. An SSA graph built through the ordinary emitter with XOR as its late consumer produces one group. Preserving a trace or a separate outgoing order edge, enabling VALU shifting, or removing the pressure condition suppresses the offer in the corresponding control. The stock compiler at height 4, 31 nodes, batch 16 and three rounds emitted 212 SSA operations and yielded one structural proposal. The matched stock experiment subsequently measured scratch, retiming optima and physical outputs at two capacities. [Stock experiment](stock-broadcast-rematerialization/README.md) [Compiler-generated controls](../../scheduler_rs/src/kernel_builder/transform/rematerialize.rs)
