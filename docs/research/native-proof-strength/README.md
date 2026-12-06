# Native 883 fixed-model proof strength

The [reduced compiler choice-clock calibration](../reduced-choice-clock/README.md) measures the same source-implied clock projection family on a separately proved small prefix model; it found no proof-effort benefit there.

**The optimum of this exported native model is either 882 or 883 cycles.** Its source run scheduled 883 with a lower bound of 880. The source model keeps its existing instruction choices, scratch cumulative, precedences and engine capacities. The checks here prove that makespans of 880 and 881 cannot fit its arithmetic work. The 882 cutoff remains open.

The archived model came from the control arm of the factored shallow-address study using the reserve 883 recipe. It has 71,133 variables, 345,127 constraints and an uncompressed SHA-256 of `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. The separate 880-cycle physical compiler tape uses a different graph and remains a valid full-size incumbent. [Native control](https://github.com/jmalicki/anthropic-perf-eval/pull/512) · [Physical 880](https://github.com/jmalicki/anthropic-perf-eval/pull/506)

A pair of unconditional resource constraints now exposes the 882 lower bound directly on the original optimization variables. At the same 16-deterministic-unit budget, the source returned 883 with a lower bound of 880, and the two-row model returned 883 with a lower bound of 882. At 882 the incumbent must change its instruction mix, because every 882-cycle solution requires at least 905 vector-to-scalar shifts and the incumbent uses 904. [Derivation and matched full-model measurements](global-service.md)

The same conservation argument raises the reported bound from 878 to 882 on a separately emitted 16-round reserve variant. The three-round control already has a stronger lower bound than these short windows can certify. [Transfer checker and matched measurements](transfer-service.md)

The total shift count also connects decisions at opposite ends of this schedule. In an 882-cycle root probe with the same four terminal stores as the reference, missing one vector opportunity at startup can spend the last available slot. Accounting for that vacancy fixes eight named terminal instruction modes before branching. Separate queries leave every store date and mode free to test whether the stronger deductions help decide the zero-slack case. [Native choices, proof and paired probes](saturated-drain.md)

The drain capacity also admits a bound before any store owner is selected. Five linear constraints count the terminal instructions that remain in vector mode. With 905 shifts and zero optional vectors at 882 cycles, four distinct owners need their short-path vector and at least two need all three vectors. [Free-owner projection and matched native probes](terminal-owner-prices.md)

A third original-variable constraint couples scalar and vector service across the entire schedule. It proves that at 882 cycles the shift count plus optional vector choices is at most 919. The derivation uses positive precedence paths inside each possible final store and a four-tick startup bound. A separate scalar-only row caps the shift count at 915 regardless of optional vector choices. [All-horizon inequality and full-model decision](priced-service.md)

At 882 cycles, the first mandatory LOAD must issue by tick 2. Selecting at least four optional vectors forces it to tick 0. Two source-derived constraints expose this connection to CP-SAT on the original clock and mode variables. [Weighted downstream work and five-tick startup proof](load-startup.md)

Binding the original vector service floor forces the first mandatory LOAD to tick zero across the original makespan domain. [Conditional launch service and matched roots](conditional-launch.md)

A model-wide [optional ALU window census and objective comparison](optional-windows.md) checks which hidden timing implications survive unconditional source paths and whether exposing them helps close the last cycle.

On the five-round batch-32 export, 32 mandatory LOAD issues share an interior window. A single source-derived capacity row exposes the known 79-cycle lower bound to the unrestricted optimizer. [LOAD window certificate and matched objective comparison](mandatory-issue-window.md)

## What the model already implies

The extractor finds 52,655 compulsory arithmetic lanes directly in the cumulatives. It counts mandatory unit issues and 3,816 Boolean switches with identical weighted demand on both sides. One vector issue costs eight lanes and one scalar issue costs one. The 39,944 potential arithmetic intervals keep their original presences. Unbalanced switches can add work and make no contribution to this lower bound.

Start bounds follow from unguarded differences and maxima. For a clock with incoming differences guarded by a literal and its complement, the weaker of the two arm-specific lower bounds holds in every assignment. The same rule on negated clocks gives upper bounds. For the 882 cutoff, ordinary closure changes 54,491 variable domains. Complementary guards tighten a further 6,336, including 6,208 scalar-lane clocks. For example, the hull of `alu_c4493_0` changes from [72,11901] to [72,756] and then to [73,756]. The makespan hull remains [880,882]. These are changes to the input domains before CP-SAT presolve.

At 880 the first tick can issue at most eight compulsory arithmetic lanes. All 39,944 potential core intervals already end before the final tick. An issue running on the penultimate tick requires a specific mandatory store on the last tick. At most two stores can run then and each owns at most eight lanes of penultimate work. This gives an upper bound of `8 + 877 × 60 + 16 = 52,644`, **11 lanes short**.

The 881 certificate uses the first three and last three ticks.

* The launch projection retains threshold literals for the exact issue clocks, their necessary guarded predecessor implications, complementary presences and the five engine capacities. Every source schedule maps to a projection assignment. One-worker maximization proves prefix upper bounds of 8, 40 and 84, using each preceding bound as a redundant row. The three-tick projection has 693 variables and solved to optimality in 0.070 deterministic units.
* The drain checker initially finds 868 potential intervals. Placing any of four unowned broadcast clocks in the drain would force 512 weighted issue units into a two-tick window with capacity 136. The weight vector charges one for ALU and eight each for VALU and FLOW. Of the 864 remaining intervals, every one has a checked positive-lag path to a mandatory store. An owner on tick 879 permits at most eight arithmetic lanes in the drain. An owner on tick 880 permits at most 24. Two stores per tick give an upper bound of 64 across the last three ticks.
* The middle 875 ticks can issue at most 52,500 lanes. The full available work is **84 + 52,500 + 64 = 52,648**, seven short of the required 52,655. A makespan cap includes every shorter schedule.

At 882 the corresponding allowance is 52,708, leaving **53 lanes**. Widening the launch projection to four and five ticks gives exact projected maxima of 144 and 204. Those additional ticks each contribute the full 60 lanes, leaving the same slack. Feasibility of the projected endpoint windows does not establish feasibility of the full model.

## Matched cutoff searches

Each run starts from the same original proto and adds a makespan cap of 882. All four used one worker, seed zero, linearization level two, probing level two, and a budget of 16 deterministic units. All returned UNKNOWN without a schedule. The original 883 hint is outside this cutoff.

| Added information | Reported bound | Deterministic units | Branches | Conflicts | Integer propagations | LP iterations |
|---|---:|---:|---:|---:|---:|---:|
| Control | 880 | 16.002465 | 9,530 | 5 | 6,053,180 | 42,359 |
| Equivalent tighter clock domains | 880 | 16.003265 | 9,530 | 5 | 6,053,180 | 42,363 |
| Certified lower bound 881 | 881 | 16.002924 | 9,484 | 6 | 7,291,812 | 41,912 |
| Certified lower bound 882 | 882 | 16.002211 | 9,195 | 7 | 8,161,806 | 37,435 |

The measured weakness is the missing deduction between launch capacity, conditional issue work, and the stores required by the latest arithmetic. It survives substantial clock-domain tightening. Supplying the two independently proved lower bounds makes them visible to the full solver. That run still does not find an 882 schedule. The increase in integer propagations with fewer branches illustrates why a propagation count alone cannot establish the cost or strength of propagation. The separate channeling audit removed rows already eliminated by presolve. [Channeling audit](https://github.com/jmalicki/anthropic-perf-eval/pull/520)

## Replay

Run from the project root using the solver slot for `study.py` and `prefix.py`. The driver reads the model once and passes those immutable, uncompressed bytes to each proof helper and the cutoff solver. It checks the SHA-256 reported by each helper, including each prefix width, before combining results or applying the bound. The endpoint and drain checkers use direct finite-domain and resource arguments. The prefix solver is bounded by three deterministic units per projected width.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=. uv run python "$study/endpoint.py" "$study/native-control.pb.gz" --horizon 880
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --horizon 881 --width 3
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --horizon 882 --width 5
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve control
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve domains
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve endpoint
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve combined
```

