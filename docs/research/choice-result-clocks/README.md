# Choosing a common result time in native compiler exports

Native instruction selection shares unchanged instructions and common dependencies across implementations. A remaining source of duplication is the guarded edge from each alternative's result to each reader. We tested two ways to express that relation directly on the native optimizer exports.

## Reader fanout

On the seven-choice reduced compiler export each selected producer has four readers. Seven shared time variables replace 56 guarded RAW constraints with 14 guarded producer constraints and 28 unconditional reader constraints. Existing variable and interval indices stay valid. The portable CP-SAT Lab transform accepts different lags per producer and matches the complete set of guards without using compiler variable names. [Library contract and equivalence argument](../../../packages/cpsat_lab/docs/choice-readiness.md)

At a three-unit deterministic budget, the source and both factored models returned the same outcomes for each implementation arm. All-original and open returned 134 with bound 116. All-forced exhausted the budget at bound 116 before finding a feasible assignment. Existing fixed-arm replays establish that the forced implementation is feasible. [Raw and physical controls](../late-bit-affine-join/README.md) · [Three-arm measurements](reduced.json)

At a twelve-unit deterministic budget, all three open formulations finished with the verified 127-cycle incumbent and 123-cycle bound they were given. The driver reconstructs the existing LOAD window proof and imports the physically replayed assignment before applying the factorization. This rules out an inadequate initial hint as an explanation for this particular neutral comparison. [Driver](compare.py) · [Warm comparison](warm.json) · [Bound proof](../late-bit-load-precedence/README.md) · [Physical incumbent](../native-load-order-repair/README.md)

## Mutually exclusive issue clocks

Both native archives meet a stronger condition. Each of the two output clocks has the same domain, its substantive uses are guarded by its own alternative, and it has the same unconditional upper bound from makespan. One issue clock can represent the active producer. Reconstruct the inactive clock at its domain minimum. The model-specific transformer checks source references, remaps interval/resource indices and search strategies, preserves the selected hint, and validates returned assignments against both original and transformed protobufs. Unobserved inactive clock values can change under reconstruction. Every feasible active schedule survives. [Coalescer and checks](issue_merge.py)

| Open native model | Variables before → after | Constraints before → after | Deterministic budget per arm | Incumbent / search bound, both models |
| --- | ---: | ---: | ---: | ---: |
| Reduced, seven choices | 3,552 → 3,545 | 13,238 → 13,203 | 3 | 134 / 116 |
| Full, 124 choices | 72,396 → 72,272 | 348,333 → 348,085 | 4 | 883 / 880 |

The independent full-graph proof still gives 882 for this particular set of implementation choices, so the verified full interval is **[882, 883]**. These matched runs retain the archived objective and source hints. The coalescer reduces the model size without a measured bound or incumbent gain. Both encodings remain opt-in experiments. [Direct comparison](direct-merge.json) · [Stronger full-graph bound](../native-affine-expanded/README.md)

## Reproduction

From the repository root, use the project Python environment. Run solver comparisons under solver slot S.

```sh
study=docs/research/choice-result-clocks
export PYTHONPATH=packages/cpsat_lab:.
python "$study/compare.py"
python "$study/compare.py" --proved --budget 12 --arms open
python "$study/issue_merge.py" reduced --dtime 3
python "$study/issue_merge.py" full --dtime 4
```
