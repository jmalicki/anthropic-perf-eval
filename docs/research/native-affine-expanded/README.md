# Expanded affine-select graph: a source-bound 882 floor

This study concerns the full compiler export `model.pb.gz` (SHA-256 of its
decoded protobuf `befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0`).
It has 124 added two-arm alternatives. The earlier 882 floor concerns a
different native graph: its workload and endpoint ownership do not carry over
without a source-level mapping. In this graph two mandatory arithmetic issues
are outside that drain ownership argument. The archived hint has makespan 883.

A source-bound first construction adds the unguarded row `60*M >= 52850`, hence
**M >= 881** for every assignment of the original variables and choices.
A further source-derived case argument below proves **M >= 882** on this
expanded graph, with all modes free. It
retains the source objective, domains, constraints, and complete 883 hint.
`expanded_floor.py` checks the graph structure and hint, reconstructs the row,
and matches the archived report and projection hashes. Its three startup
bounds below are recorded CP-SAT optimal results, not independently checkable
formal solver certificates. `--rerun-launch` re-solves those small models.

The accounting gives a 60-lane arithmetic calendar: ALU issues weigh 1 and
VALU issues weigh 8. Source inspection proves 52,637 lanes of compulsory
balanced core work, release at least zero and completion by makespan. It
includes 3,816 balanced complementary guard pairs; 456 unbalanced optional
arithmetic intervals are deliberately omitted, weakening the bound. Resource
capacity, signed guards and derived precedence are checked from the pinned
source, rather than assumed from variable numbers.

* **Head:** projected source models bound core service in the first 1, 2 and
  3 ticks by 8, 40 and 74 lanes, respectively. The projection retains resource
  and valid precedence rows and 507 Boolean OR and 399 Boolean linear rows; it
  omits all 124 exactly-one rows, so it is a relaxation. Each bound was solved
  optimally using OR-Tools 9.15.6755, one worker, seed 0, and a 2 deterministic
  unit budget. `launch.json` records the individual results.
* **Terminal:** for the last three ticks, source-derived store ownership bounds
  the owned core by 64 lanes. Two mandatory unowned issues (`c2169` VALU and
  `c2168` ALU) receive a conservative separate allowance of 9 lanes, giving
  73 in total. The horizon lower domain is 878, so head and terminal windows
  do not overlap. Removing those two references occurs only in the proof clone,
  after deriving bounds from the unmodified source.
* **Middle:** the remaining M−6 ticks have capacity at most 60 each. Thus
  `52637 <= 74 + 60*(M-6) + 73`, giving the displayed row. Head, terminal,
  and core claims have separate checks; none assumes the earlier graph's 882.

## Additional mode-aware row

`expanded_modes.py` reconstructs an optional, distinct valid inequality:

`60*M - 8*(sum of 447 specified source guards) >= 52850`.

It checks that each of 124 new FMA, 256 existing select-FMA and 67 shared SUB
issues is distinct, excluded from the counted core, and must execute in the
middle. Source-enforced producer rows partition the old FMA consumers among
the shared SUBs: selecting any old FMA activates its producer. At M <= 881
the row permits at most one of these 447 guards; consequently all old FMA
and SUB guards are false, and at most one new FMA can be true. This does not
exclude that one new FMA and does not establish equivalence to the old graph.
The stored guard indices and exact candidate digest are in
`combined-proof.json`. The matched run below used only the one-variable floor,
not this stronger row.

All new FMA arms imply a common optional setup VALU. It cannot simply be
charged as middle work: the source allows its issue as early as tick 2. The
separate conditional three-tick projection charges this setup and has recorded
optimal upper 82 (`setup-conditional-launch.json`), versus 74 for core alone.
With one new FMA and this setup, the optimistic accounting leaves two lanes
at M=881, so this argument does not rule it out. `setup_conditional.py`
reconstructs the projection; `--rerun` re-solves it.

## A separate 882 proof for this expanded source

The priced inequality first implies that at M <= 881 at most one of the 124
new alternatives is selected. The source has 124 disjoint old/new two-arm
choices. For each of two old setup groups, at least one of 62 old arms must
therefore be active; source implication clauses then activate a distinct
scalar-plus-vector setup pair. These two pairs contribute 18 additional lanes
outside the original core. Source guarded precedences prove that their vector
issues cannot enter the first three ticks and, by two distinct old-arm paths
per vector, cannot enter the last three. Their scalar issues have release at
least two, so together can add at most two lanes to the head allowance.
Two distinct old-arm paths likewise prove that each of the previously unowned
mandatory issues lies outside the last three ticks. The source checker verifies
every implication, interval, active guard and row in these paths.

At M=881, this gives required work 52655 versus head <=76, middle <=52500,
and terminal <=64, a total of 52640: a 15-lane contradiction. The argument
also excludes smaller M, so the unguarded row `M >= 882` is valid. The extra
18 lanes are conditional on the M <= 881 case; they are not used to claim a
stronger unconditional weighted-service inequality. `expanded_setup_recovery.py`
replays the prerequisite source and priced certificates, checks these paths,
and compares `setup-recovery.json`. Its `--export PATH` creates the source
plus exactly this one row, with decoded SHA-256
`2534e5916335e398bb9a5c4cd462ba976095d0d0e6fe132d2787b21d453b85d8`.
This proof is derived directly from the expanded source and does not rely on
the separate old-graph 882 certificate.

## Automatic activation accounting

