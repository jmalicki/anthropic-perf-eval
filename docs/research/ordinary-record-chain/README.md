# Adjacent packet records in the ordinary compiler

The joint packet portfolio can compare its selected banked program with a
chain of two-level records. The chooser emits the original ordinary SSA and
matches groups with real tree-access operands at their hash inputs. For each
candidate transition it requires the canonical mirrored index update, the
same coordinate at the following gather and all eight scalar address lanes
consumed by loads. A record covers an adjacent parent and child visit.
The compiler derives carry sites from those edges, including a carry into
the first non-record gather when the original SSA supports it.
The matcher runs on a fresh canonical emission from the compiler. Its
cached-boundary check recognizes the native selector and its live payload
operand. The compiler's existing cached selector semantics supply the
leaf/predicate relation used at that boundary. The shared ordinary options
guard rejects caller-supplied emission, transform and subprogram plans
before the chooser emits a source. The native `emit_cached_level_select`
and `emit_select_tree` build the selector from the real staged Tree nodes
and canonical path bits.

For each field order (child-first and root-first) the chooser walks
records two levels apart from the first boundary and tries every prefix
of two or more records the walk admits (at full size, the two- and
three-record chains). It uses the requested batch size to bound complete eight-word loads, and calls the
existing native provider to check full setup writes, permissions and
overlaps. The emitted lookup must have a typed RAW edge to a real setup
store. A record may use Indices and already-read input Values when the
native lease proof permits it. Final Values stores and protected Header
and Tree remain subject to the original contract. The unmodified incumbent
wins ties and failed trials.

The selection is a serial portfolio of paid native emissions. The final
native CP-SAT solve schedules only the chosen emission. The reduced
`open_fixed_layout.py` experiment separately selects and schedules one of
two real physical layouts in one CP-SAT model. It prices every instruction
including setup, all engine slots, original scratch bindings and conservative
memory epochs. It permits new clocks in either layout. Its bounds apply
to those physical forms.

## Full ordinary input

**Reproduced on main `f07406999` (2026-12-08)** with the two `generate_ssa_kernel.py` commands under "Reproduction" (run with `uv run`, plus `--validate`): the greedy build gives 888 with ordered instruction digest `8418d02a…` (the digest below) and record-chain choice `3/5/7/child-first`; the CP-SAT build returns the same tape at 888 with bound 885 after 2.00012 deterministic units. Both are PROVED and PASSED, pass `./scripts/check_upstream.sh --strict`, and hold the frame-preserving contract on both layouts. The greedy build took about 8 minutes of wall time, the CP-SAT build about 4.5. [Performance table](../../PERFORMANCE.md). The other full-size claims below (per-trial cycle counts, charged work) were not rechecked.

**Originally not receipted.** The full-size figures in this section, in
"Charged physical work" and in the certificate paragraph (889 to 888,
the CP-SAT incumbents and bounds, the per-trial cycle counts, the charged
work, and the ABI replay claims at height 10) come from runs whose outputs
are not checked in; `reduced-receipt.json` covers only the reduced joint
solver rows below. Rerun the commands under "Reproduction" to check them.
The height-6, batch-104, seven-round chain selection is pinned by
`tests/test_ordinary_packet_layout.py::test_joint_packets_can_choose_adjacent_records_without_a_three_level_band`,
which also replays the selected kernel on both simulators and checks it
symbolically against its SSA program.

At height 10, batch 256 and 16 rounds, the three record tables start at
Indices offsets 0, 24 and 120. The last writes through offset 503 and its
widest read ends at offset 508 inclusive. The initial Values reads and
final output writes remain ordered around the lease. Both ABI layouts pass
symbolic replay and reference/frame checks. The unchanged selected
banked program is 889 cycles. The child-first record chain runs in 888
cycles. Its native greedy digest is
`8418d02ad72eade4d8203e8cab75be3894920a1c7e95f22dd614b27c82fbae09`
over the ordered physical instructions.

