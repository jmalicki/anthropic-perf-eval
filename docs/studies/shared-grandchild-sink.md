# Four packet reload banks share one discard window at 890 cycles

The graded 891-cycle plan routes four possible grandchildren from each depth-5 packet into a contiguous result at round 7. Across 32 groups it uses four pairs of eight-word windows. A group writes its default payload to its bank. Each of three conditional overrides writes either to the corresponding bank lane or to its sink lane. Only the bank is reloaded. Giving all four banks the same eight-word sink removes three address-vector constructions from startup.

The [890-cycle recipe](stage1-graded-890-plan.json) enables `packet_grandchild_shared_sink` with the original [891-cycle recipe](stage1-graded-891-plan.json), its graded execution contract and its 32 address-form choices. The default continues to use separate bank/sink pairs.

| Plan settings, 16 rounds × 256 items | Cycles | ALU | VALU | Arithmetic lanes | LOAD | STORE | FLOW | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Private sinks | 891 | 10,577 | 5,317 | 53,113 | 1,662 | 1,087 | 860 | 1,499 |
| Shared sink | 890 | 10,558 | 5,316 | 53,086 | 1,659 | 1,087 | 860 | 1,504 |

All 32 bank sites remain. The change saves 27 issued arithmetic lanes and three LOAD issues, including startup. Each tape passes the unmodified strict frozen grader and frame check. The saved 891 instruction list reproduces SHA-256 `40e3206c12698dfb3436196a87b761664612fad33b44b5ebd79ec71de4c9c0d3`. The 890 list has SHA-256 `c5a4bd48d19e24960bda241ac68c4b0024b775cb2040b0ccbe2e7c202563baed`.

| Matched justified greedy setting | Private sinks | Shared sink |
| --- | ---: | ---: |
| Plan | 891 | 890 |
| Stagger 8 | 932 | 892 |
| Stagger 10 | 891 | 890 |
| Groups in flight 24 | 891 | 890 |
| Pressure inflation 0.98 | 891 | 890 |
| FLOW key priority | 937 | 893 |
| ALU key priority | 941 | 935 |
| LOAD key priority | 938 | 890 |

Each of these 16 builds passes both-layout simulation and kernel-to-SSA dataflow. Temporal SSA equivalence independently proves the two plan-setting emissions produce the same output values and final memory outside index storage on both supported headers. The proof closes by normalization with zero Z3 queries.

## Memory footprint

The transform derives the common sink and each new bank from existing checked eight-word leases. At every selected source site it independently requires both windows to be available, including a later covering write before any observer can read the borrowed contents. The lease analysis checks the full physical width of accesses, including vector loads that can overread their nominal tree field. Each new bank is disjoint from every previous bank and sink. If sharing cannot allocate a new pair the compiler tries the original disjoint-pair allocator.

Every conditional scalar store retains both possible physical destinations. The memory dependency pass still orders potentially conflicting writes, reads and covering restores across sites. An unconditional write initializes each bank lane before its conditional overrides and full-vector reload. A sink is never used as a payload source. Sharing its pointer vector requires the same scalar base and word offset. The original data and control dependencies of the packet loads and predicates remain in force.

## Reproduction

Build the release extension for this checkout. The pin rebuilds both tapes from the two saved recipes, checks their digests and runs the strict grader.

```sh
uv run pytest -q -m ci_only tests/test_891_incumbent_pin.py
```

To retain the kernels and SSA, run the matched neighborhood from the 891 recipe. Supply its recorded address encoding explicitly to reproduce the two pins.

```sh
uv run python -m scripts.research.greedy_neighbourhood \
  --plan docs/studies/stage1-graded-891-plan.json --justified-only \
  --address-encoding aabbbbbbbbbbbbbbbbbbbbbbbbbbbbbb \
  --variant-set packet_grandchild_shared_sink=true --out "$OUT" --json "$OUT/results.json"
```

The neighborhood writes the selected kernel and SSA paths in its report. With the plan-setting scheduler JSONs, run the full comparison using `python -m verification.ssa_equivalence "$PRIVATE_SSA" "$SHARED_SSA" --temporal-memory --values-only`.
