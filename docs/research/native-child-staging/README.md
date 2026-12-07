# Native child-only record staging

The opt-in `compact-child-staging` transform compacts a straight-line
three-field spill whose root already feeds a live XOR. The original compiler
path remains the default. With `--cpsat-compact-child-staging`, a whole-kernel
solve with no shared subtraction groups can choose the original or compact
implementation. The two arms share the root mixes and combine at the scalar
child selection outputs. Both alternatives are scheduled with real address
producers, full-width VSTORE effects, lane lifetimes and scratch allocation.
[Native matcher and tests](../../../scheduler_rs/src/kernel_builder/transform/child_staging.rs)

## Admission

The matcher follows an ordered cohort of eight full-width VSTOREs with
stride three, then three contiguous VLOADs within the same Indices range.
It checks the exact load-lane aliases. Each payload places left and right
children before the root, and a live scalar XOR already reads the same root.
The only readers of the reloaded fields must be scalar selects of the
adjacent child pair. The predicate stays unchanged.

The compact arm retains each full scratch payload and readdresses the
VSTOREs to stride two. The existing root word and trailing lanes become
padding, overwritten by later rows before observation. Two reloaded vectors
supply all sixteen child words. The last physical store leaves six
additional words inside the original 29-word lease. The proof derives each
original memory footprint under both ABI layouts, checks that other memory
operations are disjoint, and requires the contract to allow changes within
Indices. Header and Tree writes stay outside this transform. Leasing Values
for other compiler passes can coexist when disjointness holds. The scheduler
retains strict RAW and WAW dependencies on the alternate footprint. An
unknown alias, additional reader, observable root, or binding to an
effectful arm-only producer makes the transform refuse the site.

## Native matched control

All three arms use the normal native scheduling and allocation pipeline with
the same deterministic budget of 1.0 per arm. The fixture provides the
original root mixes, triplet stores, reloads, and an actual late predicate.
The extended compiler offers two optional layouts in one model.

| Address uses | Arm | Status | Cycles / bound | ALU | VALU | LOAD | STORE | FLOW | Consumed deterministic units |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Private | Original | OPTIMAL | 38 / 38 | 24 | 0 | 24 | 16 | 36 | 0.312646 |
| Private | Forced compact | OPTIMAL | 36 / 36 | 24 | 0 | 23 | 16 | 34 | 0.327335 |
| Private | Joint | FEASIBLE | 36 / 34 | 24 | 0 | 24 | 16 | 33 | 1.000047 |
| Retained | Original | OPTIMAL | 45 / 45 | 24 | 0 | 24 | 24 | 44 | 0.000581 |
| Retained | Forced compact | OPTIMAL | 50 / 50 | 24 | 0 | 23 | 24 | 49 | 0.000572 |
| Retained | Joint | FEASIBLE | 45 / 44 | 24 | 0 | 24 | 24 | 44 | 1.004453 |

The private joint incumbent selects the compact layout and encodes one
additional constant as a LOAD. In the retained-address case, eight separate
observable output stores also consume the original address values. The
compact arm still saves a LOAD but must materialize its rebased addresses
alongside the original ones, so the joint solver retains the original arm.
Both controls use unmodified machine capacities. All six physical tapes
agree with the specification and preserve memory outside the declared lease
and final Values sinks across two seeds and both ABIs. The joint runs retain
two-cycle and one-cycle gaps respectively. [Native receipt](reduced.json)

## Full reserve input

The pinned 883 source has 32 R14 cohorts with eight direct gather VLOADs
each. The selected root lane goes to its prehash XOR, and the two children
go straight to the R15 demanded packet selector. The 95 full-vector stores
are table setup and final output. There is no intervening stride-three
child spill to compact. Native admission therefore leaves the production
tape unchanged. The same graph shape occurs with address CSE enabled. The two full plans
each replay at 883 cycles before and after the opt-in, with matching
physical instruction digests within each plan. [Full compiler receipt](full.json)
[Canonical field proof](../ssa-gather-fields/packed-lookup.md) ·
[Exact reserve plan](../../studies/stage1-graded-883-plan.json)

An upstream finite-lookup producer would need to provide the three Boolean
key lanes, their verified key-to-row order, and eight resident complete row
views whose left/right/root origins match the original gathered fields.
Each selected row supplies its root to the existing mixed hash state and
both child words to the continuation, which still consumes the actual
post-hash predicate. A checked continuation lease covers the complete
physical writes and bounds every consumer's selection. With these
interfaces, a producer can replace per-item gathers rather than spill their
results. The ordinary gather already exposes all three fields in scratch.
Adding a child-only spill to those unchanged loads would add eight VSTOREs,
two VLOADs and the staging address producers per cohort. The measurements
below cover compaction of an existing spill.

For comparison, the public finite-dispatch path gets its last 32 roots from
one early Tree VLOAD and eight scalar encodings. Its child words have
separate setup and a late reload cost. A finite-choice lowering would need
to account for those suppliers and target generation before claiming any
reduction on the ordinary full plan. The native pass here is a reusable
straight-line consumer of a proved spill. [Public root and paired-case study](https://github.com/jmalicki/anthropic-perf-eval/pull/863)

## Reproduce

Use the project Python environment with this revision's native extension on
the import path. Supply the pinned ordinary SSA from the canonical field
proof. Each full run checks lowered dataflow, values and protected memory
on both ABI images, and requires the original and enabled physical tapes
to match.

```sh
PYTHONPATH=. python docs/research/native-child-staging/full.py "$SSA" "$OUT/ordinary"
PYTHONPATH=. python docs/research/native-child-staging/full.py "$SSA" "$OUT/address-cse" --address-cse
./scripts/test.sh rust-shallow child_staging -- --nocapture
```
