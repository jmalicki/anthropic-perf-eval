# Measuring CP-SAT formulation strength

For a change to the scheduling model, pick a decision the incumbent leaves open, such as whether the full kernel fits in 882 cycles. Record the input plan, export digests, fixed selections, remaining scheduling choices, and OR-Tools version. Keep the incumbent and the decision horizon distinct. Write down why the two encodings represent the same schedules on the variables being compared. A relaxation or a restriction can be a useful diagnostic if its direction is recorded.

The profiler lives in [CP-SAT Lab](../../packages/cpsat_lab/README.md), an independently installable Python package. The commands below use the repository entry point. The package also accepts live models and includes a service-allocation example with a known missing deduction.

## Compare the compiler stages on the same program

For a program rewrite, start with canonical SSA and record the structural match, its legality conditions, and the observable behavior it preserves. Reschedule the original graph with its instruction choices fixed. Then reschedule the transformed graph under the same target, scratch limits and objective. A third arm that offers the original and transformed implementations to the scheduler measures the benefit of instruction selection. This distinguishes the value of rewriting the program from the value of scheduling an unchanged program better. Record graph size and live ranges alongside the schedules, since removing arithmetic can extend a shared value's lifetime. [Program transformation pipeline](../TRANSFORM_PIPELINE_DESIGN.md) · [Reduced comparison ladder](reduced-ladder.md)

For a scheduling formulation, keep the program and available implementations identical. Record the schedule the optimizer found from the ordinary hint, the lower bound it proved, and the total deterministic effort through every solve in the pipeline. State the graph and free choices covered by each bound. A replayed incumbent can pass between stages when it satisfies the receiving model. A bound can pass when its proof covers every choice in that model. A second program shape tests whether a deduction transfers; a different workload tests whether the compiler mechanism generalizes beyond this benchmark. [Staged optimization experiment](native-proof-strength/staged-compiler-proof.md)

## Measure deductions before search

Export both models as binary `CpModelProto` files. Use common names for variables with the same meaning in both exports. An operation index has this property only if it denotes the same operation in both graphs. Run the steps below with the repository Python and solver slot S. The first invocation measures presolve. The second also loads the model and requests root propagation with one encoding decision fixed. Variable 884 is an example from the native 883 control.

```sh
python -m scripts.build_slot run --slot S --who formulation-profile --minutes 10 \
  --purpose 'Compare presolve deductions at the target horizon' -- \
  python -m scripts.research.propagation_profile baseline.pb candidate.pb \
  --upper makespan=882 --project 'c[0-9]+' --project 'shift_[0-9]+' --project makespan

python -m scripts.build_slot run --slot S --who formulation-probe --minutes 10 \
  --purpose 'Trace a scalar encoding through root propagation' -- \
  python -m scripts.research.propagation_profile baseline.pb candidate.pb --stage root \
  --upper makespan=882 --fix shift_884=1 --project 'alu_c884_[0-7]' --project makespan
```