`weighted_work_study.py` uses CP-SAT Lab to count unit ALU and VALU issues
directly from the source cumulative rows. The 40,396 issue rows give 22,109
unconditional lanes and 30,528 complementary lanes. A complementary pair pays
the smaller of its two signed activation costs. The remaining costs fund
binary clauses derived from original exactly-one and OR rows. Six checked
charges account for 18 additional compulsory lanes. Each charge subtracts
from both endpoint literal budgets, so several clauses can credit a setup up
to its source weight. The archived 883 hint activates exactly 52,655 lanes.

Source difference paths place 40,329 of those issue rows inside the full
calendar. The 67 omitted optional shared SUB rows leave the proved work
unchanged at 52,655 lanes. Dividing by the full 60-lane calendar gives 878.

The endpoint check uses producer activation covers to put the charged shared
setups before the final three cycles. It recomputes the prices over just the
balanced core and eligible extra work, leaving at most three extra scalar
lanes in the first three cycles. With the existing pinned core head and
tail bounds of 74 and 73, this certifies at least 52865 lanes of calendar
capacity, enough to recover the known 882 floor with every choice open.
The endpoint calculation uses the earlier head solver result through
`proof.json`. The work extraction, activation pricing and temporal checks
run without a solver.

Run the weighted check from the repository root.

```sh
PYTHONPATH=packages/cpsat_lab:docs/research/native-proof-strength \
  python docs/research/native-affine-expanded/weighted_work_study.py
```

## A structural 860 screen

Relative to this exact graph and weighted compulsory core, even a perfect
calendar at 860 supplies only `60*860 = 51600` lanes. At least
`52637-51600 = 1037` lanes of counted compulsory demand must be removed or
otherwise offset by extra effective capacity. With the **same** head and
terminal losses as above, the losses are `180-74=106` and `180-73=107`, so
at least `1037+106+107 = 1250` lanes must be offset. This is a diagnostic
for this accounting, not a universal bound on graph transformations: changed
release times, resources, endpoint losses, or compulsory work change it.
Moving work between ticks without reducing demand or increasing effective
capacity does not by itself satisfy the screen.

## Existing solver observations

The matched unrestricted source and one-row candidate used the same original
objective, complete 883 hint, choices and domains, OR-Tools 9.15.6755,
seed 0, one worker, and identical settings with 4 deterministic units each.
The source finished FEASIBLE at 883/880 (incumbent/bound), 4.001173 units,
10,632 branches; the candidate finished FEASIBLE at 883/881, 4.001278 units,
10,627 branches. Both returned the same assignment digest and zero offered
FMAs. Parameters and exact results are in `matched-floor-d4.json`; overshoot
is recorded. This demonstrates solver visibility of the supplied bound, not
an optimality proof or a wall-time speedup. `replay_match.py` reconstructs and reruns an arm when the shared solver slot
is available; `--include-control` also reruns the source control.

A third arm, using the same source, hint and settings with only `M >= 882`
appended, finished FEASIBLE at 883/882 after 4.001128 deterministic units,
with 10,618 branches and zero conflicts. It retained the identical 883
assignment digest, with zero offered FMAs. The source control above is reused,
not rerun; `matched-882-d4.json` records both sets of parameters and results.
This again demonstrates the solver reporting the supplied bound; the remaining
881/882 question is resolved by the source argument, while 882 versus 883 is
still open.

A further restricted arm uses that exact 882-row model plus one experimental
row requiring the sum of the 124 new offer guards to equal zero. All other
choices, scratch variables and clocks remain free. With the same 4-unit
parameters, it returned FEASIBLE at 883/882 after 4.002814 deterministic
units, with 8,820 branches, zero conflicts and 17,097 LP iterations. Its
source-bound model digest is
`64b9af49ba4326e933a4fb297ba2810a90fec790ece1121312b4fbeb688dae17`.
The archived solution replays against all constraints: relative to the
original 883 hint, 126 coordinates differ, while no resource issue changes
presence and no active issue moves. This is a restricted experimental
control; the added offer-disabling row is not a valid global cut and its
branch count is not a wall-time comparison. `offer_ablation.py` reconstructs
the exact model and checks the archived assignment; `--run` repeats this one
arm using the shared solver slot. See `offer-ablation.json` for the receipt.

A separate, non-interleaved 8-unit staged feasibility query at 881 returned
UNKNOWN after 8.001492 deterministic units, without a witness. Its different
settings and query digest are in `staged-floor-d8.json`; it is not a matched
comparison and does not rule out 881. No sub-883 assignment was observed.

## Reproduction

From the repository root, using the project environment with OR-Tools 9.15.6755:

```sh
export PYTHONPATH=.:packages/cpsat_lab:docs/research/native-proof-strength
python docs/research/native-affine-expanded/expanded_floor.py
python docs/research/native-affine-expanded/expanded_setup_recovery.py
python docs/research/native-affine-expanded/setup_conditional.py
python docs/research/native-affine-expanded/offer_ablation.py
```

These commands reconstruct the static checks and compare the archived receipts;
they do not re-solve the recorded CP-SAT optimizations. Append `--rerun-launch`
to the first or `--rerun` to the last to repeat their small solver runs.
`expanded_setup_recovery.py --export PATH` writes the 882 candidate;
`expanded_floor.py --export PATH` writes the 881 candidate without
overwriting an existing file. `replay_match.py` defaults to the 882 arm; `--floor 881` selects the earlier
arm. Both are full measured runs; reserve the machine's shared solver slot
before running either.

The [882-cycle vector capacity proof](h882-vector-envelope.md) derives a necessary change in physical instruction selection with all affine alternatives free. It includes targeted propagation measurements and a matched whole-model search.
