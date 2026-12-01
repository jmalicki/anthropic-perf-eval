# Finite affine reads from previously written memory

The temporal SSA verifier can recognize an entire runtime-selected table when the load address is a sum of bounded atoms times known coefficients. It enumerates a superset of possible addresses with word arithmetic, including wraparound. Every address in that set must already have a current value in the memory overlay. The verifier then builds a guarded choice among those actual values. If enumeration is too large, a word is missing, or the term has another form, the general memory rule remains available.

For a full cover, the final unmatched arm of a decision tree must be the value of the one remaining address. Correlations between atoms can introduce impossible addresses into the enumeration. Requiring even these to be covered preserves soundness. The 65-values-per-atom and 128-address limits bound verifier cost.

## Packet field permutation

The normal 895 and child-first 896 physical schedules each pass the existing kernel-to-SSA dataflow check under both header layouts and root indices. The two SSA programs have 13,347 operations each. With the finite table rule, the temporal checker proves their graded output values and memory outside the disposable indices equal for all inputs satisfying the benchmark preconditions, with zero SMT queries. On the specialized header-7 and header-8 programs, containing 13,280 SSA operations each, the same check also proves the permutation under each arm's own header. Physical dataflow checks pass for each packed and permuted arm. The permutation changes the temporary table held in disposable index memory.

Generate the packed control with the packet child-arm study and the permuted control using the [child-first native study](https://github.com/jmalicki/anthropic-perf-eval/pull/210). Then run the ordinary verifier commands.

```sh
python -m verification.kernel_dataflow --kernel "$PACKED/baseline.kernel.json" --scheduler "$PACKED/baseline.ssa.json"
python -m verification.kernel_dataflow --kernel "$PERMUTED/child-first.kernel.json" --scheduler "$PERMUTED/child-first.ssa.json"
python -m verification.ssa_equivalence "$PACKED/baseline.ssa.json" "$PERMUTED/child-first.ssa.json" --temporal-memory --values-only --samples 8 --timeout-ms 10 --node-budget 30
python -m pytest -q tests/test_ssa_equivalence.py
```
