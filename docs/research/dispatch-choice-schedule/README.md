# Choosing how a lookup delivers its values to the next hash

A packed record contains a node and two possible children. The program must
produce `h = myhash(v ^ node)` and deliver `h ^ child[h & 1]` at a common
scratch port for every lane. Earlier work measured the cost of producing
children in different locations. Carrying the computation through the consumer
charges the work that those locations impose on the next stage.
[Prior ladder and record interface](../dispatch-rungs.md)

## Measured optima and bounds

Each cell is the executed cycle count for a CP-SAT schedule of the same
input/output problem. There is one worker, seed 0, and a budget of 2 deterministic
units per arm. All returned incumbents in this table were proved correct on
every path, then replayed under both Machines at two seeds for each memory ABI.
The two ABIs yielded the same cycle counts. The open column is what the open
solve itself returned.

| Setup charged | Lanes and competing issues | Gather | Dispatch through memory | Dispatch with promoted words | Open |
|---|---|---:|---:|---:|---:|
| Yes | 8, quiet | 23 | 24 | 22 | 22 |
| Yes | 8, 20 FLOW | 24 | 35 | 26 | 24 |
| Yes | 32, 80 LOAD | 64 | 68 (bound 65) | 58 | 65 (bound 58) |
| Resident | 8, quiet | 22 | 20 | 20 | 20 |
| Resident | 8, 20 FLOW | 24 | 27 | 26 | 24 |
| Resident | 32, 80 LOAD | 62 | 54 | 48 | 48 |

The 32-lane paid LOAD case has a certified union optimum of 58. Its fixed
promoted schedule attains the lower bound of the open solve. The formulation experiment below
shows how the open solve can also find that witness itself. A resident-setup
result assumes all arm-specific constants are already present. Paid runs
start with the same input pointer, values, key bits, zero, scalar one and
vector ones. They issue loads and broadcasts for used literals and case
addresses, and derive spill addresses from the input pointer. Promotion
eliminates the need to materialize those spill addresses. Both entry
conditions charge the table reads, hash literals, all hash arithmetic,
and delivering the selected child. [Checked measurements](comparison.json)

## What changed in the program and schedule

`promote_private_words` is a backwards liveness pass across a finite sequence
of case joins. It identifies the last writer of each observed private word
within a bundle, keeps an earlier definition if any successor needs it,
and sends its value to fresh scratch on the producing path. A later read
that could alias a removed store prevents the rewrite. The issuing bundle
reads the old scratch value even if some other slot writes the same register.
The pass requires the caller to prove the private footprint and to supply
exhaustive stages. Named outputs and external memory are checked on the
resulting paths. In this fixture, dense child planes make one vector select
and one vector XOR sufficient for the final mix. The memory-backed arm
reloads the record data; the gather arm assembles the two strided choices.

The scheduler extracts read-after-write, write-after-read and write-after-write
constraints from the same original physical instruction streams. An open model
chooses exactly one graph. All independent background instructions are present
once. The prefix, the consumer, and background instructions can issue in any
eligible bundle, including inside every case of a family. Each case body
remains one physical bundle; the computed jumps require consecutive family
ticks. Register assignments, the finite case layout and the instructions of
each fixed implementation are part of this comparison. The dependence
analysis uses one conservative alias class for memory. It can order a
reload after stores to disjoint addresses. Setup is proved separately for
each ABI with its concrete pointer value.

## Why CP-SAT left a gap

Each implementation has a provable resource floor. If a cohort of instructions
cannot start before tick R, needs at least T ticks from issue to finish, and
demands D units of a resource with capacity C, its exclusive finish is at least
`R + T - 1 + ceil(D / C)`. Exposing the floor of the selected arm is valid
for every schedule. The hint sets only the implementation selectors to favor
the smallest floor. CP-SAT remains free to choose another implementation and
assigns every issue clock itself. A second formulation gives each alternative
a separate capacity constraint per engine, including the common jobs in each.
Exactly one alternative is active, so the rows describe the same calendars.