| Selected native emission | Greedy and physical cycles | Native CP-SAT incumbent / bound | Final solve deterministic time |
| --- | ---: | ---: | ---: |
| Original public portfolio | 889 | 889 / 884 | 2.00087 |
| Child-first record chain | 888 | 888 / 885 | 2.00012 |

Both solves were feasible and left their complete greedy hints unchanged
in objective. Each used a requested limit of 2 deterministic units, with
one worker and seed 0. The shared original portfolio consumes an additional
2.3779741 solver units for child discovery and its four layout masters.
The added record trials are deterministic native placements and physical
retiming, which consume no CP-SAT units. Their charged greedy cycle counts
are 965 and 960 for the two-record candidates and 888 and 906 for the
three-record candidates. The reported CP-SAT bounds are for the selected
emissions.

At height 10, batch 192 and 16 rounds the original wins. The native greedy
arms score 759, 759 and 766. After physical retiming, the original is 753,
child-first is 756 and root-first is 763. The chosen original passes
symbolic replay and reference/frame checks on both headers. The smaller
height-6, batch-104, seven-round comparison picks the chain at 201 after
physical retiming, down from 219.

## Joint choice and scheduling controls

Each arm below had the same requested budget of 2 deterministic units.
The model schedules a complete fixed-binding physical program, with the
setup, loads, restores when present, and final Values observation included.
The smallest control compiles the record selected from an ordinary
parent/child transition. Its times are proved optima in this model.

| Height / batch / rounds | Fixed original | Fixed records | Open | Formulation |
| --- | ---: | ---: | ---: | --- |
| 4 / 16 / 5 | 76 / 76 | 73 / 73 | 73 / 73 | Guarded intervals |
| 4 / 24 / 5 | 86 / 86 | 76 / 76 | 76 / 76 | Guarded intervals |
| 6 / 104 / 7 | 219 / 185 | 201 / 174 | 201 / 174 | Guarded intervals, presolve off |
| 6 / 104 / 7 | 219 / 185 | 201 / 175 | 201 / 175 | Separate blocks, presolve on |

The initial guarded formulation without precedence domains, with
presolve on, returned UNKNOWN for the open larger model after 2.002
deterministic units. Each input tape is a complete witness on its own.
The separate-block formulation keeps both sets of constraints active
with independent engine calendars, and links only the selected block's
end to the objective. An inactive block can always use its source
witness. `reduced-receipt.json` records status, bounds and code digests
only, not validation; replay each solver output with the
`--validate-only` loop under "Reproduction" before relying on it. The larger case retains a 26-cycle open gap with separate
blocks.

The CP-SAT Lab builder accepts these same fixed-binding graphs and validates each witness against its own lags and per-engine capacity. It builds both the guarded interval model and the separate blocks from the same inputs. Each model uses a shared witness horizon of 219 and a proved path floor of 174 for the open choice. Only the chosen block must fit the optimized end. In the separate form every other block can use its validated witness.

The matched open ablation below keeps presolve on, complete hints, seed 0 and one worker. Removing precomputed start domains changes only the start-variable domains. It retains the guarded heads, transitive end lags, resource rows and objective. The last row also drops the explicit common path floor from the objective domain. It retains every other model coordinate.

| Formulation | Precedence domains | Objective domain starts at | Incumbent / bound |
| --- | --- | ---: | ---: |
| Guarded intervals | Yes | 174 | 201 / 174 |
| Guarded intervals | No | 174 | 201 / 174 |
| Separate blocks | Yes | 174 | 201 / 175 |
| Separate blocks | No | 174 | 201 / 175 |
| Guarded intervals | No | 1 | 201 / 174 |

All five runs reproduce the same record tape on both ABIs. In this matched experiment, independent resource calendars improve the lower bound by one cycle. The initial UNKNOWN differs from this model in further guarded precedence rows and remains unexplained by either static domain change alone. The machine-readable receipt records deterministic work and branch counts. [Ablation receipt](unit-alternative-receipt.json)

### Source-derived endpoint floors

