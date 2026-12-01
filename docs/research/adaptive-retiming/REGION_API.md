# Scheduling a consumer with the smallest witnessed region

The region solver accepts a schedule, a finite set of alternative encodings and issue times, renewable resource capacities, precedence edges and a consumer deadline. CP-SAT chooses both the encodings and the issue times. The same API found a two-channel circuit sample one tick earlier and advanced a final vector store on the graded kernel. In each case the minimum number of other sites that must change is exactly two. [Solver](../../../solver/witnessed_region.py) · [Application adapters](region_example.py)

| Input | Source consumer cycle | Consumer alone | With its blocking producer | With one competing site | Minimum in supplied instance |
|---|---:|---:|---:|---:|---:|
| Two-channel circuit | 2 | 2 | 2 | 1 | 1 |
| Three bundles of the generated 895 kernel | 885 | 885 | 885 | 884 | 884 |

On the real instance, the source places the last two lanes of SSA 13398's XOR in cycle 884. A one-cycle read-after-write edge prevents the store from consuming them in 884. Opening the XOR alone allows it to choose scalar or packed execution. With the VALU constraint relaxed, packing the XOR reaches the deadline and requires seven VALU slots in 883 against a capacity of six. Opening a native right shift lets CP-SAT move that operation to ALU lanes and return to six VALU slots. The adapter chooses the consumer and lookback window. The solver chooses the competing site from nine eligible sites, its encoding and the lane schedule.

The three restricted models contain 4, 24 and 44 variables, with 21, 49 and 67 constraints respectively. The separate all-candidate minimum-change query uses 172 variables and 338 constraints. Lowering the solver's selected forms preserves the three bundles' complete scratch and memory transfer for arbitrary entry state. The resulting whole kernel passes the strict frozen harness and the local and frozen visible-memory replay on two seeds at **895 simulator cycles**. Its JSON SHA-256 is `de2271cf280218ffcfb63194735b258f5ca283def4301aaa9f70b824459dd758`.

The circuit uses Boolean inputs, a one-slot two-channel unit, a one-slot single-channel unit and a sampler. One sum channel initially finishes in tick 1. Issuing both sums on the two-channel unit in tick 0 would require two slots unless the independent filter switches to the single-channel unit. Restricted models grow from 4 to 12 to 20 variables. The circuit adapter checks every outgoing register for all 16 assignments of its four inputs.

## Running the examples

From the project root with the Python dependencies installed, the checked-in instances suffice. The compressed real instance contains the reference bundles and encoder recipes and is 3.4 KB. Each command examines one finite region.

```sh
study=docs/research/adaptive-retiming
out=$(mktemp -d)
python "$study/region_example.py" tiny
gzip -dc "$study/instances/graded895_883_885.json.gz" > "$out/real.json"
python "$study/region_example.py" stored-machine "$out/real.json" \
  --wrapped-kernel docs/research/897-witness/kernel.json.gz --out-kernel "$out/selected.kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$out/selected.kernel.json"
python -m solver.witnessed_region "$study/instances/dual_channel.json" --schedule "$out/selected.json"
python -m pytest -q tests/test_witnessed_region.py
```

The application examples run their respective independent boundary checks. The generic command prints `"transfer": "unchecked"` because a resource/precedence instance alone carries no application semantics. Both commands independently check that their selected schedule satisfies the original encoded modes, capacities and edges.

For the full-kernel reproduction, the stored-machine command removes the two
boundary pauses from the checked-in archive, checks the source's three-bundle
region, and substitutes the independently validated plan. It reproduces the
selected kernel hash above without rebuilding the compiler.

To regenerate the region itself from a different compiler build, supply a
matched graded kernel and scheduler JSON. The adapter imports the original
lowered slots in the chosen window, opens scalarizable vector arithmetic at
earlier ticks, and keeps other slots and addresses anchored.

```sh
python "$study/region_example.py" machine "$DATA/graded.kernel.json" "$DATA/graded.ssa.json" \
  --cycle 885 --engine store --slot 0 --lookback 2 \
  --instance "$out/regenerated.json" --report "$out/report.json" --out-kernel "$out/selected.kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$out/selected.kernel.json"
python -c 'import json,sys; from scripts.study_bank_pointer import simulator_check; print(simulator_check(json.load(open(sys.argv[1]))["instrs"]))' "$out/selected.kernel.json"
```

## Supplying a different instance

- `capacities` maps resource names to nonnegative integer capacity per tick.
- `sites` maps site names to a witnessed `source_form`, a `source_times` mapping of unique semantic atom IDs to issue ticks, and a `forms` mapping. Each form partitions exactly those atom IDs into issue units. Each unit supplies `atoms`, an explicit `ticks` domain, and a `use` mapping of resources to integer demands. A unit issues once. Its atoms share that tick. Competing forms may group these atoms differently and use different resources. A fixed background job can have one form and one permissible tick.
- `edges` contains triples `[producer_atom, consumer_atom, minimum_distance]`. Include every dependency on which the intended scheduling model relies. Conditional implementation details belong in the form or application adapter. This schema represents alternatives over a common set of observable atoms with unit-duration issue. Multi-step generalizations need explicit intermediate atoms and appropriate dependencies.
- `goal` gives the consumer `atom` and integer `deadline`. An optional `pressure` mapping with `tick` and `resource` ranks diagnostic checks among competing explanations. The hint changes neither the model nor the exclusions. [Complete circuit instance](instances/dual_channel.json)

