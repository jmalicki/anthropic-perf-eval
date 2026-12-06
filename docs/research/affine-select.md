# Common-base affine select trees

The opt-in whole-kernel choice recognizes a VSELECT tree over four vector
`base + constant` arms with two proven Boolean predicates. When the four
offsets satisfy `k11 - k01 == k10 - k00` modulo 2³² and both required vector
weights are already live, pure constant broadcasts, it retains the original
three selects and offers two charged FMAs as an alternative. The original arm
is available to the solver. The predicate and selected `00` arm remain explicit
inputs to the alternate; no memory access or fault may become optional.

This intentionally narrow matcher rejects SelectChoice, conditional effect
ancestry, observable metadata, optional shiftable instructions, control flow,
and other pre-existing alternative groups. It does not turn loaded packet fields
into affine SSA. The full D7 packet relation is a potential client only after a
separate source-backed proof and SSA representation expose those fields as
equivalent affine arms.

Constant choices used to prove predicates or offsets are accepted only when
every encoding is a direct load or an exact add-immediate. ALU-derived choices
are rejected until their potentially conditional supplier chains are proved;
the transform never removes an original encoding to create eligibility.

The draft includes emitter-constructed SSA fixtures, non-affine and
non-Boolean negative cases, and full-memory interpreter comparisons of both
implementations. The fixtures restrict their own constant encodings to direct
loads and add-immediates; production inputs are never changed for eligibility.
A standalone 432-case wrapping-arithmetic identity check passed.

On the first expanded SSA fixture, a matched native CP-SAT run with one worker,
seed zero and a 2d limit proved original 8/8 at .023836d, forced affine 6/6 at
.000014748d, and open 6/6 at .002989d. On an earlier VALU-pressure fixture in
which the affine arm removed three Adds, original was 20/20 at .029433d,
forced 18/18 at .033723d and open 18/18 at .067817d. Both original/affine
program pairs passed full-memory interpreter replay. A revised pressure case
retaining all four original arm computations also favored the alternate:
original 20/20 at .050049d, forced 18/18 at .055022d, and open 18/18 at
.060109d, all optimal. Each schedule passed per-tick engine-capacity checks;
the original reached all six VALU slots and the single FLOW slot.
These are fixed native SSA programs, not compiled full packet kernels.

In a further variant, six mandatory arithmetic streams each depend on the
selected value before a 12-FMA continuation. All four original arms remain
independently observed. With the same settings and 2d configured per arm,
original returned feasible 29/bound 27 at 1.6261d, forced affine 29/bound 27
at 1.7541d, and open 29/bound 26 at 1.8401d. The first two report a wall-clock
backstop and the third reports early stop; all three are incomplete. Every
returned schedule passed the per-tick issue-capacity check, and full-memory
replay passed both implementations. This does not establish a winner.

[First hosted log](https://github.com/jmalicki/anthropic-perf-eval/actions/runs/47581578746/job/145867072503),
[all-arms-live log](https://github.com/jmalicki/anthropic-perf-eval/actions/runs/47582985976/job/145871564674),
[gated-stream log](https://github.com/jmalicki/anthropic-perf-eval/actions/runs/47584222160/job/145875459613).

An isolated dependency-path argument cannot make the original win when all
four arms and both predicates become ready together and the engines are idle:
the original tree issues two inner selects and then the root on the one FLOW
slot, while the alternate issues two dependent FMAs on VALU. If the root
predicate arrives later and the two inner selects and first FMA have already
completed, each arm needs one final issue after that predicate. A strict
original win therefore needs resource contention or differing readiness, not
the bare tree's instruction latency. The matcher also requires both inner
selects to be private; shared inner results are outside this comparison.

## A strict original-winning callable block

The separately scoped [`affine_select_block.py`](affine_select_block.py)
constructs a fixed-scratch vector block that performs six four-step Horner
evaluations and an independent two-predicate affine lookup. Its explicit ABI
provides 16 nonoverlapping vector live-ins, including the four offsets
`[0, 4, 8, 12]` and weights `[4, 8]`; it returns six Horner vectors and one
lookup vector. No memory operation occurs inside the block. Inputs and setup
outside the block are not charged, and no whole-kernel result follows.

The original block has 30 compulsory VALU instructions: four arm Adds, two
predicate ANDs, and 24 Horner FMAs. The six-wide VALU engine therefore needs
at least five ticks. A verified original calendar fills all six VALU slots in
each of those five ticks; the three selects use FLOW in parallel. The fixed
affine replacement retains all 30 original VALU instructions because the four
arms feed the Horner streams, and adds two FMAs. Its 32 VALU issues require at
least six ticks. These are physical-block bounds for the stated live-in/out
contract, with no boundary loads or stores inside the measured region, not
global bounds for an unrestricted compiler.

On one worker, seed zero and 2d per arm, the independently built fixed-block
CP-SAT model proved original 5/5 at .000013982d, forced affine 6/6 at
.000048659d, and open 5/5 at .000024340d, choosing the original. Each
reconstructed tape passed 16 machine replays, covering all four predicate
combinations per vector, all seven live-outs, and preservation of all live-ins.
Both implementations write the lookup result to the same scratch range
`[392, 400)`; their other scratch definitions are disjoint.
The exact source digest, issue counts, deterministic times and tape hashes are
in [`affine-select-block.json`](affine-select-block.json). Run the script under
the shared S solver lease with `--out` set to a fresh path.

This is an instruction-level callable-block control, not an exported native
compiler model: the ABI states that its constant vectors are live in, while
the current native matcher requires SSA constant producers and does not infer
their values from this ABI. The earlier native SSA results remain the separate
integration evidence for the matcher.
