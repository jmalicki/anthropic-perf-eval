# A shared child and grandchild bank reaches 889 cycles

The [graded 889 recipe](stage1-graded-889-plan.json) adds two child selectors to the [890 shared-sink plan](shared-grandchild-sink.md). At round 6, groups 1 and 2 route their two child payloads through the same bank used one round later for their four grandchildren. Each site builds one predicate-dependent vector of bank/sink pointers. Both rounds use that vector. The compiler keeps the other 30 round-6 groups on their existing scratch path.

| Plan settings, 16 rounds × 256 items | Cycles | ALU | VALU | Arithmetic lanes | LOAD | STORE | FLOW | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Private grandchild sinks | 891 | 10,577 | 5,317 | 53,113 | 1,662 | 1,087 | 860 | 1,499 |
| Shared grandchild sink | 890 | 10,558 | 5,316 | 53,086 | 1,659 | 1,087 | 860 | 1,504 |
| Shared sink and children 1–2 | 889 | 10,566 | 5,313 | 53,070 | 1,661 | 1,119 | 858 | 1,483 |

Each selected child formerly XORed both candidate vectors with the same incoming value in 16 scalar instructions, then selected one result. The new site issues eight default stores, eight conditional stores and one vector reload. One eight-lane XOR produces the same next hash input. Its address select also supplies the first-predicate address used by two grandchild store families. The measured reduction for the two sites is 16 arithmetic lanes and two FLOW issues. They consume two additional LOAD and 32 STORE issues.

## What keeps the two uses compatible

The matcher follows the grandchild's first predicate to an earlier child select. Its two XOR arms must use the same per-lane incoming values in the same order, and their eight payloads must belong to the same loaded packets as the grandchildren. Each removed XOR must have only the matched reader. The incoming lanes must identify one vector unambiguously. Explicit child sites that fail these checks cause the build to fail.

The physical bank and sink must both have valid leases from the child through the grandchild, including the full eight-word footprints of other accesses and exact covering restores. All 16 child stores keep their physical destination footprints. Each bank reload observes a producer from its own site, and conflicting effects of other sites retain their normal ordering. The sink pointer is materialized before its earliest selected reader across all sharing banks.

The 889 tape passes the unmodified strict frozen suite and frozen frame check. Both simulated headers and both fixed seeds pass. Symbolic kernel-to-SSA replay proves the emitted tape implements its schedule. Temporal equivalence with the 890 SSA proves equality of all output values and memory outside indices on both headers, with zero Z3 queries. No solver timing or speedup estimate enters the comparison.

Run the full graded pins with `uv run pytest -q -m ci_only tests/test_891_incumbent_pin.py`. The recipe records the address encoding and complete tape digest. The source-selection and rejection checks are in `tests/test_packet_grandchild_bank_sites.py`.