The certified solve arms recompute the capacity argument before inserting the implied lower bound. The tools check their expected native interval, capacity and guard structure and report unsupported inputs. The study changes no production defaults.

## Expressing the endpoint proof in the unrestricted optimizer

We left the original minimization objective, all instruction choices and the 883-cycle hint in the model. The added variables record whether a particular mandatory store occupies a particular tick. Each equivalence defines the new Boolean uniquely from an original clock. Actual store capacity bounds their total at each tick even in schedules longer than the horizon used to derive the cut.

For a horizon `h`, the prefix certificate bounds compulsory arithmetic in the first three ticks by 84 lanes. The middle has `60 × (h − 6)` lanes. The drain checker supplies an upper bound on the final three ticks of compulsory arithmetic for each possible issue time of each store owner. It derives these coefficients from precedence paths in the original model and includes the original alternatives. The sum of the coefficients for the occupied store ticks is the drain credit. At each tick at most two stores issue, so selecting the two largest coefficients at each tick gives a valid upper bound of 64 on this auxiliary variable. Store credit bounds the compulsory drain work only under its horizon condition.

The same certificate identifies 128 optional vector issues that must use eight lanes in the middle if selected. They are outside the 52,655 lanes already charged to mandatory intervals and balanced alternatives. Let `E` count the selected issues in that subset. Every schedule of length at most `h` must satisfy

