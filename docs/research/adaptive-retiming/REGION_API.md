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
python "$study/region_example.py" stored-machine "$out/real.json"
python -m solver.witnessed_region "$study/instances/dual_channel.json" --schedule "$out/selected.json"
python -m pytest -q tests/test_witnessed_region.py
```

The application examples run their respective independent boundary checks. The generic command prints `"transfer": "unchecked"` because a resource/precedence instance alone carries no application semantics. Both commands independently check that their selected schedule satisfies the original encoded modes, capacities and edges.

To regenerate the real instance and the complete kernel, first generate the graded input artifacts by running `python -m scripts.verify_address_execution_contracts --out "$DATA"`
in a release-built checkout of the verified reproducer at `b3ba702a`. The
checked-in standalone fixtures and transfer checks require only this checkout
and its Python dependencies. The adapter accepts a different straight-line schedule from the same compiler, a consumer location and a lookback. It imports the original lowered slots inside that window, opens scalarizable vector arithmetic at earlier ticks, and keeps other slots and addresses anchored. The consumer may move anywhere inside the window. Its actual source form and all candidate competitors remain available to the solver.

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