| 32 lanes, fully paid, 2 deterministic units per solve | Ordinary cumulative, incumbent / bound | With arm floors | Floor and selector hint | Floor, hint and separate capacity rows |
|---|---:|---:|---:|---:|
| 192 ALU, 96 VALU, 32 LOAD, 16 FLOW | 52 / 16 | 46 / 37 | 37 / 37 | 37 / 37 |
| 80 LOAD | 65 / 40 | 65 / 58 | 58 / 58 | 58 / 58 |
| 40 FLOW | 56 / 56 | 56 / 56 | 56 / 56 | 56 / 56 |

In the mixed case, exposing the floors raised the bound from 16 to 37
and improved the incumbent from 52 to 46. The selector hint let the open
solver find and prove 37 in about 0.00255 deterministic units. In the LOAD
case, splitting the capacity rows with the same hint reduced the work to
prove 58 from 0.0217 to 0.0196 deterministic units. In the FLOW case the same
hint selected gathers and proved 56. Each ablation incumbent was physically replayed on both Machines at two seeds
under the frozen7 layout. The 48 schedules in the main comparison above also
have all-path symbolic checks. [Open formulation ablation and replay receipts](formulation.json)

The extracted precedence rows are sorted by their endpoints before model
construction. Row order affected search trajectories in an earlier run.
The minimum of the three static floors is already 37, 58 and 56 respectively.
Those bounds are available before spending any solver deterministic time.
The deterministically budgeted runs may stop just after the requested limit
when CP-SAT finishes an internal work batch.
The receipt includes incumbent events and the final solver work to close
each gap. The event list records branches because the installed solver
reports the same deterministic clock for multiple distinct callbacks.

## An independent private-spill transformation

A 64-case coefficient classifier selects two words for a multiply/add
consumer. Its memory-backed original and scratch-promoted variant use the
same promotion pass as the lookup. With no background work the optima are
5 and 4 cycles respectively, and the open model selects promotion. With
58 additional ALU instructions they are 5 and 6, and the open model keeps
the original. Each optimum was proved under a 1 deterministic-unit budget
and replayed for every case on both Machines at two seeds.
[Classifier and reproduction steps](independent.md) · [Measured schedules](independent.json)

## Scope and reproduction

The [four-lane extension](wide-lookup.md) fuses adjacent case bodies after private-word promotion. It prices the larger jump key and compares both widths with gathers on the same consumer.

These optima cover the encoded reduced graphs. The live inputs already
include the packed table and the key bits for each lane. The source IR
producer of the table, key release times across outer pipeline stages,
register allocation against the rest of the kernel, and the cost of growing
the static case tables still matter in a full compilation. The measured
cycle differences cannot be subtracted from a full benchmark tape. The
[production SSA audit](https://github.com/jmalicki/anthropic-perf-eval/pull/737)
identifies compatible tables and consumers in 64 of 192 ordinary gather groups.
Its physical records are ordered left child, right child, node; this ladder
orders the node first. A production lowering must map fields through the
verified table and consumer identities and honor their actual lifetimes.

Run the study from the repository root. The first and third commands use a
solver slot. Set `OUT` to a new directory for the generated files.

```sh
PYTHONPATH=. python scripts/build_slot.py run --slot S --who dispatch-study --minutes 8 --purpose 'Measure matched dispatch choices' -- python -m scripts.research.dispatch_choice_study solve --charge-setup --output "$OUT/clocks.json"
PYTHONPATH=. python -m scripts.research.dispatch_choice_study verify "$OUT/clocks.json" --allow-unproved --output "$OUT/comparison.json"
PYTHONPATH=. python scripts/build_slot.py run --slot S --who dispatch-formulation --minutes 8 --purpose 'Measure open formulation strength' -- python -m scripts.research.dispatch_formulation --output "$OUT/formulation.json"
```
