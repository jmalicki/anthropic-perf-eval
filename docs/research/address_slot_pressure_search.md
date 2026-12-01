# Search address forms with a pinned issue schedule

The address search loads a baseline emission plan, compiles it under the graded contract, and discovers three-bit address covers from its scheduler JSON. CP-SAT ranks the address forms with the recorded non-cover instructions occupying their actual issue slots. The 900-cycle baseline produced a **897-cycle** kernel, with 1,525 peak live scratch words. Its 32 discovered sites use 18 `b` forms and 14 `a` forms. Both objectives selected this assignment. [Saved selected plan](../studies/stage1-solver-address-897-plan.json) · [Address form identities and materialization](address_forms_producer.md)

## Model and handoff

Each opened site has its original private cone and final address operation as alternative `a`. Alternatives `b` and `c` use the compiler's shared form definitions and require their input SSA definitions in the source. An external operand is ready after its latest issued part. The address must issue before the earliest part of its first recorded consumer. Sites with overlapping covers or dependencies on another opened cover remain fixed. The model keeps split scalar lanes outside the covers as actual pinned issue occupancy.

The source schedule is checked directly against the projection before solving. The first objective minimizes cover VALU usage, then the sum of address completion cycles. The second reverses that order. Both report an optimum and matching solver bound for this particular issue-slot projection. The model retains the supported forms in each opened cover. It does not constrain the unrestricted compiler or prove a lower bound on whole-kernel cycles. It does not model scratch relocation or an outside consumer's rescheduling.

The compiler receives only the selected forms, discovers their physical offsets again, and schedules the whole program. The search compares simulator cycles, keeps the incumbent on ties, and validates visible memory with two seeds on both header layouts. It checks each selected form against the resulting SSA before accepting a candidate. Duplicate assignments are measured once, rather than enumerating an empirical residual portfolio. The winner is then rebuilt and saved as a normal emission plan, kernel and scheduler JSON.

The earlier 895-cycle graded archive used 30 `b` forms from a different, empirically searched schedule family. This pinned model finds a distinct result, three cycles faster than its actual graded compiler baseline and two cycles slower than that archive. The archived program is never opened as a search input. The recorded 897 kernel SHA-256 is `7de4ec9ac959ac27627f837f5ffb648589c6d3a5d38f8f30bdd7c0c6dd9e51ba`. It passed the strict frozen harness and symbolic machine replay on both layouts.

## Reproduce

```sh
sh scripts/build_scheduler_rs.sh --release
out=$(mktemp -d)
uv run python -m scripts.search_address_forms \
  docs/studies/stage1-portable-address-902-plan.json --out "$out" --deterministic-time 3
sh scripts/check_upstream.sh --strict --kernel "$out/winner.kernel.json"
uv run python -m verification.kernel_dataflow \
  --kernel "$out/winner.kernel.json" --scheduler "$out/winner.ssa.json"
uv run pytest -q tests/test_search_address_forms.py
```

The standalone output `search.json` reports the pin-scoped optimization statuses and measured candidates. On timeout or refusal the search keeps the best checked full program. The saved plan's `build_options` can also be passed directly to the normal builder with `emission_plan` set to the plan path.

## Release shared setup and direct consumers

With address covers alone, the recorded fallback broadcasts constrain the
entire model. The same three broadcasts issue at ticks 178, 182, and 198 in
the baseline, although their source scalar definitions are ready at 13, 27,
and 29. A different address form creates earlier consumers of those offsets.
Even opening 288 direct consumers leaves 12 of 32 sites without a feasible
`b` form in the cut before issue capacity is counted.

The setup mode finds direct broadcasts among alternative operands and allows
each existing instruction to issue earlier than its original use. Each word
still has one definition. The broadcast consumes its usual issue slot and
keeps the old issue tick as its latest permissible placement, preserving
the pinned consumers. The CP-SAT solution is optimal for the bounded
projection and expands the selected mix to 26 `b`, three `c`, and three
`a`. Its whole-program compiler rebuild reaches 897 cycles and reduces peak
live scratch from 1,525 to 1,501 words. The three shared broadcasts issue at
ticks 22, 21, and 22 in the rebuild. The physical operations touch no scratch
above word 1500, leaving aligned banks 1504–1519 and 1520–1535 available
through the entire schedule. Both layouts passed symbolic replay and the
strict frozen grader reached 897 cycles.

Successor mode also opens exclusively owned, directly emitted consumers
of each address. Each keeps a latest issue tick set by its own first
frozen successor. Memory edges to fixed instructions retain their exported
latencies as issue-time bounds. Consumers with a potentially moving memory
neighbor keep their recorded placement. A single-slot issue interval is shared across the address
choices for an unchanged consumer. Actual positively delayed consumers in
a verified incumbent build receive extra objective weight according to
their observed delay when matched by destination, opcode, engine, and region.
This softens the ranking without using the archived assignment or excluding
a form on empirical grounds. The concrete projected bounds apply only while
the remaining outside instructions are pinned. Recompilation checks the
actual schedule and scratch independently. The successor search starts with a
validated lift of the setup-only schedule and keeps the source consumer
placements as a hint. With deterministic time 12, opening 288 consumers
and four broadcasts gave CP-SAT status `FEASIBLE` and returned the same
assignment as the setup-only solution. The rebuilt kernel stayed at 897
cycles and 1,501 peak words. This run does not establish that 897 is optimal.

The historical 895 build issues 24 fewer ALU slots and nine fewer VALU slots
than the first 897, at a cost of 12 more FLOW slots, with other engine counts
unchanged. The lower-peak 897 recovers eight of those ALU slots and seven of
the VALU slots while adding five FLOW slots. This accounts for the footprint
differences between materialized kernels. It does not identify a sufficient
cause of the remaining two cycles.

```sh
out=$(mktemp -d)
uv run python -m scripts.search_address_forms \
  docs/studies/stage1-portable-address-902-plan.json --out "$out" \
  --open-boundary setup --prefer-lower-peak-on-tie \
  --incumbent-plan docs/studies/stage1-solver-address-897-plan.json \
  --deterministic-time 12
sh scripts/check_upstream.sh --strict --kernel "$out/winner.kernel.json"
uv run python -m verification.kernel_dataflow \
  --kernel "$out/winner.kernel.json" --scheduler "$out/winner.ssa.json"
```

[Saved lower-peak plan](../studies/stage1-shared-setup-address-897-plan.json)
rebuilds SHA-256 `0c623ad617b93fa6f9bac7bb90afcfdf9040bce2e780c85fdc5d5b7ac0be2a93`.
The default tie behavior still keeps the original incumbent. The opt-in
scratch tie-break lets the lower-peak kernel flow to downstream experiments.
For the feedback run, change to `--open-boundary successors` and use the
saved lower-peak plan as the incumbent. The command rebuilds that plan
before it reads any timing feedback.
