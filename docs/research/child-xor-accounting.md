# Matched child XOR cohorts

The graded 895 kernel executes 22,527 XOR lanes; public 864 executes 21,763 and public 861 executes 21,770 on each of seeds 123 and 9241. The respective native excesses are 764 and 757. These are observed work counts, not cycle bounds. The [hash trace](public-hash-traces.md) matches 256 excess lanes to native tail corrections.

The native child-arm matcher in [PR #184](https://github.com/jmalicki/anthropic-perf-eval/pull/184) finds 32 groups in each of rounds 4, 6 and 15. Each selects between two candidate node XORs, for 1,536 physical XOR lanes. On both inputs the trace below computes reference operand pairs for the selected node **and its unselected sibling**, follows the actual machine path and reports each pair's occurrence count. No expected signature is ambiguous between cohorts, and no matched pair occurs twice. The native kernel executes both pairs once for every lane in all three rounds. A physical calendar join shows all 1,536 matches are exactly the 1,536 structurally discovered native arm instructions.

| Matched XOR lanes per input in rounds 4, 6 and 15 | Native 895 | Public 864 | Public 861 |
|---|---:|---:|---:|
| Selected-node operand pair | 768 | 768 | 768 |
| Unselected sibling operand pair | 768 | 0 | 4 |
| Expected operand pairs with ambiguous cohort identity | 0 | 0 | 0 |

A missing exact operand signature does not prove the absence of every alternate computation with the same effect. The trace checks the final output against the reference on both seeds. The structural join binds the native matching instructions to the actual compiler SSA, while public roles are based on observed operands; no all-input equivalence is claimed.

The signed XOR balances below separate already-counted categories without adding motif counts to the whole-program gap:

| Native minus public XOR lanes | vs 864 | vs 861 |
|---|---:|---:|
| Observed whole program | +764 | +757 |
| Already matched tail correction | +256 | +256 |
| Matched sibling operand excess | +768 | +764 |
| Other XOR roles, net and not yet attributed | −260 | −263 |

The final row is a signed residual, not an independently matched set of operations. It contains the 256 (861: 255) public depth-8 encode XORs `node ^ C5` that offset the tail correction row ([hash-tail-fold](hash-tail-fold.md)). The sibling differences are gross motif counts: any alternative must jointly price record layout, selected-input construction, setup, dependencies and changes represented in the residual. They are not additional savings beyond the overall gap.

Reproduce after preparing the public cache and native graded witness as in [the public hash trace](public-hash-traces.md#reproduce). The optional SSA join requires the native matcher from #184:

```sh
python -m scripts.research.compare_child_xor \
  artifacts/address-contracts/graded.kernel.json \
  artifacts/public-kernels/864.kernel.json artifacts/public-kernels/861.kernel.json \
  --native-ssa artifacts/address-contracts/graded.ssa.json
```

The output includes the number of occurrences of every selected/sibling signature class (zero, one or more), ambiguous expected-key counts, executed XOR totals, and the native SSA join. Omitting `--native-ssa` runs the data-only operand comparison without the structural join. The seeded traces are observations on two frozen inputs, not a global lower bound.
