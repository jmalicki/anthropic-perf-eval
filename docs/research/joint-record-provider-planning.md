# Planning record storage and lookup together

The normal `refine` command can choose native packet-record storage and its
consumer together. The three-word source supports a mirrored-pointer lookup.
The four-word source also exports an anchor address, so the second record
can use either the mirrored pointer or the anchor plus the two new path bits.
The same typed cover includes the storage provider, its setup charge and the
consumer. Requiring the anchor port prevents pairing the anchor consumer with
three-word storage.

The provider already borrows the index array, so multiple eligible record
depths cannot be combined in this cut. The normal command scores the
shallowest discovered depth and records any unexamined depths in the trace.
An incompatible seed keeps its verified incumbent and records the refusal.

```sh
out=$(mktemp -d)
uv run python -m scripts.emission_structure refine \
  --budget 0 --provider-budget 8 --provider-family packet-records \
  --seed-plan docs/emission_plans/path_flow90.json --execution-contract graded \
  --out "$out/plan.json" --save-kernel "$out/kernel.json" --trace "$out/trace.json"
```

On the 16-round, batch-256, height-10 control, the solver exhausted two tied
count-optimal covers at 956. Their rebuilds ran at 966 cycles for three-word
storage and 968 for four-word storage, both with mirrored lookup. The
graded seed ran at 1,011 cycles. The original count model had 18 variables,
51 constraints and zero intervals. The cycle gain is relative to this seed.

The native allocator and scheduler materialize the chosen layout and lookup.
Replay checks staged writes and lookup RAW edges in the emitted SSA. For an
anchor consumer it also checks that each address FMA reads the exact chosen
record field from the corresponding earlier VLOAD lane. Symbolic replay
checks the machine program against the emitted SSA for both supported headers,
and simulation checks the final values and frame outside the index array.
The ordered SSA proofs for the 136- and 264-item anchor covers also establish
all-input equivalence to their no-record controls on both headers. The proofs
use bounded sets of addresses to keep the loaded anchors distinct from adjacent
tree payloads.

## Exhaustive checks

The bounded native tests enumerate four verified covers per shape as an
oracle for the regular count-ranked planner. The table lists simulator cycles
under the configured greedy scheduler. These measurements are schedule
witnesses for the exact covers. Their whole-graph scheduling optima remain
unresolved.

| Rounds / batch / height | No record | Packed / mirrored | Anchor storage / mirrored | Anchor storage / anchor lookup | Count objective and tied covers |
|---|---:|---:|---:|---:|---|
| 7 / 136 / 6 | 352 | 321 | 321 | **319** | 261, all three record covers |
| 8 / 264 / 7 | 717 | 696 | 696 | **691** | 610, packed / mirrored and anchor storage / anchor lookup |
| 9 / 520 / 8 | 1518 | 1486 | 1488 | **1478** | 1335, packed / mirrored only |

Each of those three count models had 16 variables, 39 constraints and zero
intervals, with `OPTIMAL` status and exhausted ties. The 520-item winner has
count floor 1336 and takes eight fewer simulator cycles than the count
winner. Count ties alone leave such candidates unresolved.

Two exact small scheduling tests also exhaustively solve every materializable
assignment using an independent time-indexed formulation. The regular Stage 2
scheduler reproduces each optimum and the complete set of ties. With one
region, the count winner requires four cycles. Both anchor consumers use the
same three-cycle schedule of a store followed by two FLOW operations.
With two regions, the optimum is four cycles, with both packed consumers or
either anchor consumer in one region and the packed consumer in the other.

| Regions / legal assignments | Count vars / constraints / intervals | Stage 2 vars / constraints / intervals | Exact optimum / tied assignments |
|---|---:|---:|---:|
| 1 / 4 | 11 / 23 / 0 | 65 / 102 / 45 | 3 / 2 |
| 2 / 16 | 21 / 42 / 0 | 129 / 200 / 90 | 4 / 5 |

The native whole-emission CP-SAT builds for the selected anchor cover also
passed the same materialization and replay checks. With one worker and a
deterministic budget of 3, the native models returned the following feasible
schedules. Initial model constraint counts include intervals.

| Rounds / batch / height | Variables | Constraints | Intervals | Status | Witness / emission lower bound |
|---|---:|---:|---:|---|---:|
| 7 / 136 / 6 | 25,116 | 116,726 | 17,801 | FEASIBLE | 320 / 261 |
| 8 / 264 / 7 | 58,089 | 273,698 | 40,790 | FEASIBLE | 692 / 610 |

```sh
uv run pytest -q tests/test_joint_record_providers.py
uv run pytest -q -m deep tests/test_joint_record_providers.py
```
