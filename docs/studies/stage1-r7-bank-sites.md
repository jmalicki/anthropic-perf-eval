# Per-site R7 banking on the graded 895-cycle kernel

The full 32-bank plan remains fastest at **895 cycles**. Four non-prefix
covers each ran in **896 cycles**. Keeping group 9 in native scratch lowered
peak live scratch from 1,533 to 1,501 words. The full all-scratch control ran in
912 cycles. [Incumbent plan](stage1-graded-address-895-plan.json) ·
[Group 9 scratch plan](stage1-r7-mixed-896-plan.json) ·
[Measurement record](stage1-r7-bank-sites-results.json)

| R7 groups using scratch | Bank sites | Frozen cycles | Peak live words |
|---|---:|---:|---:|
| None | 32 | **895** | 1,533 |
| All | 0 | 912 | 1,318 |
| 6 | 31 | 896 | 1,525 |
| 9 | 31 | 896 | **1,501** |
| 8 | 31 | 896 | 1,533 |
| 7 | 31 | 896 | 1,533 |

The earlier bank-and-pointer refiner and the nine-round cold-root experiment
at `368d6aa3` both chose a cap in discovery order. The latter measured
552, 548, 544 and 606 cycles at 0, 8, 16 and 32 banks for that nine-round
shape. This experiment held the archived full kernel's access rows, packet
and pointer options, and greedy settings fixed. The full control reproduced
the archived instruction SHA-256 beginning `8afefcd8c859`.

## Selection model

Each of the 32 R7 outputs has two typed providers. The native scratch provider
owns 32 scalar copies and three selects. The bank provider owns 32 scalar
stores, three address selects and one vector reload. Data edges establish the
packet and predicate inputs and the output VReg. The original native matcher
checks the exclusive scratch cone and proves temporary ownership of the bank
and sink on both header layouts. Explicit selections are stored as
`packet_grandchild_bank_sites` round/group pairs and must apply in full. Each
site keeps its bank-pair assignment from full discovery order.

Stage 1 matches physical slots to their SSA producers and charges 72 shared
setup operations once per use set. It minimizes the pooled count projection
under 16 issue rows across four reference-calendar windows and seven
live-word constraints. The projection aligns each scratch readout to its
incumbent group reload and substitutes the private allocation intervals against
the incumbent liveness curve. The 1,536-word constraints screen this fixed
calendar. All four proposals projected 1,533 words. Rescheduling produced
peaks from 1,501 to 1,533 words. The proposal domain requires an early scratch site and a later bank site. CP-SAT reached
the scoped count objective of 889 and returned four ties with a limit of 0.08
deterministic seconds per solve. Further ties and covers with higher counts
remain open.

## Reproduce

```sh
sh scripts/build_scheduler_rs.sh --release
out=$(mktemp -d)
uv run python -m scripts.research.r7_bank_choices --out "$out" --strict
```

The driver saves the plans, SSA, executable kernels, strict harness logs and
results. It rebinds all 32 address recipes on each changed graph and checks
their actual lowering. It uses the native allocator, independent scratch and
memory edge lifting, machine-to-SSA replay and ordered SSA equivalence for both
header layouts.

The regular Stage 1 entry point can also select this provider family.

```sh
uv run python -m scripts.emission_structure refine --budget 0 \
  --provider-family r7-banks --provider-budget 4 \
  --seed-plan docs/studies/stage1-graded-address-895-plan.json \
  --out "$out/refined.json" --trace "$out/refine-trace.json"
```

To rebuild the lower-pressure mixed witness, pass its plan as `--seed-plan`
with `--budget 0` and `--save-kernel`. This reproduced the same 896-cycle tape.

## Diverse portfolio follow-up

The first four mixed proposals all used 31 banks. The follow-up reused those
covers and both controls as anchors. Each of three CP-SAT solves had a
0.08-deterministic-second budget, required a previously unmeasured bank count,
and required at least four differing sites from every anchor and earlier
proposal. CP-SAT chose the counts and group identities.

| Proposal objective | Bank sites | Projected peak STORE use | Frozen cycles | Peak live words |
|---|---:|---:|---:|---:|
| Pooled work, then private word-cycles | 28 | 68.6% | 898 | 1,509 |
| STORE slack, then pooled work | 4 | 12.0% | 910 | 1,402 |
| Pooled work under midpoint STORE target | 20 | 39.8% | 902 | 1,476 |

The work proposal kept the original reference-calendar screens. The other
two could explore beyond those screens. The 4-bank proposal projected 1,597
live words in the fixed calendar and allocated at 1,402 after rescheduling.
CP-SAT took its midpoint STORE target of 64.7% from the two preceding solves.
Every mode used its projected ranking to select a candidate for rebuild.
The experiment leaves untimed covers open.

The 895-cycle incumbent retained the fastest frozen time. The 20-bank and
4-bank proposals extend the measured cycle and scratch trade-off. The 28-bank
proposal has higher cycles and peak scratch than the earlier 31-bank group 9
witness. All three rebuilt kernels passed the strict frozen harness, exact
edge checks, and full graded frame equivalence against native scratch on
both layouts. The control tapes matched their archived instruction digests.
The reproduction command rebuilds and verifies both controls using the
current SSA and machine tapes.
[Portfolio measurements and measured frontier](stage1-r7-bank-portfolio-results.json)

```sh
uv run python -m scripts.research.r7_bank_choices --out "$out" --strict \
  --portfolio-from docs/studies/stage1-r7-bank-sites-results.json
```

For regular refine, add `--provider-portfolio-from` with the same record and
use `--provider-family r7-banks --provider-budget 3`.
