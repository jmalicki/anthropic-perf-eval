# Native four-tick drain

**Every solution of the fixed native model at cutoff 882 must issue at least one of 32 final stores at tick 881.** The program checks this consequence against the complete source model, with all store identities and all instruction choices available. It also rules out the previously open branch in which all stores finish by tick 880. The full 882-cycle feasibility question remains open. [Three-tick source proof](../native-proof-strength/README.md)

## Four ticks

The source has 52,655 compulsory arithmetic lanes. Its first three ticks can issue at most 84. The next 875 ticks can issue at most 52,500. Consequently at least 71 arithmetic lanes must issue in ticks 878–881.

The compiler graph has 904 potentially eligible compulsory issue intervals. For eight broadcast clocks, assigning tick 878 or later forces 512 weighted issues into windows of capacity 136 or 204. All 896 remaining intervals have positive delay along source precedence paths to a unique mandatory store. For an optional interval the path may start with an edge enforced by the same Boolean literal as the interval. For each possible store tick the checker counts the associated intervals that can precede the store. It takes the maximum credit over the two alternatives of each balanced instruction choice. Counting an interval multiple times across hypothetical store ticks relaxes the bound.

| Store tick | Maximum arithmetic lanes credited to one store | Eligible owners |
|---|---:|---:|
| 879 | 8 | 32 |
| 880 | 24 | 32 |
| 881 | 32 | 32 |

If none of these owners issues at 881, at most two stores at each earlier tick can contribute, covering at most 64 lanes. This contradicts the 71 required. More generally, if `n(t)` counts the eligible stores at tick `t`, the integer inequality is `n(879) + 3 n(880) + 4 n(881) ≥ 9`. Its coefficients are the checked credits divided by eight. The program can emit the disjunction or the full inequality into a copy of the original source with the cutoff enforced. [Source-bound certificate](width4.json)

A separate reverse-time projection uses the five engine capacities and guarded scheduling precedences to maximize suffix arithmetic. In four ticks it found a projected assignment with 113 lanes and an upper bound of 148 after 2.061 deterministic units. The previously proved three-tick cap plus one full tick already gives 124. The reverse projection supplies a diagnostic of the relaxation and is unnecessary for the store proof. [Projection receipt](reverse4.json)

## Reproduction

Run these commands from the project root in the solver slot. Set `scratch` to a new task-owned directory. Both generators read the uncompressed model bytes once. The launch and drain calculations share this snapshot.

```sh
export PYTHONPATH=.
src=docs/research/native-proof-strength/native-control.pb.gz
study=docs/research/native-suffix-projection
uv run python "$study/owners.py" "$src" --width 4 --write-model "$scratch/owner4.pb" > "$scratch/width4.json"
uv run python "$study/full.py" "$scratch/owner4.pb" "$scratch/width4.json"
uv run python "$study/study.py" "$src" --width 4 --budget 2
```

Add `--credit-row` to the first command to emit the full weighted inequality. Supplying a different width recomputes all owner paths, conditional exclusions, store coefficients and demand. The checker rejects unsupported cases when a necessary ownership or exclusion argument fails.
