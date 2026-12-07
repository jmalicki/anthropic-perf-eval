# Two-ABI memory footprints for fixed-tape retiming

The ordered-commit control in #664 holds every load between adjacent store
groups and holds each originally coissued store group together. That is safe
but unnecessarily orders disjoint locations. The banked fused tape uses 333
store groups, making that restriction especially consequential.

`alias_retime.py` interprets the actual source tape with `frame_provenance`
under both supported fixed headers, initially zero indices, and arbitrary tree
and Values words. Every load and store must have a proved finite set of
addresses; an unproved address aborts the analysis. This is a proof for that
input contract, not arbitrary initial indices, headers, or other layouts.
Scratch RAW/WAR/WAW constraints and the original physical instruction choices
remain fixed. For every pair that may touch the same memory word in either ABI,
the model preserves the source order: writes precede later reads and writes
by one tick; reads precede later writes by zero ticks, allowing old-value
same-tick reads. Potentially overlapping originally coissued stores stay
coissued in original slot order. All other memory pairs may move independently.
The pairwise construction and the independently quadratic `audit_graph`
cover both ABI footprints. The exhaustive small test checks arbitrary schedules
and possible addresses including simultaneous reads/writes.

The source bank lease independently proves the two tree windows are safe on
the original schedule; the pairwise graph is what maintains the required
ordering under retiming. Four replay cases check the entire final memory of
each retimed tape against its own source, and its Values, tree, and tail
against the native tape. The banked and direct tapes intentionally differ in
253 index words from native.

In the one-worker, seed-zero 4 deterministic-unit comparison, source original
was 883/883 (optimal) under both models, direct fused was 927/bound 902 under
both, and corrected banked was 1082/bound 962 with ordered commits versus
931/bound 897 with two-ABI footprints. The shorter banked incumbent is a
verified fixed-physical tape, not a free instruction-selection optimum. The
lower bound is weaker because the footprint graph admits more schedules; this
is not a claim that it strengthens propagation. Both floors, 962 and 897,
were obtained before search by the capacity-window bound. Recorded consumed
deterministic time overshoots the configured limit; see receipts.

The quadratic audit found, per ABI, 25,950 potentially conflicting pairs on
the original, 28,267 on direct, and 40,487 on banked, including five
same-tick pairs in each fused tape. Every required edge was present. The
configured 16-unit banked reruns had unchanged endpoints: 1082/962 with
ordered commits and 931/897 with footprints, at 21.552 and 20.891 consumed
deterministic units respectively. Both solvers reported the same branch counts
as their short arms (17,367 and 17,539); these endpoint receipts do not expose
an intermediate bound trajectory.

The comparison driver depends on #664's `retiming_control.py` and the fused
builder in the parent branch. Before those branches are merged, put their
research directories and the source worktree on `PYTHONPATH`, and set
`RETIMING_RESEARCH_PATH` to #664's `scripts/research` directory when the
`scripts.research` package otherwise resolves to the fused worktree. Invoke
`compare_alias_retime.py ARCHIVE REPORT OUT [all|original|direct|banked]
[alias|conservative|alias-stable-stores|alias-store-frontier] [BUDGET]` under the shared S solver lease.
`audit_alias_retime.py ARCHIVE REPORT OUT` performs a solver-free exhaustive
cross-check on all three source graphs. Outputs must be new paths.

The original short and long footprint receipts report `memory_pairs: 0` in
the old conservative-WAR counter because that counter was disabled for the
footprint model; it does not mean there were no same-tick memory pairs. The
independent pair audit is the memory check. The current driver records `null`
for that inapplicable counter.

## Ordered stores and a compact equivalent memory graph

The local and frozen machines execute all STORE slots in listed order and commit
the resulting memory writes after all reads. The retimer emits STORE slots in
original instruction order even when the solver coissues stores from different
source bundles. `alias-stable-stores` uses this contract to allow such stores to
share a tick. It also allows two originally simultaneous stores to issue in
successive ticks in the same order. A later observer still waits at least one
tick after any earlier potentially overlapping store. An earlier read may
share the following store's tick. Scratch dependences keep their original delays.

`alias-store-frontier` expresses the same scheduling constraints using fewer
direct edges. For each possibly accessed word, scan the source events, placing
all reads before the stores of the same bundle. A read depends strictly on the
last store in this scan. The next store follows the preceding store and every
intervening read with zero minimum delay. Build this graph separately for each
ABI and take the union. A possible write is sufficient to impose the ordering
in the dense alias model even when that write is conditional on the input.

The checker proves that every compact edge is a dense edge with the same
delay. It then computes reachability in the compact graph, separately tracking
paths that contain a strict delay. For every individual dense edge it verifies
a path with at least its required delay. It also checks the compact edges
against the constraints passed to the solver. This proves the two models have
the same feasible issue dates for the supplied footprints. The preceding
change to ordered store ties genuinely enlarges that set.

On the 1,846-cycle input the strict model's critical path was 920 ticks.
Source-ordered ties reduced it to 886. The 1,000-cycle lower bound survived
because 1,568 stores still had to fit into 1,566 slots at a makespan of 999.
The retimed full tape improved from 1,295 to 1,291 ticks. These are bounds for
the fixed instruction, engine and scratch assignments of that program.

The compact model reduced 343,812 memory edges to 47,634, including all 13
originally simultaneous conflict pairs per ABI in the audit. After scratch
constraints the model contained 178,406 distinct precedence edges, down from
474,186. The full native control and the scatter model used OR-Tools 9.15.6755,
one worker, seed zero and a requested budget of four deterministic units per
run. The dense and compact ordered versions received identical physical input
hints. Both simulators checked full final memory at seeds 123 and 9241.

Use either mode in the memory-mode argument of the comparison driver above.
For the full two-sided window experiments, use the tape retrieval and
reproduction commands in [the fixed scatter controls](https://github.com/jmalicki/anthropic-perf-eval/pull/680)
with this checkout supplying the alias helper.

The [six solve receipts](store-slot-order-results.json.gz) retain the input,
hint and result digests, capacity-window certificates and verified machine
replays. For the 1,846-cycle source, the following values compare the two
equivalent ordered models. The first incumbent in both is the supplied
1,291-cycle hint.

| Model | CP-SAT constraints | First incumbent, deterministic units | Final incumbent / bound | Deterministic units consumed |
| --- | ---: | ---: | ---: | ---: |
| Dense ordered pairs | 494,315 | 0.212801 | 1,291 / 1,000 | 4.001050 |
| Compact ordered frontier | 198,535 | 0.028891 | 1,291 / 1,000 | 6.328863 |

The solver processed the same feasible hint in about one seventh of the
deterministic work. Both runs stopped at a deterministic limit. The compact
run overshot its configured budget by 2.33 units, so these endpoints do not
establish a bound improvement at equal consumed work. The original tape took
0.047772 deterministic units to prove 883 in either ordered model.

In the full control driver at revision `96662302`, set `ALIAS_673` to this
checkout and append `--stable-store-slots` for the dense ordered model or
`--compact-store-frontier` for the compact equivalent. Omitting both requests
the strict control.