```text
drain_credit >= 52655 + 8 × E − 84 − 60 × (h − 6).
```

The driver enforces this row only when `makespan <= h`. At 881 cycles it requires at least 71 lanes from a drain with credit at most 64. At 882 it requires at least `11 + 8 × E` and links store timing to which optional encodings can be used. The default horizons are one and two below the hinted makespan. The proof is recomputed for each horizon from the input model. The strengthener adds 96 distinct store-event Booleans across both horizons. Schedules outside those horizons still extend uniquely to the new definitions.

| Full optimization, 16 deterministic units per arm | Incumbent | Solver lower bound | Branches | Conflicts | Deterministic time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 883 | 880 | 20,200 | 0 | 16.000393 |
| With guarded credit rows | 883 | 882 | 15,311 | 0 | 16.002302 |

Both runs returned `FEASIBLE`. These rows let the full optimizer recover the independently known bound of 882. A feasible 882 assignment or a proof ruling it out would settle the remaining cycle. Building the cuts also runs the three prefix projections at each horizon, using 0.071217 deterministic solver units per horizon in this experiment. [Paired receipt](optimizer-receipt.json)

```sh
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S --who store-credit --minutes 12 \
  --purpose 'Compare guarded store credit on the original makespan objective' -- \
  python docs/research/native-proof-strength/optimizer.py docs/research/native-proof-strength/native-control.pb.gz
```

The [engine-count study](../native-resource-mix/README.md) identifies a remaining obstacle. The hint's encoding mix fits all five engines' individual scheduling windows even at the independently excluded 881 cutoff. The [suffix study](../native-suffix-projection/README.md) proves a final store is necessary at 882, but a translated assignment satisfies every row of the tested suffix-only projections through width 32. The [coordinate experiment](../native-clock-coordinates/README.md) measures the effect of a bijective change of clock coordinates on the same export.

## Explicit prefix workload

The store-credit row can use the number of **core** lanes that actually issue in the first three clocks. The formulation reifies `clock < 3` and conjoins it with the interval's original presence literal when present. It counts mandatory arithmetic and both arms of balanced selectors. Optional, unbalanced intervals remain separate and are charged only when their active windows lie wholly in the middle. A release from the original unrestricted model can rule an interval out of the prefix. Deadlines and the 84-lane upper bound from the capped proof are used only under the makespan guard.

Under `makespan <= H`, let P be the counted prefix, D the weighted credit of the actual endpoint store placements, and O the charged optional middle work. Core drain work is at most D. The middle can hold at most `60(H − 6)` lanes, giving `P + D − O >= 52655 − 60(H − 6)`. The right-hand side at H882 is 95. Store-only uses the weaker consequence obtained by granting P = 84. Both formulations use the same store events and optional charges. All new prefix definitions have an extension for every original assignment, including the 883-cycle incumbent. The inequalities using the capped proof are inactive at larger makespans.

