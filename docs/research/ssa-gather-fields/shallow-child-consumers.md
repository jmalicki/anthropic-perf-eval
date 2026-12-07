# Child consumers outside the banked shallow lookup grammar

The banked 888-cycle tape has 24 round-3 and 24 round-14 groups that match the three-key address grammar and consume three fields per load. They route the child fields through scalar XORs before selecting the child. The analysis binds SSA operands to their reaching physical scratch definitions on the [native banked tape](https://github.com/jmalicki/anthropic-perf-eval/pull/865). The original frontier covers the other sixteen groups. [Lookup opportunity frontier](https://github.com/jmalicki/anthropic-perf-eval/pull/868)

| Field or result | Actual consumer across the 48 groups |
| --- | --- |
| Fields 0 and 1 | 768 scalar child-arm XORs. Both arms in each lane use the same just-computed hash word. |
| Field 2 | 384 scalar root XORs with the preceding hash state. |
| Fields 3–7 | No SSA users across the 384 full-width VLOADs. |
| Two sets of arm XORs | 48 eight-lane FLOW selects, one per group. |

Both layouts verify the two Boolean arms of `select(p, h ^ child0, h ^ child1) = h ^ select(p, child0, child1)` for each of the 384 lanes. This factors one child XOR per lane while retaining the root XOR and the branch orientation. The physical scratch trace reaches 1,024 scalar STOREs and 28 VSTOREs from the root XORs and muxes. This is instruction-level scratch reachability. A full ordered-memory check verifies store addresses and payloads separately.

A fixed-calendar rewrite cannot simply rebind the original mux inputs to the raw VLOADs. Only 247 of 768 raw child field versions still reach the mux dates, and no group's raw scratch locations form the two required lane vectors. With directly adjacent field pairs, a single FLOW select would require arm bases one scratch word apart. Each adjacent lane would then share one scratch address across distinct child fields. The existing even/odd selectors put the useful lanes two scratch words apart so each selector can read the desired adjacent pair. Placement and the two FLOW issues are part of that implementation.

## Full-program control

The existing `packet_strided_selects` option selects both parities for R4 group 1 and R15 group 0, the two consumers of R3 and R14 loads used here. Each group changes from sixteen arm XORs and one FLOW select to eight result XORs and two FLOW selects.

| Whole-program tape | Cycles | Arithmetic lanes | FLOW | LOAD | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Pinned banked native | 888 | 52,999 | 860 | 1,672 | 1,279 |
| Two-site strided control | 891 | 52,983 | 862 | 1,672 | 1,279 |

At this marginal cost, converting all 48 groups while holding other FLOW work fixed would require 908 FLOW issues. The two-site control therefore establishes semantic feasibility and a resource trade. A 860-cycle implementation would need to save FLOW elsewhere or use a different way to assemble the fields.

The control preserves the complete ordered SSA stream of 14,889 load-word address terms and 1,720 store-word address/value terms per header, including 864 conditional store words. Temporal comparison proves all 512 final memory words on each layout with zero SMT queries. The physical tapes pass scratch dataflow, the graded memory check, and both simulator layouts at seeds 123 and 9241. As a negative control, swapping only the two physical arm bases of the new even-parity R15 selector changes exactly final Values lanes 0, 2, 4 and 6 at both seeds on both layouts.

## Reproduce

Use the `ssa.json` and `kernel.json` from the [banked native replay](https://github.com/jmalicki/anthropic-perf-eval/pull/865). The [receipt](shallow-child-consumers.json) records both pinned digests and the outcomes. The compiler control was built with the native extension from `572ebbfbe4a11943220659a3910bcae004178de1`.

```sh
study=docs/research/ssa-gather-fields
run="$(mktemp -d)"
PYTHONPATH=.:packages/cpsat_lab uv run --locked python "$study/shallow_child_consumers.py" \
  "$banked/ssa.json" "$banked/kernel.json"
PYTHONPATH=. uv run --locked python "$study/shallow_child_control.py" build "$run/control"
PYTHONPATH=.:packages/cpsat_lab uv run --locked python "$study/shallow_child_control.py" \
  check "$banked" "$run/control"
```
