# Resource credit across overlapping rewrite families

The graded 895 tape issues 53,270 arithmetic lanes. Its generator and exact
graded digest are recorded in [the address producer study](address_forms_producer.md).
At 860 cycles, the combined 6 vector and 12 scalar arithmetic slots can
supply 51,600 lanes. This is a capacity statement without assumptions about
startup or drain windows.

The typed cover uses a demanded ownership port for each baseline issue
touched by some alternative. A replacement can claim several ports. Keep
providers cover the remaining ports. Alternatives with common owned slots
exclude one another, as do declared incompatible pairs. Setup is charged once
when any selected provider requires it. Each replacement has its own
arithmetic, load, store and flow counts.

## Fixed grammar and 860 deficit

| Family | Ownership in the emitted 895 tape | Optimistic arithmetic credit |
| --- | --- | ---: |
| Child-first | 96 cohorts across rounds 4, 6 and 15. Each owns two 8-lane XOR arms and the output select. | 768. Charge one 8-lane XOR after the child is available, and grant free routing and extraction. |
| Two-bit carry bias | 32 round-5 cohorts. Each owns two FMAs and the high-bit flow select. | 238. Replace each by one FMA and three flow selects. Charge 2 ALU, 2 VALU and 2 LOAD once for the two extra offsets. |
| Constant representation | Two mutually exclusive constructors own the same four original broadcasts and their scalar producers. The two separately removed broadcasts are disjoint. | 34 with the CP-woven constructor and scalar-only consumers. The earlier woven constructor saves 33 arithmetic lanes and a LOAD instead. |

These debits describe the priced grammar. The child row grants more credit than
the measured banked rewrites. Being count-feasible would still leave operand
liveness, dependency, scratch and placement checks. The constant rows describe
different recipes. The arithmetic and LOAD minima may be used separately as an
optimistic relaxation. They cannot be added as a single witness.

The integer certificate grants at most **1,040 arithmetic lanes** across all
compatible choices. Therefore **at least 630 further arithmetic lanes must
disappear** to issue at 860 within this grammar. The typed pooled cover has an
optimistic optimum of 871 cycles. An independent price of one per arithmetic
lane and four per FLOW proves a 428-unit deficit against that weighted supply.
The two inequalities are simultaneous constraints and their deficits count
different units.

The checker assigns nonnegative prices to owned issues and to exclusive pairs.
Each candidate's gross credit must be covered by those prices or by an
allowance against the setup it invokes. Total allowances against one setup
cannot exceed that setup's price. Summing these verified inequalities over
any admitted selection gives the upper credit independently of CP-SAT.
The certificate digest binds the ownership and costs. The study also pins the
physical kernel digest and matches each claimed SSA slot by cycle, engine,
allocated destination and opcode.

## What another family would have to change

If child-first keeps one FLOW selector per cohort, the count model can take all
96 child cohorts and at most seven two-bit bias alternatives at 860. The best
arithmetic point then leaves 830 lanes. A two-half child-first selector pays two
FLOW per cohort. With other FLOW work fixed, its best arithmetic point uses
14 child cohorts and leaves 1,524 lanes. Both estimates grant zero additional
routing LOAD and STORE. For each row the earlier woven constructor trades one
fewer LOAD for one more uncovered arithmetic lane.

Three possible directions require a fresh ownership map and separate proofs.

- A joint layout with unit coefficient can change the address setup and flow
  budget. Removing the entire old bias setup would credit only 18 additional
  arithmetic lanes when it replaces the same round-5 FMA pair. The model has
  already credited removal of one of those FMAs at every site.
- A carried or encoded payload can remove a separate representation conversion
  in a later round. One distinct vector conversion across 32 groups would
  supply at most 256 lanes before setup. The 630-lane gap would still need 374
  lanes from disjoint operations. Hash or child-producer changes touching the
  same XOR require a joint provider with one shared ownership set.