An optional exact factored form uses a common divisor of all drain and optional weights. For a divisor g and residual R define `s = (-R) mod g` and `Q = floor((P + s) / g)`. The guarded row becomes `Q + D/g − O/g >= (R + s)/g`; a linear two-sided bound defines Q everywhere. The integer quotient preserves every assignment even when P is not divisible by g. The [small check](check_prefix_work.py) exhaustively tests prefix membership of either polarity, omitted optional work, an inactive horizon guard, and quotient arithmetic.

Run the paired comparison from the repository root. It checks the complete 883 hint with the newly defined variables fixed, then compares store-only to explicit prefix on the full choices at the same cutoff. Use `--uncut` for the additional matched unrestricted solve and `--factor` to test the quotient encoding.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/prefix_compare.py" "$study/native-control.pb.gz" --budget 4 --uncut
```

The live count adds 124 variables and 276 rows to the store-only formulation. Both complete fixed hints verified at 883. The search used one worker, seed zero, and four deterministic units per arm. The unrestricted store-only proto hash matches the prior optimizer study. [Complete paired receipt](prefix-work-receipt.json)

| Query | Formulation | Incumbent | Observed bound | Deterministic units | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Unrestricted | Store-only | 883 | 882 | 4.005473 | 8,276 | 0 |
| Unrestricted | Live prefix | 883 | 882 | 4.003341 | 8,506 | 0 |
| H882 cutoff | Store-only | — | 882 | 4.000873 | 8,898 | 4 |
| H882 cutoff | Live prefix | — | 882 | 4.000163 | 9,110 | 3 |

Both cutoff runs stopped with UNKNOWN. The stronger accounting neither improved the unrestricted incumbent nor settled the cutoff within the matched budget. The table measures the unscaled explicit-prefix model. The quotient form was checked exhaustively on the small arithmetic fixture.

## Bounding all optional vector issues

At a makespan of at most 882, at most six of the 256 FMA selects and 67 shared subtract issues can be active in total. This leaves a finite partition by the total number of those issues. The 883-cycle hint uses zero. The certificate retains every original choice in the unrestricted optimizer. [Source-bound receipt and newly charged guard IDs](choice-lags-h882.json)

The native compiler emits 1,280 unconditional and 128 guarded three-variable clock inequalities with a Boolean offset. For example, original row 238039 says that operation 1682 follows operation 1680 by at least one tick plus a Boolean operand. Eliminating that Boolean yields a minimum lag of one tick. When the Boolean is true, the minimum lag is two. The checker extracts these consequences directly from the coefficients, domains and guards. It also recognizes original rows requiring that an active producer have at least one selected consumer. Any upper bound that holds for the producer in every one of those consumer cases holds whenever the producer is active.

With these differences available to clock-bound propagation, all 256 optional vector selects and all 67 shared subtracts issue in the middle when active. The earlier proof charged 128 of these issues. If their active count is K, the middle must now accommodate eight extra lanes per issue. The three-tick launch and drain bounds allow 84 and 64 lanes respectively. The 876 middle ticks allow 52,560 lanes. These sum to 52,708 against 52,655 compulsory lanes, leaving 53 for optional work. Thus eight times K is at most 53, which gives K at most six. The computation uses the supplied horizon and charges only intervals whose conditional issue windows lie entirely inside the middle.

The optional output keeps the original objective. It appends the direct clock projections under their original conditions, the store-credit inequality with the enlarged set of middle charges, and the rounded budget under the exact makespan guard. The standalone finite-domain check enumerates signed offsets, positive and negative guards, one-sided and two-sided clock inequalities, and signed rounded budgets.

```sh
study=docs/research/native-proof-strength
python "$study/check_choice_lags.py"
python "$study/choice_lags.py" "$study/native-control.pb.gz" --horizon 882
```

Pass `--write-model` with a new file path to save the strengthened unrestricted proto.

The optional issues also admit an exact partition by shared producer. For each producer the source requires at least one selected consumer when the producer is active and zero selected consumers when it is inactive. The 67 consumer sets are disjoint and cover every charged select. Sixty-four groups each have one consumer. The other three each have 64 consumers. With at most six charged issues in total, at most three producers and at most five consumers can be active at 882. These deductions support an exhaustive split on the three shared producer bits, giving eight cases. When all three are off, all 192 of their consumers are off and at most three singleton consumers can issue. When all three are on, exactly one consumer per shared producer must issue and every singleton is off.

Use `--group-summary` to validate the partition and report source owner IDs. Combined with `--write-model`, it also inserts the two family limits under the makespan guard.

The matched unrestricted comparator is the live-prefix formulation from PR #530 at commit `20595241`. Both models retained the 883 assignment with its hint fixed. The candidate added 3,968 direct clock implications and two rounded budget rows across the two horizons. It also charged the larger set of optional issues in the existing store-credit rows. [Matched unrestricted and cutoff receipt](choice-compare-receipt.json)

| Query | Formulation or case | Incumbent | Observed bound | Deterministic units | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Unrestricted | Live prefix | 883 | 882 | 4.003341 | 8,506 | 0 |
| Unrestricted | Live prefix with choice lags and budgets | 883 | 882 | 4.004369 | 8,506 | 0 |
| H882 cutoff | K = 0 | — | 882 | 4.000161 | 8,704 | 0 |
| H882 cutoff | K > 0 | — | 882 | 4.000132 | 9,107 | 3 |

The unrestricted baseline reproduced its archived proto hash and solver measurements. The strengthened model reached the same incumbent and bound. Both cases of the exhaustive zero-versus-positive split returned UNKNOWN, so feasibility at 882 remains open. The eight shared-group patterns and the separate producer and consumer limits were derived after this experiment.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/choice_compare.py" "$study/native-control.pb.gz" --budget 4 --split
```