For in-process use, call `analyse(instance, boundary_check=check, limit=5)`. The callback receives the provided source and selected plan. A callback that returns false rejects the result. The deterministic-time limit applies to each CP-SAT query. `validate(instance, plan)` also checks externally supplied schedules. The solver has no dependency on the benchmark's word width, opcodes, score, or engine names.

## Reading the bounds

Every restricted earliest-consumer model still contains the supplied incumbent. The solver folds pinned sites into per-tick occupancy and fixed edge endpoints. If the consumer alone misses its deadline, the all-candidate model minimizes how many collateral sites must change to meet it. A proved optimum establishes the minimum count within the supplied window and forms. Other equally small supports may exist. The report shows one such support as a sequence of expanding restricted models. A precedence witness identifies a pinned producer too late for the selected consumer. A capacity witness requires a restricted solution that reaches the deadline when one resource is relaxed and a selected neighboring change that frees an overloaded column. More complex interactions are labeled `joint_support` when only the minimum-count proof is available.

`resource_relaxation.lower` bounds the earliest consumer in the supplied instance after all capacities are removed. A feasible schedule in a pinned region is an upper bound for that instance. Their intersection is reported in `consumer_time_in_supplied_envelope`. The `lower` on each restricted row applies only to its listed active sites and fixed exterior. An infeasible deadline excludes that deadline in the named model. An incomplete solve retains its status and any checked source or returned witness. Selecting a support serves region construction and preserves the original and alternate encoding choices there. It does not certify that other regions can be removed from a global search.

The local target measures when a store issues. A global 880-, 860-, or 840-cycle horizon tests a distinct whole-program objective. The 880 kernel is inspectable and 860 is a published verified score with an unpublished implementation. None of those scores enters this solver's exclusion logic.

## Stage 1 count bounds on split physical lanes

The count bridge maps a packed vector to one VALU issue unit and its scalar form to eight independent ALU units. Each scalar unit has its own physical issue time. Fixed slots contribute per-cycle background. One real site at the last tick stays explicit so the validated source makespan is an inclusive cutoff covering every placement in the region. The count instance uses zero temporary words for these units because the physical region already fixes their scratch operands and destinations.

Stage 1 gives each unit a release lower bound from its feasible atom ticks. It relaxes holes in tick domains, intermediate scratch ownership and atom edges. A unit whose joint tick set is empty gets a conservative count-domain release. Exact Stage 2 then reinstates the complete tick sets, equality of all atoms in each selected co-issue unit, and the original latency-0/1 scratch and memory edges. The materializer independently checks source and selected block transfers on symbolic input words. The graded source has 612 split families across two ticks. All 4,896 lane slots match their SSA parent/lane IDs, affine physical operands and recorded issue ticks. The SSA cycle equals the final lane tick for all 612 families. Crossing split families stay pinned to the recorded slots. The atomic SSA cutter still refuses an arbitrary whole-kernel split-shift projection.

| 895 calendar, final store at 885 | Binary sites | Nominal vectors | Survive checked count bounds | Full exact variables / constraints | Folded exact variables / constraints | Optimal store tick |
|---|---:|---:|---:|---:|---:|---:|
| Ticks 883–885 | 8 | 256 | 4 | 158 / 615 | 118 / 485 | 884 |
| Ticks 882–885 | 11 | 2,048 | 7 | 215 / 905 | 175 / 775 | 884 |

In both cases an ALU-only energy row leaves at most eight slots for scalarizing the movable vector operations. Dividing by eight proves a ceiling of one scalar form. The fixed-VALU row and the exactly-one choice constraints require at least one scalar form. Four sites released too late cannot use all eight ALU lanes. The independent time-indexed oracle for the three-bundle region found two feasible form vectors through tick 885. The source scalarizes XOR 13398. The other vector scalarizes the native right shift `native/883/1` and packs XOR 13398. Only the latter reaches tick 884. The exact solver optimizes timing within the four coarse survivors.

Run the checked-in three-bundle example with:

```sh
python -m solver.count_bounds physical-region docs/research/adaptive-retiming/instances/graded895_883_885.json.gz
```

To generate the region directly from the compiler outputs, materialize its chosen schedule and replay the frozen grader:

```sh
PYTHONPATH=. python docs/research/adaptive-retiming/region_example.py machine \
  graded.kernel.json graded.ssa.json --cycle 885 --engine store --slot 0 \
  --lookback 2 --count-bounds --report region-report.json --out-kernel retimed.kernel.json
sh scripts/check_upstream.sh --strict --kernel retimed.kernel.json
```

Use `--lookback 3` for the four-bundle result. Both materializations passed strict grading at 895 cycles. The explicit 897 input contains this same 895-cycle SSA calendar between two pause-only bundles. Passing `--boundary-pauses` verified both wrappers, solved in SSA time, restored them on output and passed strict grading at 897 cycles. The consumer improvement is local to the selected store.