The 219-cycle original and 201-cycle records witnesses have 3,211 and 3,186 issues respectively. The proof authenticates both instruction digests and retains all 20,770 and 22,386 edges in their fixed-scratch and conservative memory chronology graphs. Resource-aware predecessor and successor windows prove 219 for the original and 198 for records. The records horizon 198 would require 355 VALU issues in ticks 67 through 125, which have 354 slots. Records therefore needs at least 199. Exactly one arm must run, so the common lower bound is 199.

Adding each proved guarded floor and the unconditional 199 row leaves the open CP-SAT model at 201/199 in 2.001733 deterministic units with 67,922 branches. The matched base is 201/175 at 2.002681 units with 68,357 branches. Both outputs are the same physically replayed records tape. The records-only checks with every proved issue release and drain row return UNKNOWN at 199 and 200 after their two-unit limits. Neither target is excluded and no shorter tape was found.

The proof pass is separate from the solver budget. It checks both whole graphs and does about 53.7 million ancestor-lag merges for the original and 57.0 million for records across both directions, then verifies a capacity overload at horizon 198. An independent histogram recurrence reproduces both complete window digests. The result concerns these fixed instruction and scratch bindings with the retained memory chronology. [Endpoint and solver receipt](endpoint-layout-receipt.json)

### Refining the 199–201 gap

At horizon 199, ten saturated VALU intervals exclude other VALUs from their slots and remove 578 issue dates. Propagating the original precedence edges removes another 3,709 dates. Forty mandatory LOADs then fit only in ticks 35–53, which have 38 slots. Independent replay uses ordinary Python date sets to check the ten saturations, every retained precedence, and the named terminal LOAD cohort. This raises the certified two-arm floor to 200 for the same fixed scratch bindings and memory chronology. The 201 witness remains the upper bound.

At horizon 200 the root domains have no saturated resource interval, leaving 39,626 dates. The single bounded split tests whether LOAD issue 2942 starts by tick 152. The selected LOAD window 147–152 has eight compulsory jobs and 12 slots. Both complementary cases survive. The early case removes 545 more dates beyond its assumption and the late case removes one. The union recovers the original dates. Keeping the actual conditional restrictions gives 149 guarded date rows in an otherwise exact fixed-resource interval model.

| Horizon 200 formulation | Status | Actual deterministic time | Branches |
| --- | --- | ---: | ---: |
| Prior direct intervals with proved windows | UNKNOWN | 2.00002 | 63,184 |
| Boolean issue thresholds | UNKNOWN | 2.00181 | 0 |
| Hall domains with a single guarded split | UNKNOWN | 2.00195 | 111,810 |

The Boolean model uses one literal for each date threshold inside a proved issue window. Each precedence becomes a family of literal implications. Each resource charges the unique transition for every issue. This represents the same fixed schedules, and its 116,175 rows spend the measured H200 budget before any branch. The Hall model retains all resources and edges with 25,728 rows. The guarded split allows branching but still yields neither a witness nor refutation. One follow-up on this exact H200 model at 12 requested deterministic units remained UNKNOWN after 12.000014 units, 458,552 branches and 116,216 conflicts. It did not produce a tape. The certified interval remains 200–201 cycles. [Proof transcript](hall-layout-certificate.jsonl)

## Charged physical work

| Issue owner | Change in ALU-equivalent lanes | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: |
| Setup | +567 | +28 | +32 | +1 |
| Round 6 | −242 | −5 | −64 | +32 |
| Round 7 | +496 | +224 | −1024 | −65 |
| Round 8 | −1326 | −259 | 0 | 0 |
| Round 9 | +566 | +1 | 0 | +35 |
| Setup and rounds 6 through 9 | +61 | −11 | −1056 | +3 |
| Full program, including all other rounds | +45 | −11 | −1056 | +1 |

The 256 round-8 node reads now arrive as two demanded child fields from
the same 256 round-7 parent VLOADs. Round 6 uses 256 round-5 VLOADs the
same way. The old R7 routing spent 1024 STOREs and 32 VLOADs to serve
R7 and still needed 256 raw R8 VLOADs. Round-8's 259 attributed LOADs
include three constant-load issues. The replacement spends 52,979 pooled
arithmetic lanes, an increase from 52,934. Store traffic and binding
improve. The arithmetic count alone still exceeds the 51,600 slots
available at 860 cycles.

