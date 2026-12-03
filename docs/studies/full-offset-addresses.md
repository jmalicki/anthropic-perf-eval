# Full precomputed offsets for three-bit packet addresses

The graded 883 plan builds each R14 packet address from three path bits. Its final vector multiply-add chooses between two neighboring records after three vector selects have computed the earlier base. An opt-in address form, `d`, instead shares all eight exact pointer biases between groups and selects among them with seven FLOW operations. The oldest path bit feeds four independent selects, the middle bit feeds two and the newest bit chooses the final pointer. The pointer has the same SSA destination and every downstream load and carry reads its original mathematical value. Symbolic base and stride cover both header layouts and modular overflow.

| Round and group cohort | Cycles | Arithmetic lanes | LOAD | FLOW | Scratch |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native 883 control | 883 | 52,655 | 1,655 | 861 | 1,224 |
| R3, groups 0–1 | 887 | 52,659 | 1,658 | 870 | 1,221 |
| R3, groups 0–3 | 894 | 52,643 | 1,658 | 878 | 1,245 |
| R3, groups 2–6 | 898 | 52,651 | 1,656 | 882 | 1,239 |
| R3, groups 2–9 | 908 | 52,627 | 1,656 | 894 | 1,232 |
| R14, all original forms re-expressed | 883 | 52,655 | 1,655 | 861 | 1,224 |
| R14, groups 2–6 | 896 | 52,651 | 1,657 | 881 | 1,304 |
| R14, groups 2–9 | 910 | 52,627 | 1,657 | 893 | 1,317 |
| R14, groups 0–15 | 943 | 52,563 | 1,657 | 925 | 1,358 |

For the ordinary R14 cohort, the complete five-group graph saves four arithmetic lanes after setup. Each additional converted group saves eight lanes and adds four FLOW operations. The 16-group graph saves 92 lanes but its 925 FLOW issues alone take at least 925 cycles. A single group can therefore appear attractive when the four new shared vectors and competing issue ports are omitted. R3 groups zero and one use a different original form, which changes their marginal costs.

The original pin reproduced its archived file digest. Re-expressing R14 yields a distinct 883 instruction image with the same engine counts. The five-group R14 candidate also passed the upstream strict frozen suite. All table rows passed the compiler dataflow check and full-sized simulator sample checks on both headers. The choice also works at R3, including the address carried onward to R5.

The native emitter constructs missing scalar biases and broadcasts once per value. The window CP-SAT producer exposes the seven-FLOW alternative when it can name every already-paid offset as an input or an operation in the cut. This avoids assuming that externally unbuilt offsets are free. The whole-kernel deadline search exposes the same option when all eight offsets have actual direct producers. On the five-group R14 candidate, the projected full-graph solver admitted the full-offset form at the two remaining R3 sites (SSA 2206 and 2223). With the original consumer deadlines and a two-unit deterministic budget, the solver returned OPTIMAL for its VALU objective at 439 and retained form a at both sites.

## Replay

With the release extension installed, run from the repository root.

    python -m scripts.research.full_offset_addresses /tmp/full-offset-control --round 3
    python -m scripts.research.full_offset_addresses /tmp/full-offset-r14 --round 14 --first-group 2 --count 5
    python -m verification.address_form_templates

The replay writes the full machine tape and placed SSA, verifies them and reports the SHA-256 of the tape file. The 883 source file digest is `d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213`. The re-expressed R14 control is `2dbad85f33a513cd94ac2d06b6fb199bcbc49279ac63fa6a9eacc8f7baf3bea0`; the five-group R14 candidate is `369bfa04c729f81ef23b29039318a9ee42b2477a6a2d8ce86fae362558bd4cbf`.
