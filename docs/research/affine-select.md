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

The draft includes an emitter-constructed SSA fixture, non-affine and non-Boolean negative
cases, and a full-memory interpreter comparison of both implementations. A
standalone 432-case wrapping-arithmetic identity check passed. Native build,
matched original/forced/open scheduling, and an original-winning independent
case remain to be checked; no performance claim is made.
