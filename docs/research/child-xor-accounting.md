# Matched child XOR cohorts

The graded 895 kernel executes 22,527 XOR lanes and public 864 executes 21,763 on each of seeds 123 and 9241, a difference of 764. The [hash trace](public-hash-traces.md) identifies 256 of these as native tail corrections. The rest is not automatically a net saving from any one motif.

The native child-arm matcher in [PR #184](https://github.com/jmalicki/anthropic-perf-eval/pull/184) finds 32 groups in each of rounds 4, 6 and 15. Each selects between two candidate node XORs, for 1,536 physical XOR lanes. On both inputs, the operand trace below finds exactly one XOR for each selected node and input in each of those rounds: 768 matched native lane-rounds, without duplicate matches. The other 768 candidate XOR lanes are structurally computed before selection. Public 864 produces one matched selected-child XOR in each corresponding lane-round after a selected operand, as checked by the existing public child-select trace. It also matches another 256 selected-child lanes in round 8, a different cohort. Both programs' final values are checked against the reference on each seed.

For the 864 comparison, these gross counts have the following arithmetic balance:

| XOR lane difference, native minus public | Lanes |
|---|---:|
| Observed whole program | +764 |
| Already matched tail correction | +256 |
| Extra native candidate arm in rounds 4, 6 and 15 | +768 |
| Other XOR roles, net and not yet attributed | −260 |

The final row is a residual, not an independently matched set of 260 operations. The 768 figure is a motif-level gross difference, not an additional whole-kernel saving: alternative layouts, selected-input construction, setup, dependencies and the −260 remainder all need joint pricing. It must not be added to the whole-program gap or the earlier unmatched arithmetic residual.

For 861 the total XOR difference is 757, leaving a signed −267 after the same arithmetic decomposition. However its producer provenance differs: the existing vselect tracer matches all 256 lanes at round 4 and 252 at round 15, but does not establish the round 6 producer; four round-15 lanes also remain unmatched by that provenance check. The 861 result is therefore bookkeeping, not a complete matched mechanism comparison.

Reproduce the dynamic cohort and XOR totals after preparing the public cache and native graded witness as in [the public hash trace](public-hash-traces.md#reproduce):

```sh
python -m scripts.research.compare_child_xor \
  artifacts/address-contracts/graded.kernel.json artifacts/public-kernels/864.kernel.json
```

For the structural count, apply `solver.count_bounds.child_arm_layouts.discover` from #184 to the corresponding graded SSA JSON. The public trace uses the independently computed reference state/node operand pairs and rejects ambiguous repeated matches; the native trace separately rejects duplicate pair matches. These are observations on two frozen inputs, not an all-input equivalence or a global lower bound.