## Native constant choices in the startup window

At a makespan of at most 882, no more than **five** of the 323 optional vector issues can be active. At most two can be shared subtracts and at most four can be FMA selects. In particular, all three shared groups of size 64 cannot be active together. The complete 883 assignment verifies with the strengthened rows present in the unrestricted optimizer. [Source-bound cut and fixed-hint receipt](startup-choice-cut.json)

The previous startup projection exposed individual encoding bits without their joint choice rules. Its archived six-tick schedule with 149 idle core lanes sets all nine bits of the three ternary constant sites to zero. Native rows 235422, 235443 and 235483 each require exactly one bit at their site. Every bit of those rows is already assigned in the projected witness, so later issue placements cannot repair these violations. The earlier projection also admits verified 149-idle calendars through width eight. These assignments certify feasibility only for that projection. The unrestricted width-14 projection remained unresolved in the recorded trials. [Earlier projection witnesses and search receipts](prefix-idle-receipt.jsonl)

The strengthened projection copies 393 original Boolean linear rows and 256 Boolean clauses with their signed guards, sharing the same variables used for interval presence and guarded precedences. It also receives the clock lags with Boolean offsets. The maximum compulsory arithmetic work in the first three ticks falls from 84 to **74**. The maxima through the first four widths are 8, 40, 74 and 134. At widths five through eight, the three-unit search budgets yielded no additional clock-capacity loss beyond the 106 lanes already forced idle. [Width-by-width results](startup-widths.jsonl)

An independent encoding clips each source clock to the end of the startup window. An early issue retains its actual integer clock and engine interval. Source precedences into an early clock still hold with clipped predecessors, and an early optional interval retains its original presence guard. Exact clock positions also enforce the five per-tick issue capacities. This model uses the three original exactly-one rows and the original difference closure. It omits scratch, later engine capacity, the other Boolean rows and the extra clock-lag projections. Any complete source schedule still induces a clipped assignment. Requiring 75 compulsory lanes in three ticks made the independent projection infeasible in 1.313705 deterministic units. [Independent feasibility check](startup-clipped.json)

