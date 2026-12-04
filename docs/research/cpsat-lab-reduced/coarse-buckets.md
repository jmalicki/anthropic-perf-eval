# Coarse issue buckets for the native five-round model

`coarse_issue_buckets.py` adds redundant resource rows to a native export while preserving the original constraints, encodings, scratch cumulative, objective and hint. For each supported unit interval it adds one Boolean for each intersecting bucket, including an uncapped overflow bucket. A selected bucket implies that the start lies in its range, and the sum of selectors equals the interval's presence literal (or one for a mandatory interval). A bucket's total demand is at most its width times the original cumulative capacity. These constraints follow from the original cumulative; conversely every original assignment extends by selecting the unique bucket containing each present interval. The construction supports one optional literal, a unit duration, a nonnegative start variable, positive constant demand and constant positive capacity. A cumulative that does not meet these conditions is left intact and receives no bucket rows.

On the archived five-round model, width 8 and cutoff 96 introduce 19,330 selectors and 52 capacity rows. The scratch cumulative is not supported and remains unchanged. The cutoff marks where coarse capacity rows end, not a makespan restriction: the overflow bucket covers all later start times. Tests extend the archived 97-cycle assignment to the bucket variables and check all added rows; a small exhaustive example covers mandatory and negated optional presences and overflow. The native assignment was independently replayed as described in the parent README.

Run the matched original and bucketed H=96 optimization controls and a fixed-assignment 97 witness check under solver slot S:

```sh
python scripts/build_slot.py run --slot S --who reduced-issue-bucket \
  --purpose 'small native H96 matched bucket proof' --minutes 5 -- \
  env PYTHONPATH=. python scripts/research/coarse_issue_buckets_bench.py
```

The two target arms keep the native objective and use the same archived 97 assignment as a hint. Each uses one worker, seed 0, interleaved randomized search, linearization/probing level 2, a two-unit deterministic budget, and a 600-second wall-clock backstop. The witness arm fixes only the original model variables to the archived assignment and asks the solver to extend the bucket variables. The comparison is scoped to this exported native model; a cutoff or incomplete search does not prove the optimum.

## H=96 measurement

The matched comparison returned `UNKNOWN` in both arms without a target witness. The control response contained a raw bound field of 79 and reported 1,172 branches at 2.540084 deterministic units; interleaved search exceeded the requested limit. The bucketed response contained a raw bound field of 0 and reported zero branches at 2.000737 units. Because both target statuses are UNKNOWN and no search log or callback establishes these fields as loaded bounds, treat their bounds as unavailable. Neither approached the 600-second backstop. The bucketed fixed-assignment witness completed `OPTIMAL` at 97 with zero branches in 0.00000001 deterministic units; this status applies to the fixed assignment, not the unrestricted model. Thus the bucket formulation preserves this concrete 97 assignment, but this run provides no tighter proof or optimum: the existing validated 97-cycle tape and model lower bound 79 leave the gap open. The 52 rows and their selector overhead did not show a useful proof benefit at this budget. [Compact receipt](coarse-buckets-receipt.json).
