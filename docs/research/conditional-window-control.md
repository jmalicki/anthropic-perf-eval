# Conditional load window: fixed-arm native SSA control

The native SSA fixture in `tests_conditional_window.rs` compares an address
select followed by `VLOAD(H - 4b)` and use of lanes 5–7 against `VLOAD(H)`
followed by three scalar selects of lanes `(1,5)`, `(2,6)` and `(3,7)`.
For Boolean `b`, each selected word has the same address. Both full
8-word loads are in bounds: `H = 16` in a 64-word image. The only stores are
to words 49–51 after the read, so both loads see the same memory version.
The predicate is computed from an input word and remains live in both arms;
the two programs differ in the charged address selection, load dependency,
and three scalar value selections. One case has an immediate predicate; the
other adds a 12-operation predicate chain and a 12-operation downstream scalar
recurrence on the first loaded value. Both models use the ordinary native CP-SAT scheduler with
fixed instruction choices, a two-unit deterministic limit, one worker, and
seed zero. The test prints objective, bound, and solve statistics for each arm
and requires optimality. A separate interpreter test compares the complete
memory image for both predicate values, additional non-Boolean inputs masked
to a bit, and three wrapping data patterns.

The hosted native Rust test at source `437d3b65` proved these optima:

| Predicate and consumer | Original | Early load |
| --- | ---: | ---: |
| Immediate predicate | 6 cycles, 0.000117958d | 7 cycles, 0.002131304d |
| Delayed predicate and recurrence | 29 cycles, 0.000468889d | 28 cycles, 0.001037678d |

Each bound equals its objective. [Hosted job log](https://github.com/jmalicki/anthropic-perf-eval/actions/runs/47593737175/job/145905893890).
The same run passed the full-memory interpreter checks.

This is a controlled typed-SSA fixture, not the full D7 source or a physical
kernel benchmark. It has no later consumer of the old address. Consequently it
does not price retaining that address for the full R9 continuation. It does
not add an open choice: the current alternative machinery does not provide a
proof that optional loads keep complete-footprint bounds and memory-version
ordering. A production matcher must prove those conditions, the actual lane
uses and all other consumers before offering this rewrite.