At 882, the launch credit of 74, middle capacity of 52,560 and drain credit of 64 leave 43 lanes after the 52,655 compulsory lanes. Each charged selector adds eight lanes wholly inside that same middle. Integer rounding gives a maximum count of five. The exact producer OR partition then gives the separate bounds on subtracts and selects. The optional emitted model relates actual prefix work and actual store placements to those charges under the makespan guard.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python "$study/startup_choices.py" "$study/native-control.pb.gz" --horizon 882 --width 8 --budget 3
python "$study/startup_clipped.py" "$study/native-control.pb.gz" --horizon 882 --width 3 --target 75 --budget 8
python "$study/startup_choice_cut.py" "$study/native-control.pb.gz" --horizon 882 --budget 3
python "$study/prefix_idle.py" "$study/native-control.pb.gz" --replay "$study/prefix-idle-receipt.jsonl"
```

The matched unrestricted comparison reproduced the archived choice-lag formulation from PR #533, including its original solver measurements and proto hash. The variant added four rows under the 882-cycle makespan guard. Both models returned FEASIBLE with incumbent 883, bound 882, 8,506 branches and zero conflicts. The baseline used 4.004369 deterministic units and the variant used 4.002109. This experiment narrows the possible mode counts at 882 while leaving that horizon unresolved. [Matched unrestricted receipt](startup-compare-receipt.json)

```sh
PYTHONPATH=packages/cpsat_lab:. python "$study/startup_compare.py" "$study/native-control.pb.gz" --budget 4
```

Holding the calendar and resource model fixed in the clipped check, removing its three exactly-one rows admits a projected assignment with at least 75 lanes. The feasibility query completed in 0.259897 deterministic units. [Three-row ablation](startup-clipped-ablation.json)

With five optional vector issues, at least 71 compulsory lanes must issue in the first three ticks even when the drain gives its maximum credit of 64. The 27 disjoint combinations of LOAD, FLOW and ALU at constant sites 28, 50 and 2167 all meet that threshold in the startup relaxation. Twenty-one have projected maximum 74. The six combinations with site 28 on ALU and site 50 on LOAD or FLOW have maximum 73. All 27 maxima were proved in 1.147663 deterministic units in total. The constant assignment alone therefore excludes no further case at five optional issues. [Per-case receipt](startup-signatures.jsonl)

```sh
python "$study/startup_signatures.py" "$study/native-control.pb.gz" --horizon 882 --width 3 --budget 1
python "$study/startup_clipped.py" "$study/native-control.pb.gz" --horizon 882 --width 3 --target 75 --without-choices --budget 3
```

The [middle vacancy and terminal-store study](middle-vacancies.md) combines the startup and drain proofs to derive a rounded store-count inequality and whole-middle ALU and VALU occupancy requirements.

## Which full native calendars coexist at 882

Two complete variable assignments at 882 satisfy every original row except the full ALU and VALU cumulatives. They satisfy the original FLOW calendar, FLOW no-overlap, STORE, LOAD and scratch cumulatives, all precedence and encoding constraints, and both endpoint arithmetic capacities. The projected model also retains the certified startup, drain and optional-mode inequalities. Scratch peaks at 1,469 of 1,535 in both assignments. Each assignment fails the original ALU and VALU capacities in the middle, so feasibility of the full native model remains open. [Archived assignments](joint-flow-witness.json.gz) · [Completion and row-replay receipts](joint-flow-receipt.json)

| Changed active issue clocks from the 883 hint | Completion deterministic units | ALU excess issue slots | VALU excess issue slots | Excess in weighted lanes |
| ---: | ---: | ---: | ---: | ---: |
| 177 | 0.000055 | 24 | 17 | 160 |
| 542 | 0.000420 | 14 | 6 | 62 |

The open projection keeps every original choice. During witness construction only, the two completions fix the original Boolean values and the proposed active issue clocks and leave the other variables free. The replay rechecks each full assignment against the open projection and all original constraint rows. The 542-clock assignment concentrates its arithmetic overloads at ticks 846–860; it has no vector vacancy anywhere in the middle. Its nine unused scalar slots occur at ticks 150, 853 and 878. [Per-engine occupancy](joint-flow-energy.json)

Both calendars keep the 883 hint's first 14 ticks, with 86 scalar issues and 69 vector issues for 638 compulsory lanes. The middle has 865 ticks with 51,900 weighted lanes of capacity. The source-certified last three ticks allow at most 64 compulsory lanes. Consequently every 882 calendar with that first-14 core tally must exceed middle arithmetic capacity by at least **53 weighted lanes**. The 542-clock assignment exceeds this floor by nine. In the incumbent mode mix alone, 5,273 total vector issues, a middle capacity of 5,190 and at most eight vector issues in the drain require at least 75 startup vector issues. [Fixed-startup accounting](joint-flow-energy.json)

The seed generator first fixes the source binary variables to the verified hint and extracts clock differences from the active linear and maximum rows. It assigns each engine's active intervals, ordered by incumbent tick and clock ID, cyclically to its issue lanes. If an original edge or selected lane-order edge has zero slack, advancing its successor one tick forces its predecessor to advance as well. Closing these implications from makespan while keeping FLOW, STORE and LOAD lane orders produces the 177 changes. A minimum cut keeping those same hard edges and charging one per broken arithmetic lane-order pair produces the 542 changes. Its cost of 25 measures those lane-order pairs; the actual resource overflows are counted separately from the resulting calendars.

These orders also explain why a larger departure from the incumbent can be necessary. In the extracted fixed-Boolean graph, three inclusion-minimal sets of resource orders have a tight path from a native lower bound to makespan 883. Preserving the VALU lane order alone gives lag 871 from clock `c1228`, whose minimum is 12. Preserving ALU and FLOW order gives lag 882 from `c120`, whose minimum is 1. Preserving ALU and LOAD order gives lag 882 from `c49`, also with minimum 1. These paths apply to the specified lane orders. Any original schedule can choose a different order or a different mode assignment. [Verified order paths and seed regeneration](joint-flow-order.json)

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python "$study/joint_flow_order.py" "$study/native-control.pb.gz" --verify-calendars "$study"
python "$study/joint_flow.py" "$study/native-control.pb.gz" --replay "$study/joint-flow-witness.json.gz"
python "$study/joint_flow.py" "$study/native-control.pb.gz" --keep-memory --calendar "$study/joint-flow-calendar-542.json" --budget 4
```

