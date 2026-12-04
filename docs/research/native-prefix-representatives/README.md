# Compact optimistic startup service

The [exact native service row](../native-proof-strength/prefix_service.py) requires at least 691 compulsory arithmetic lanes in the first 14 ticks at H882, even granting all 64 lanes of store-owned drain credit and ignoring optional middle work. The verified 883 hint has 638 prefix lanes.

A balanced shift group contributes either one eight-lane VALU issue or eight one-lane ALU issues. For each group, the extractor intersects the original proved lower-bound predecessors of all nine potential issue clocks. It accepts an edge only if the source row is unconditional or enforced by the issue's own original presence. In the native model all 241 prefix-eligible groups have the same structural representative. The eight ALU clocks each follow the group's scratch first-write clock unconditionally. The VALU clock equals that clock under the negative shift literal. The checker verifies those source inequalities before selecting the representative.

If any active issue is in the first 14 ticks, its representative is also there. The group's real prefix contribution is therefore bounded above by eight times the representative's early indicator. A group with no certified representative keeps its exact counted events. The compact service uses this upper estimate only on the positive side of the required service floor. It preserves every legal schedule and can admit some clock assignments excluded by exact startup accounting. The existing certified upper bound on the exact three-tick prefix remains unchanged.

## First-write counterexample and actual-earliest replacement

The first-write clock is a lower bound, so it can be earlier than the active writes. The [replayed counterexample](counterexample-receipt.json) moves seven of these auxiliary clocks to tick 13 and extends their scratch live lengths. The complete modified assignment satisfies the original constraints and all added constraints at 883. Original mode decisions and actual issue clocks stay fixed. The exact counter stays at 638, but the first-write estimate increases to 694. This does not supply a schedule at H882. It shows that the original startup issue calendar can meet the compact estimate's requirement through auxiliary changes alone.

The stronger compact form defines the maximum of the eight negated ALU clocks, then tests that actual first ALU issue when shifted or the actual VALU issue when unshifted. It still grants eight lanes if any active lane is early. It can overcount only a shifted group with physical issues on both sides of the prefix boundary. There are zero such groups on the 883 hint, and the seven auxiliary changes leave its estimate at 638.

The one-lane probe examines 71 groups whose source windows allow early issues but whose eight actual ALU clocks are all at or beyond tick 14 in the 883 hint. Each of the 568 lanes has a source precedence from a fixed active issue clock that rules out moving just that lane into the prefix. This excludes a one-lane straddle with all other actual issue clocks and the modes held fixed. Coordinated changes to physical clocks can still create straddles.

| Added to the same unrestricted optimizer | Exact service | First-write estimate | Actual-earliest estimate |
| --- | ---: | ---: | ---: |
| Variables | 5,177 | 1,080 | 1,322 |
| Rows | 12,523 | 2,160 | 2,884 |
| Prefix work at the unchanged 883 hint | 638 | 638 | 638 |
| Prefix work after the seven auxiliary changes | 638 | 694 | 638 |

Both compact forms replace all 2,169 potentially early guarded intervals in the 241 shift groups, and retain exact counts for other issues. The actual-earliest estimate still falls 53 lanes short of the H882 requirement when the original startup clocks stay fixed. Complete replay of both extended original hints verified every constraint at makespan 883 without a solve. [First-write construction](compact-receipt.json) · [Actual-earliest construction](earliest-receipt.json)

## Exact direct counting

A smaller exact formulation avoids a separate clock Boolean for each optional issue. Its single indicator implies presence and `clock < 14`. Conversely, an active original presence with the indicator false implies `clock >= 14`. These three rows define an exact conjunction and leave the inactive clock free. Mandatory issue indicators use only the two clock bounds. This encoding adds 3,008 variables and 8,185 rows, preserving the exact early lane count for any assignment, including actual partial straddles. The complete 883 hint also replays in this variant. Call `make_compact(..., form="direct", ports=counts)` with an initially empty dictionary to populate exact per-engine `(indicator, issue multiplicity)` lists. Their sums reuse the same indicators and add no rows. [Exact direct construction](direct-receipt.json)

## Matched H882 root propagation

The actual-earliest counter reduced deterministic work from **0.652957 to 0.301037** units at the root, a 53.9% reduction. Both profiles stopped before branching without deciding H882. They reported identical domains for all **16,102** shared variables projected by the test, including 12,027 issue clocks, 3,816 shift choices, 256 FMA select choices, makespan, exact three-tick work and drain credit. Equal reported marginals do not prove equivalence of the relaxed service rows. [Matched root receipt](root-receipt.json)

## Reproduce

Use the original native protobuf and the matching exact service export. The compactor verifies both archive hashes, recovers the archived startup-model hash, and checks the old prefix is used in the guarded service floor with coefficient +1 before relinking it. The source's objective, choices, clock constraints and hints are preserved.

```sh
study=docs/research/native-prefix-representatives
source=docs/research/native-proof-strength/native-control.pb.gz
export PYTHONPATH=packages/cpsat_lab:.
python "$study/check.py"
python "$study/census.py" "$source"
python "$study/counterexample.py" "$source" exact-service.pb
python "$study/compact_service.py" "$source" exact-service.pb --form earliest --write-model compact-service.pb
python "$study/compact_service.py" "$source" exact-service.pb --form direct --write-model direct-service.pb
python "$study/compare.py" "$source" exact-service.pb --budget 4
```

The small test covers both shift polarities, rejects a predecessor justified only by the opposite arm, and checks each possible number of early shifted lanes including all partial straddles. The comparison probes shared original clocks, mode choices, drain credit, and three-tick exact work under the same H882 cap. It does not equate the exact P14 count with its optimistic replacement.

## Exact-over-exact and vector service

The direct exact counter and the original exact counter preserve the same schedules on the shared source variables. Given original clocks and mode choices, their prefix indicators and sums are fixed by the same predicates. An optional issue counts exactly when its original signed presence is active and its clock is early. Neither encoding constrains the original clock when the issue is absent. Every original assignment admitted by one counter therefore extends to the other with the same prefix count and identical guarded service requirement.

The direct root comparison aligns the two exact P14 names and includes that domain in the projection. The [vector comparator](compare_vector.py) constructs the original vector service through its archived certificate. It checks that every one of its 400 VALU event keys and multiplicities matches the direct port map before copying the guarded transfer inequality. All nonprefix variable references are checked unchanged. Both full 883 hints replay through both encodings.

```sh
python "$study/compare.py" "$source" exact-service.pb --form direct --budget 4
python "$study/compare_vector.py" "$source" exact-service.pb --budget 16
```

The exact-over-exact H882 root comparison reported identical domains for all **16,103** projected variables. This includes the exact P14 domain [691, 5807] and the unchanged source clocks and mode choices. Deterministic work was **0.652957 → 0.651556**, a 0.21% reduction, with zero branches in either root-only query. The earlier 53.9% reduction measured the actual-earliest relaxation. [Matched exact root receipt](exact-root-receipt.json)

Run the comparisons under the solver slot. The vector comparator uses the full unrestricted objective, one worker and seed zero.

Both unrestricted vector-service solves returned the 883-cycle incumbent and lower bound 882. The original exact counter consumed **16.002519** deterministic units, with 14,651 branches and zero conflicts. The direct exact counter consumed **16.001360**, with 14,654 branches and zero conflicts. The smaller model preserves the certified vector service but showed no proof or scheduling gain at the matched 16-unit budget. The research scripts are opt-in and leave compiler defaults unchanged. [Matched vector-service receipt](exact-vector-receipt.json)
