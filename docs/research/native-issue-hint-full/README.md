# Automatic issue-calendar transfer to the full native model

On the full height-10, batch-256, 16-round affine-offer model, the ordinary native solver returned 883 cycles with a reported lower bound of 880 in both arms. The automatic issue-calendar phase exhausted its share before finding a proposed calendar. The final unrestricted solver retained the ordinary complete 883 hint and returned the same physical tape as the direct run. [Native issue-calendar implementation](https://github.com/jmalicki/anthropic-perf-eval/pull/653)

| Ordinary native entry point | Calendar status | Calendar dtime | Completion dtime | Final dtime | Total dtime | Status | Makespan / solver bound |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| Direct | — | — | — | 4.001474 | 4.001474 | FEASIBLE | 883 / 880 |
| Automatic issue hint | UNKNOWN | 1.500955 | — | 2.501275 | 4.002230 | FEASIBLE | 883 / 880 |

Both runs used native OR-Tools 9.15.9999 at compiler commit `26031325`, one worker, seed 0, and a requested budget of four deterministic units per arm. The ordinary final solver used randomized interleaved search, linearization and probing level 2, and the standard 1,535-word scratch budget. Both arms used the recorded 883 configuration, including built-in floor mode and all 124 affine implementation offers. The final solve was unrestricted in both arms. The automatic phase received no target and found none, so complete-hint construction never ran. The experiment supplied no external makespan bound or replacement hint. [Exact run receipt](receipt.json) · [883 input and offer provenance](../native-boolean-select-fma.md)

Both timing results lowered to the 883-bundle tape with instruction-list SHA-256 `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. Symbolic machine-to-SSA verification and complete value replay passed under both seven- and eight-word headers at seeds 123 and 9241. Both runs reported 1,224 peak live scratch words. [Native archive and replay contract](../native-883-cpsat.md)

## Archived and current constraint scope

Both arms exported identical pre-preparation model bytes, SHA-256 `ef502c987c432457e1b2f676d18f2b86905951070e0beb2ecee50f79cc794835`. The archived expanded model has SHA-256 `befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0`. The current compiler adds one variable, `total_shifted_ops`, in the 0–3,816 domain, and one unconditional equality to the exact sum of all 3,816 original Boolean shifts. Its ordinary hint is 904. Removing the new definition and substituting the sum into the four capacity rows reproduces the archived constraints, domains, original-variable hint, and makespan objective. The checker authenticates both exact model digests before the comparison, requires the original row order modulo the inserted equality, and confirms that every cumulative and no-overlap interval reference precedes it. [Source equivalence checker](check_source.py)

Thus the independent 882 floor for the archived source applies to the current source with the same scope. It is separate from the solver-reported 880 in the table. The archived service inequality and fixed-mode obstruction at H882 transfer by the same projection, with the obstruction scoped to the original implementation choices. The ordinary runs measure projection cost on this full graph at one deterministic budget. [Expanded 882 floor](https://github.com/jmalicki/anthropic-perf-eval/pull/648) · [Archived H882 analysis](https://github.com/jmalicki/anthropic-perf-eval/pull/652)

## Evidence across compiler stages

- The affine matcher applied to an independent non-tree SSA program proved 15 cycles with fixed VSELECTs and 9 with open VSELECT/FMA choices. The reduced benchmark-derived pair reached 77 in both arms, and a tied 77-cycle open tape exercised an FMA. [Independent SSA fixture](https://github.com/jmalicki/anthropic-perf-eval/pull/640) · [Reduced fixed/open comparison](https://github.com/jmalicki/anthropic-perf-eval/pull/650)
- Automatic preparation found a 55-cycle calendar through the native entry point on the small fixed-instruction kernel. The strongest source certificate on the full affine graph gives 882, while the fixed implementation is excluded at H882. The ordinary full-size trial here keeps all implementations open and reports what its native solver obtained. [Native 55-cycle control](https://github.com/jmalicki/anthropic-perf-eval/pull/653) · [All-mode floor](https://github.com/jmalicki/anthropic-perf-eval/pull/648) · [Fixed-mode scope](https://github.com/jmalicki/anthropic-perf-eval/pull/652)
- The faster public tape exposes address-work differences and the trade with leased storage and ports. A generic SSA loaded-address reuse fixture removes two VALU FMAs and changes the proved schedule from 21 to 22 cycles because the original address calculation and packet read can overlap. [Reference and representation audit](https://github.com/jmalicki/anthropic-perf-eval/pull/647) · [Loaded-address SSA test](https://github.com/jmalicki/anthropic-perf-eval/pull/649)

## Reproduce

Use the feature checkout and its built native extension. Supply the archive directory containing its original `model.pb` and `result.json` from the full offered 883 run. The latter records the exact ordinary build options. The driver retains the current model compressed because it differs byte-for-byte from the archive. Run the protobuf comparison in a separate Python process from the native extension.

```sh
run_dir=$(mktemp -d)
python scripts/build_slot.py run --slot S --who full-native-issue-transfer \
  --purpose "match full native direct and automatic issue hint" --minutes 15 -- \
  env PYTHONPATH="$NATIVE_EXTENSION_DIR:$PWD" python "$EVIDENCE_DIR/run.py" \
  "$NATIVE_AFFINE_ARCHIVE" "$run_dir/full"
python "$EVIDENCE_DIR/check_source.py" "$NATIVE_AFFINE_ARCHIVE/model.pb" \
  "$run_dir/full/direct/model.pb.gz"
cmp "$run_dir/full/direct/model.pb.gz" "$run_dir/full/auto/model.pb.gz"
```