## Feeding the startup shortfall back into unrestricted search

A calendar at or below 882 has 865 middle ticks between startup ticks [0,14) and drain ticks [879,882). They provide 51,900 arithmetic lanes. Let `P` count actual compulsory arithmetic lanes in startup, `D` be the credit earned by mandatory endpoint stores, and `O` count extra selected arithmetic work whose source issue windows lie wholly inside this middle. The source requires 52,655 compulsory lanes, so every such schedule satisfies

```text
P + D >= 755 + O
```

Even granting the maximum 64 drain lanes and zero optional work requires `P >= 691`. The verified 883 incumbent and the two 882 projected calendars above have `P = 638`. Thus an 882-cycle solution must change startup enough to gain at least 53 core lanes. Moving the late ALU or VALU issues alone cannot suffice. This also quantifies a limitation of a search neighborhood that freezes the prefix.

The [emitter](prefix_service.py) computes the eligible prefix clocks using the original model's uncapped releases and original signed interval guards. It uses the existing digest-bound H882 guard and store credit. It checks middle membership again using the wider startup boundary. This certifies 128 optional eight-lane charges in this expression. The added inequality applies only under the makespan guard. The archived 883 hint extends to all new variables.

Counting startup adds 5,177 variables and 12,523 constraints. With four deterministic units, the matched unrestricted models both retained incumbent 883 and bound 882, with zero conflicts. The baseline explored 8,506 branches and the candidate 8,392. This measures one worker at seed zero. [Construction and paired solver receipt](prefix-service-receipt.json)

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who prefix-service --purpose 'test native startup service' \
  --minutes 12 -- python "$study/prefix_service.py" "$study/native-control.pb.gz" --budget 4
```

On the same unrestricted candidate, a separate 64-deterministic-unit run accepted the 883 incumbent with bound 882 at 3.712583 deterministic units. It finished FEASIBLE at 64.000861 units with 63,705 branches, 1,172 conflicts and 106,726 LP iterations. There was one incumbent callback and the only reported bound was 882. This run reached search and left the final cycle open. The 64-unit experiment used one arm and supplies no paired speed comparison. [Long-run receipt](prefix-service-64.json)

```sh
scratch=$(mktemp -d)
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who prefix-service-long --purpose 'full native objective' \
  --minutes 25 -- python "$study/prefix_service_long.py" "$study/native-control.pb.gz" "$scratch/proof64" --budget 64
```

The [expanded affine-select export](../native-affine-expanded/README.md) has a
separately source-bound 882 floor and mode-aware accounting. Its changed graph
and endpoint ownership mean the earlier restricted 882 floor cannot simply be
transferred to it.