The tool converts ordinary integer optimization exports into feasibility questions, removes hints, preserves all feasible solutions during presolve, and uses one worker with automatic probing and symmetry detection disabled. It records the parameters, consumed deterministic time, budget and branch count. The default deterministic cap is eight per arm. A run that reaches its cap gives a budget-limited observation. An intentional early stop commonly returns `UNKNOWN`. If a probe proves infeasible, that status is itself a result. [OR-Tools parameter definitions](https://github.com/google/or-tools/blob/stable/ortools/sat/sat_parameters.proto) · [Tightened-domain semantics](https://github.com/google/or-tools/blob/stable/ortools/sat/cp_model.proto)

The JSON gives two comparisons. `within_arm` measures deductions relative to each export. `between_arms` compares surviving domains on the same named variables after both arms run. It counts strictly tighter, strictly wider, mixed, and equal domains, including holes. A variable with surviving ticks {3,4,6} has three values. Summing these marginal counts over operations gives instruction–tick pairs. Correlations between instructions still matter, so those counts cannot be interpreted as numbers of feasible schedules. Use `--details probe.json.gz` with a fresh filename to retain all per-variable intervals and join them to the compiler operation map. For an optional lane clock, fix its activation literal or report the domain as an auxiliary-variable diagnostic.

In a minimization model, the root objective lower bound is a second measure of strength. Obtain it from an optimization run with the objective retained, and record whether the bound came from the compiler, presolve, the LP relaxation, or search when the log establishes the source. The feasibility profile answers a different question about values surviving on named variables at a common horizon. A lower bound supplied by a separate certificate should be credited to that certificate.

## Locate the missing deduction

1. **Follow a decision through the compiler.** For a selected issue engine, inspect the lane clocks, completion, scratch lifetime, dependent instruction, and the two resources involved. Run the same explicit partial assignment in each formulation. Try the opposite choice as well. Track which consumer first fails to acquire an expected bound. A difference on a single probe demonstrates a local difference in filtering. Equal observed domains leave open differences on other probes and in joint reasoning.
2. **Ask for a witness.** When a clock survives both formulations but a resource argument excludes it, compute which operations must fit in the affected ticks and which precedence edges force them there. Record demand, capacity, and the precise scope. Verify the argument independently. Test a redundant constraint that expresses the deduction on the original model. This connects a stalled lower bound to specific instructions and resources.
3. **Check the effect on proof effort.** Run the original one-horizon decision and the strengthened one with the same deterministic budget, seed and worker settings. Capture the bound trajectory, incumbents, branches, conflicts, integer propagations, LP iterations, and which subsolvers actually ran. Compare deterministic effort to a checked schedule or infeasibility proof. If both exhaust their budgets, report both as unresolved. Equal bounds and different row counts alone do not identify a bottleneck.

The profiler works outside the compiler. It consumes exported models, partial assignments and named projections. The compiler supplies semantic identities, operation-to-resource mappings and validity arguments. This division also permits independent experiments with other CP-SAT models. Richer attribution, such as recording which individual propagator justified every deletion, would need further instrumentation. Public response counters are aggregate. [OR-Tools response schema](https://github.com/google/or-tools/blob/stable/ortools/sat/cp_model.proto)

For a declared fixed-arm scheduling DAG, run the endpoint-window diagnostic
at the target horizon. Its proof reports a concrete resource interval and the
jobs that exhaust it, and the independent replay checks the same declaration.
Use the ordinary paired probe to measure whether the solver already makes the
deduction. [Endpoint diagnostic](../../packages/cpsat_lab/docs/endpoint-windows.md)

## A full-size control

On the fixed 883 native emission at horizon 882 we compared the original decision model with a second model that explicitly fills each issue engine after the horizon. The reservation expresses capacity that is already unavailable. The scratch constraint and the scheduling choices are identical. OR-Tools 9.15.6755 presolve, with zero branches, returned exactly the same domains for all 12,027 issue clocks, 3,816 shift choices, and makespan. Each arm retained 8,298,028 instruction–tick pairs. Presolve consumed 0.174893 and 0.175626 deterministic units respectively. In matched full searches, each arm used approximately 16 deterministic units, retained the 880 lower bound, and returned `UNKNOWN`. This particular encoding of the empty tail supplies no additional measured filtering on these projections. The result leaves other ways of reasoning about the tail open. [Full control export settings and digest](https://github.com/jmalicki/anthropic-perf-eval/pull/520)

A second presolve probe fixed `shift_884=1` to activate eight scalar clocks. One export was pre-tightened using unconditional precedence, and the other also combined precedences across complementary encoding choices. Both returned the same domains for all 12,027 issue clocks and the eight active lane clocks, totaling 5,504 lane–tick pairs for that instruction. Each used 0.174816 deterministic units with zero branches. This distinguishes narrowing the exported model from teaching the solver a deduction it would otherwise miss.

## A deduction the native model missed

For the same source, a verified necessary relaxation bounds the first three ticks at 84 pooled arithmetic lanes. Precedence into the final mandatory stores bounds the last three ticks at 64. At horizon 881 the middle 875 ticks admit at most 52,500 lanes. The combined capacity of 52,648 falls seven short of the 52,655 required. The independently checked prefix and suffix therefore exclude 881 and all shorter schedules on this native model. A feasible 883 schedule was already known.

As a positive control for the profiler, we supplied that certified lower bound to the H882 export. Both arms used fewer than 0.175 deterministic units of presolve and zero branches. The candidate removed precisely the makespan values 880 and 881. All 12,027 issue clocks and 3,816 shift choices had identical reported domains. A full search with the certified bound still returned `UNKNOWN` at 16.002211 deterministic units. The proof improved the native lower bound. The existence of an 882-cycle schedule remains open. [Exact export, certificate checker and deterministic replays](https://github.com/jmalicki/anthropic-perf-eval/pull/522)

## What the compiler learned from paired probes

| Compiler decision | Reported domains | Matched proof outcome |
| --- | --- | --- |
| Two native stores at the 882-cycle cutoff under restricted store placement | A certified drain-capacity inequality fixed both eligible clocks to tick 880 and removed 1,357 clock values. Four separate broadcast deadline rows left every measured domain unchanged. | Forcing one eligible store to tick 879 gave the candidate an infeasibility proof in 0.00000013 deterministic units. The baseline returned `UNKNOWN` under the same one-unit budget. The unrestricted 882-cycle decision remains open. [Native store study and model-bound certificate](cpsat-lab-native-boundary/README.md) |
| Four scalarization choices on a 53-cycle compiler fixture | With two selectors fixed, explicitly counting ALU capacity in a two-tick window tightened the reported number selected from [2, 4] to [2, 3]. | Both arms already rejected four selections in presolve. Both proved the 53-cycle optimum in 2,413 branches with six conflicts. The comparison gives no reason to make this row a compiler default on proof-effort grounds. [Lane-selection study and native export](cpsat-lab-lane-channel/README.md) |
| Issue clocks on a reduced five-round, batch-32 kernel | Adding 756 implied two-step dependencies left all 478 issue-clock domains and makespan identical in the root query. | With one seed and four deterministic units, the original found makespan 110 and the candidate found 97. Both reported bound 79. The 97-cycle tape passed native lowering, dataflow replay and reference checks. [Reduced model, assignment and replay](cpsat-lab-reduced/README.md) |
| Three-round FLOW demand and select latency | Five source-proved inequalities leave makespan 52 in the root domain. Their sum removes both 52 and 53, giving the proved optimum of 54 at the root. | In four matched seeds the summed form proved 54 each time. The original also did so and consumed less deterministic work in three seeds. [Source proof and search results](cpsat-lab-three-round-core/README.md) |
| Startup issue mix in the full 882 decision | A weighted service row raises required startup work from 0 to 691 without changing any of 42,555 reported issue/lane clock domains. Splitting out vector demand under a 72-vector startup limit raises the minimum shift count from 885 to 907. | The single-worker unrestricted weighted model still had incumbent 883 and bound 882 after 64.000861 deterministic units. The vector result measures propagation on a partially specified startup. [Native study](native-proof-strength/vector-service.md) |

The native example identifies a specific inference that can stall a proof. The resource certificate couples work in the last three ticks to how late individual stores issue. Making that relation explicit lets CP-SAT reject a particular partial assignment at presolve cost. The lane example illustrates the complementary case where improving the reported domain of an aggregate changes little about search. Record both measurements before adopting a compiler formulation.

## Research background

Schulte and Stuckey study when different propagators yield equivalent search spaces and how that depends on the constraints they interact with. Bessiere and colleagues show formal limits on when a decomposition can preserve the strength of a global constraint under unit propagation. These are reasons to compare deductions on shared variables and partial assignments. Shishmarev and colleagues describe a complementary search-tree profiler for comparing where different models spend search effort. [Schulte and Stuckey](https://chschulte.github.io/papers/schultestuckey-toplas-2005.pdf) · [Bessiere et al.](https://ijcai.org/proceedings/2009/76) · [Shishmarev et al.](https://research.monash.edu/en/publications/visual-search-tree-profiling/)
