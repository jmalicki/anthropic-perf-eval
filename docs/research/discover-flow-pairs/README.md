# Discovering optional FLOW-pair lower bounds

This read-only search discovers source-checked resource certificates without hardcoded operation IDs. On the [three-round, batch-32 native model](../cpsat-lab-three-round/README.md), it recovers the same four clock pairs as the independently checked [four-pair certificate](../cpsat-lab-three-round-core/README.md). It derives `5M >= 266`, hence **M >= 54**, while the ordinary longest-path bound extracted from unconditional and weakest mode-dependent differences is 52. [Discovered rows and paths](three-round.json)

On the distinct [five-round, batch-32 native model](../cpsat-lab-reduced/README.md), the same search discovers four pairs and `5M >= 276`, giving 56. The ordinary longest-path bound is 67, so this certificate does not improve the combined bound of 67. [Discovered rows and paths](five-round.json) These are bounds for their exact exported compiler models, not all programs or emissions for the semantic task.

## Source checks and derivation

The search requires a single positive makespan objective and an unconditional capacity-one FLOW cumulative. A candidate FLOW issue must be a unit interval with unit demand, a single issue-clock start, and a complemented Boolean presence literal. Each directed select edge must be an unconditional native linear row `b - a - x >= l`, with binary `x` equal through an unconditional exact equality to the selector whose complement guards the source interval (or the selector itself). It then finds a second such edge `z - b - y >= k`, and a checked path of unconditional nonnegative difference rows from `z` to makespan. It also admits the weakest difference implied by an independently checked mode edge, since its binary mode is nonnegative. All path lags and issue-clock releases come directly from original row coefficients and variable domains. Evidence lists source constraint indices, channel equalities, intervals and tail paths.

For a group of `n` disjoint issue-clock pairs with distinct selectors and common lower release `A`, first and second minimum lags `l,k`, and tail lag `T` from `z` to makespan, the source gives

```text
M >= A + l + k + T + x + y
M >= a + l + k + T + x + y
M >= b + k + T + y
```

Mode zero activates each select's FLOW interval. The first inequality is unconditional because both modes are nonnegative. Hence any active issue lies between `A` and `M - (k + T)`, inclusive. This window has nonnegative length: `M >= A + l + k + T` and `l >= 0`. Capacity one gives `M + sum(modes) >= 2n + A + k + T - 1`. Summing this with the `n` pair inequalities eliminates every mode, proving

```text
(n + 1) M >= n (A + l + k + T) + 2n + A + k + T - 1.
```

The search groups pairs with exactly matching releases and lags and greedily selects disjoint clocks and selectors. It is conservative and is not a complete search for the strongest possible certificate; a missing or weak bound is not a feasibility result. A positive difference cycle, unsupported FLOW capacity or incompatible objective causes rejection rather than a certificate. The two archived models above require no solver. Tests compare the first result with the independent original checker and mutate a capacity, release, channel, guard and interval to check that invalidated premises are not reused.

## Reproduce

With Python and OR-Tools installed, run from the repository root:

```sh
python docs/research/discover-flow-pairs/discover.py docs/research/cpsat-lab-three-round/native-model.pb.gz
python docs/research/discover-flow-pairs/discover.py docs/research/cpsat-lab-reduced/native-model.pb.gz
python -m pytest -q tests/test_discover_flow_pairs.py
```

No solver or wall-clock performance comparison is involved.