- Hash or index recurrence changes can target whole cohorts outside the
  existing child and bias footprints. Three hypothetical one-vector-op
  removals across disjoint 32-group cohorts would have gross credit 768 before
  preparation. If each instead introduces a new FLOW per group, the full
  optimistic grammar needs 96 extra FLOW but has room for only 46. The needed
  loads, stores, and address or value conversions must be priced in the same
  cover.

These are requirements for a further implementation, not credit for any
unimplemented family. A new grammar may own operations outside this tape or
change setup and boundary capacity. The 630 lanes are conditional on the
registered grammar and do not bound all possible algorithms.

## Reproduction

Use the normal graded reproduction script with a built native extension.
Then run the offline certificate checker, which imports no optimizer.

```sh
uv run python -m scripts.verify_address_execution_contracts --out /tmp/ape-credit-source
uv run python -m scripts.research.composed_895_credit \
  /tmp/ape-credit-source/graded.kernel.json /tmp/ape-credit-source/graded.ssa.json \
  --check docs/studies/stage1-composed-895-credit-860.json
```

Omit `--check` to regenerate the dual prices, solve the typed cover, and print
the joint resource frontier for the child FLOW assumptions.

## Coissued two-layout guard

The checked guarded image replays 895 cycles on both header layouts. Each
executed path issues **53,257 arithmetic lanes, 1,684 LOAD and 1,087 STORE**.
The seven-word path issues **782 FLOW** and the eight-word path issues **783
FLOW**. The fixed arms issue 53,253 arithmetic lanes and 782 FLOW each. The
shared guard adds three predicate/arbitration ALU slots and one address ALU,
replacing one preexisting FLOW address operation with the conditional jump.
Only the eight-word path executes the exit jump. These operations already
issue in occupied bundles. Both paths use the full 860-cycle capacity when
computing the deficit.

The path receipt SHA-checks the portable, two fixed-arm and coissued captures.
It counts the executed opcodes in both simulators and checks final values and
the observable frame on two seeds per layout. Subtracting the fixed-arm count
leaves exactly the shared guard work and the layout-specific jump. The
coissued image alone needs 1,657 more arithmetic lanes removed at 860.

The arithmetical projection with two half-selects per child cohort leaves
**999 further arithmetic lanes** on the seven-word path and **1,007** on the
eight-word path. It assumes the existing hypothetical child and carry
ownership can be realized on the guarded image, and retains their optimistic
costs. The startup savings are disjoint in the pinned captures. Both fixed
arms retain the four woven constant broadcasts (SSA 45, 49, 51 and 53) and
their scalar producers (44, 48, 50 and 52), plus the two scalar-only cache
broadcasts (64 and 72). The fixed-header work removes one gather scalar
subtract, one gather vector subtract and one gather broadcast, while moving
64 XORs into the address step and removing 64 address selectors. This
accounting says how much further work must disappear within the priced
grammar. The measured coissued paths do not contain the projected child
and carry rewrites.

Rebuild the three arm captures and the coissued image from the source
revision in the [coissued diagnostic](https://github.com/jmalicki/anthropic-perf-eval/blob/3d2632090fa04dbd7bc9799b6a3c6ab1b44a29e0/docs/research/dual-header-deep-diagnostic.md).
Then copy the coissued output beside the fixed-arm files under its distinct
name:

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.research.dual_header_deep --out /tmp/guarded-captures
uv run python -m scripts.research.coissue_dual_header /tmp/guarded-captures \
  --out /tmp/guarded-image
cp /tmp/guarded-image/dual.kernel.json /tmp/guarded-captures/dual-coissued.kernel.json
```

Run the resource checker from this checkout:

```sh
uv run python -m scripts.research.coissued_guard_credit /tmp/guarded-captures
uv run python -m scripts.research.composed_895_credit \
  /tmp/guarded-captures/portable.kernel.json /tmp/guarded-captures/portable.ssa.json \
  --check docs/studies/stage1-composed-895-credit-860.json \
  --coissued-captures /tmp/guarded-captures
```