An independent certificate proves 888 optimal for the exact 888 tape's
fixed issue forms and scratch bindings. At horizon 887, ticks 227 through
706 would have to hold 2,881 VALU operations with capacity 2,880; even
dropping memory-order edges retains that contradiction. Its separately
reallocated model has a floor of 886. The claim concerns those fixed-form
graphs. [Independent fixed-retiming study](https://github.com/jmalicki/anthropic-perf-eval/pull/924)

The earlier chooser borrowed the entire index array for one provider at
a time. This arm uses individually proved subranges. Combining the old
three-level bank or conventional packet family with the explicit chain
would give the same groups two address providers, so the alternative
uses the existing native record provider for the complete chain. The
native Values-lease guard still refuses `pack-xor-strided` and
`cancel-xor-masks` in this emission. Both specific rewrites create
scratch-only operations, check typed totality and preserve original
potentially faulting instructions during their local cleanup. Those
local guarantees do not establish that an entire combined pipeline
preserves all lease observers, reaching definitions and memory order.
This study uses the already admitted pipeline and leaves the guard intact.

## Reproduction

Use a native release extension with CP-SAT enabled. Run from the repo root.
The commands below use only ordinary inputs.

```sh
common=(--index-form mirrored --select-bit-source path --merge-hash-stages
  --cached-select bits-flow --execution-contract graded --memory-contract frame-preserving
  --greedy-priority wavefront --greedy-barriers none --greedy-groups-in-flight 32
  --greedy-stagger-cycles 9 --greedy-load-priority final-last
  --pressure-inflation-threshold .95 --greedy-split-shift
  --auto-joint-packet-portfolio --physical-scratch-retime)
trial=(--cpsat-workers 1 --cpsat-random-seed 0 --cpsat-deterministic-time 2
  --cpsat-probing-level 0 --cpsat-objective makespan --cpsat-makespan-rows floor
  --cpsat-greedy-bounds policy-only --cpsat-greedy-alap-slack none
  --cpsat-split-shift-hint --force-zero-gap)
python generate_ssa_kernel.py "${common[@]}" --use-greedy \
  --save-kernel full-greedy.kernel.json --output-json full-greedy.ssa.json
python generate_ssa_kernel.py "${common[@]}" "${trial[@]}" \
  --save-kernel full-cp.kernel.json --output-json full-cp.ssa.json
```

To reproduce the unchanged public arm on the same compiler, use this thin
diagnostic wrapper with the same arguments. It leaves every original
portfolio and solver option in place.

```python
import runpy
from solver import joint_packet_portfolio

joint_packet_portfolio.choose_record_chain = lambda ordinary, fallback, *, score=None: fallback
runpy.run_path("generate_ssa_kernel.py", run_name="__main__")
```

Use height 6, batch 104, rounds 7 for the reduced choice. Compile both
layouts with `--use-greedy`. With physical scoring, the old layout is 219
cycles and the selected 3/5 root-first chain is 201. Pass both physical
kernels to the joint solver, with the old one first.

```sh
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/open_fixed_layout.py \
  short-original.kernel.json short-chain.kernel.json --out open --budget 2 --separate-blocks
for tape in open/*.json; do
  python generate_ssa_kernel.py --validate-only "$tape" --execution-contract graded
done
PYTHONPATH=. python docs/research/ordinary-record-chain/compile_one_edge.py one-edge
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/open_fixed_layout.py \
  one-edge/original/kernel.json one-edge/stored/kernel.json --out one-edge-open --budget 2
PYTHONPATH=. python docs/research/ordinary-record-chain/census.py \
  full-greedy.kernel.json full-greedy.ssa.json
```

For the open ablation use those same two height-6 input tapes and `--open-only --budget 2`. Run once with the default guarded encoding and once with `--separate-blocks`, each with default precedence domains and with `--no-precedence-domains`. The final control uses `--no-precedence-domains --weak-floor` with guarded intervals. Give each invocation a fresh output directory. The archived runs use OR-Tools 9.15.6755 and `PYTHONHASHSEED=17`.

On the same two height-6 inputs, add `--open-only --budget 2 --separate-blocks --endpoint-floors` to rerun the strengthened open solve. The two optional checks use only the record input.

```sh
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/endpoint_feasibility.py \
  short-chain.kernel.json 199 200 --out feasibility --budget 2
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/verify_endpoint_windows.py \
  short-original.kernel.json short-chain.kernel.json
```

Run the threshold model, Hall experiment and independent certificate replay on the same records tape as follows.

```sh
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/order_encoding.py \
  short-chain.kernel.json 199 200 --out thresholds --budget 2
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/hall_encoding.py \
  short-chain.kernel.json 199 200 --out hall --split --budget 2
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/verify_hall_encoding.py \
  short-chain.kernel.json docs/research/ordinary-record-chain/hall-layout-certificate.jsonl
PYTHONPATH=packages/cpsat_lab:. python docs/research/ordinary-record-chain/check_encodings.py
```

To reproduce the extended run, invoke the same Hall command with horizon 200 only, `--split --budget 12`, and a fresh output directory. Keep one worker and seed zero from the driver and set `PYTHONHASHSEED=17`.

The census takes the native kernel and corresponding native SSA at the
same clocks. When physical retiming changes clocks, omit
`--physical-scratch-retime` for the census rebuild.

### Matching and relaxation at horizon 200

A second diagnostic checks all supported issue dates for each engine using
capacitated matching, alternating with exact precedence propagation.
Exhaustive enumeration verifies the matching filter on 686 tiny instances.
The 199-date infeasibility already has the independent Hall certificate above.
At 200, the matching fixed point retains 39,626 issue dates. The original
near-saturated split and sixteen further degree-ranked complementary splits
remove zero unconditional dates. Neither side of any split refutes the target.

A separate resource cut charges jobs between a reachable predecessor and
successor. If the charged jobs share an engine of capacity `c`, every one
has distance at least `p` from the predecessor and distance at least `q`
to the successor, then the endpoint lag is at least
`p + q + ceil(jobs/c) - 1`. The cut generator finds 441 stronger lags.
Both exact models, with and without these cuts, stay UNKNOWN within a
2 deterministic-unit limit each. The clock domains remain derived from
proved releases and drains, with no source-date caps.

The continuous threshold LP retains every precedence and all 441 lag cuts,
with service slack as its objective. A zero-slack optimum passes the
1e-6 solution check (26,805 fractional thresholds in the archived run;
the count depends on the optimum the solver returns). This
shows that the LP does not refute 200. The fixed physical 200–201 interval
is unchanged. [Receipt](h200-relaxation-receipt.json)

Use the exact 201-cycle chain from the reduced recipe above. The driver
authenticates its ordered tape digest and rebuilds the physical graph and
window proof directly.

```sh
PYTHONHASHSEED=0 PYTHONPATH=packages/cpsat_lab:. \
  python docs/research/ordinary-record-chain/h200_relaxation.py \
  short-chain.kernel.json --out h200-relaxation-results
```

The receipt records neither the hash seed nor the OR-Tools version of the
archived run.

The `--neighborhoods` mode checks whether 200 can be reached by compressing
this particular 201-cycle witness. Letting every issue stay or move one tick
earlier overloads VALU at 451 jobs for 450 slots in ticks 48–122. Allowing
every issue to move up to two ticks earlier or one later overloads ALU at
782 jobs for 780 slots in ticks 51–115. Both Hall deductions replay
independently with explicit date sets. A wider window of three earlier or
two later survives Hall filtering, which is only a necessary condition.
With the compressed calendar as a soft hint and all proved H200 dates
available, CP-SAT remains UNKNOWN at 2.000146 deterministic units. The
two overloads constrain neighborhoods of the 201 witness.
