# Coarse cutoff hints for the packed 880-cycle relaxation

The packed literal-port 881-cycle tape from [#491](https://github.com/jmalicki/anthropic-perf-eval/pull/491) leaves a whole-horizon, 880-cycle projected synchronous-shift relaxation unresolved. Its 4-head/4-tail bucket model has a feasible coarse assignment; its 8-head/8-tail model previously reached six deterministic units without an assignment or infeasibility proof. Both models use the paired-header dependency graph, count interchangeable cutoffs and pool issue capacity within their middle bucket. A coarse assignment does not imply an executable 880-cycle schedule.

We tried using the coarse assignment to guide the finer model without excluding any fine-model assignments. The four-cycle model is solved first, then its counted thresholds are expanded to a consistent assignment of the individual cutoffs. At the boundaries present in both models, the selected cutoffs are counted back into the 8/8 model's equivalence classes. Only classes entirely at shared boundaries receive hints: 543 of 2,109 cutoff-count variables. These are CP-SAT solution hints, not constraints. The remaining fine counts and auxiliary variables receive no hint.

| Arm | Result | Fine branches | Coarse dtime | Fine dtime | Total dtime |
| --- | --- | ---: | ---: | ---: | ---: |
| 8/8 baseline | UNKNOWN | 208,644 | — | 6.000223 | 6.000223 |
| 4/4 to 8/8 hints | UNKNOWN | 211,401 | 0.132561 | 5.867652 | 6.000212 |

The coarse solve used 10,463 branches and returned `OPTIMAL` for this satisfaction model. The two fine runs reached the deterministic budget without a feasible assignment or infeasibility proof. Both arms had a configured total of six deterministic units, with the coarse consumption subtracted from the guided fine budget; actual consumed work slightly exceeded the configured limit. This one seed and one partial-hint strategy show no improvement in the verdict and do not exclude useful guidance with other seeds or refinements. Branch counts are search diagnostics, not speedups.

The tape file's SHA-256 was `1db9331b7fc2e0481522789d8c7c80c77e916ff64f2bc646cf8512b441f27f23`; its `tape_key` was `b69430af16c2f24b1bfc1006dce80881660899032e68bbfc639ba208f68c4ed1`. The projected graph had 18,372 coissue groups. The 4/4 model had 530 counted cutoff variables and 1,258 constraints; the 8/8 model had 2,109 counts and 7,424 constraints. Both are fixed-tape relaxations over both header layouts, with whole-horizon movement and projected synchronous VALU shifts.

## Reproduce

Reconstruct the early-header packed 881 tape as described in [#469](https://github.com/jmalicki/anthropic-perf-eval/pull/469), then run `python -m scripts.research.constant_splat_calendar SOURCE.json --mode literal-ports --out PACKED.json --report receipt.json` as in the [#491 recipe](literal-ports-881.md). The result has ordered instruction digest `490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb`; verify the input hashes above when using the exact archived file. Prepare the models under an `any-build` slot, then run the paired searches under slot `S`. The prepare step builds the dual-header graph and writes compact temporary protobufs and trusted local pickle metadata. The solver step uses OR-Tools 9.15.6755, one worker, seed 1, the default search settings, a 300-second wall backstop per solve, and deterministic budgets of 6 for the baseline and 0.5 for the coarse stage; the guided fine budget is 6 minus actual coarse consumption. If a wall backstop fires, report the actual deterministic work and the run as incomplete.

```sh
uv run python scripts/build_slot.py run --slot any-build --who bucket-hint-prep \
  --purpose 'Prepare coarse and fine bucket models' --minutes 8 -- \
  uv run python -m scripts.research.bucket_hint_prepare PACKED.json /tmp/bucket-hints
uv run python scripts/build_slot.py run --slot S --who bucket-hint-search \
  --purpose 'Compare baseline and guided bucket searches' --minutes 8 -- \
  uv run python -m scripts.research.bucket_hint_solve /tmp/bucket-hints
```

The prepared `model-4.pb` SHA-256 was `ac7a2c15b28ca98ed1f587d3c99434321ac3fcbc8265441d669cfa02943a37aa`; `model-8.pb` was `ac53f4b270aae1ca059a470b3eac884e32aec3efe03eb0dc46e8d23b809f4a0c`. Rebuilding both models on current main reproduced these bytes; the published solver runner reproduced the table exactly.

The solver writes `result.json` with the status, branch counts, stopping reason and deterministic work for each arm. The pickle files are intermediate local artifacts; only load files produced by the prepare step.
