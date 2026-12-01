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
