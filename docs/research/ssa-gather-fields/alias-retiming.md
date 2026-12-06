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
[alias|conservative] [BUDGET]` under the shared S solver lease.
`audit_alias_retime.py ARCHIVE REPORT OUT` performs a solver-free exhaustive
cross-check on all three source graphs. Outputs must be new paths.

The original short and long footprint receipts report `memory_pairs: 0` in
the old conservative-WAR counter because that counter was disabled for the
footprint model; it does not mean there were no same-tick memory pairs. The
independent pair audit is the memory check. The current driver records `null`
for that inapplicable counter.
