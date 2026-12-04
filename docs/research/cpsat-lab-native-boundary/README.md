# Native drain exclusions and scheduling decisions

Four native issue clocks, c45 through c48, control broadcasts. At a makespan cutoff of 882, assigning any one to tick 879 or later forces at least 512 weighted issue units into ticks 880 and 881. The two ticks have capacity 136. The weights are one per ALU issue and eight per VALU or FLOW issue. The drain checker derives the compulsory demand over complementary issue choices. Its contradiction implies that each broadcast must issue by tick 878. [Native drain proof](https://github.com/jmalicki/anthropic-perf-eval/pull/522)

The experiment applies the same upper makespan cutoff to both arms. The candidate adds one unary upper-bound row per checked exclusion. Both arms keep every original instruction choice. The driver passes one model snapshot to the proof checker and the comparison, verifies the digest, then projects the four clocks, all other main issue clocks, scalar split-lane clocks, shift decisions and makespan. The underlying package compares sets of integer values by variable name. [CP-SAT lab](https://github.com/jmalicki/anthropic-perf-eval/pull/523)

## Measurements

With the broadcast rows, presolve returned exactly the same domains on all 46,372 measured decisions. The original presolve already places c45 through c48 in [3,706], strictly inside the certified deadline of 878. Both arms stopped after presolve with zero branches and 0.174893 deterministic units. The broadcast-energy argument contributes to the mathematical drain proof, but adding these four unary rows provides no further domain pruning in this comparison. [Paired broadcast receipt](broadcast.json)

The full three-tick certificate has a different consequence. At 882 ticks the first three can issue at most 84 arithmetic lanes and the intervening 876 can issue 52,560. The compulsory 52,655 lanes therefore require at least **11 arithmetic lanes in the drain**. Each mandatory store on tick 880 can support at most eight drain lanes, and each on tick 881 at most 24. These owner credits come from positive-lag paths to individual stores. Summing the credit over *all* 95 stores, including those with no owner credit, gives a safe upper bound on drain work. Thus if tick 881 has no stores, both store slots on tick 880 must be occupied.

The store probe restricts 93 stores to tick 879 or earlier; the other two, selected by source variable index, may issue through tick 880. Both arms receive the same cutoff, restrictions and reified store-clock thresholds. The candidate adds a single row requiring at least 11 units of store-supported drain credit. It uses coefficients 8 for reaching tick 880 and an additional 16 for reaching tick 881. This probe tests a necessary consequence on a restricted branch; it cannot establish that the branch is schedulable.

Under that probe, original presolve returned [201,880] for c12025 and [202,880] for c12026. The store-credit row **fixed both clocks to tick 880**, removing 1,357 candidate values. All other 12,025 primary clocks, 30,528 scalar-lane clocks, 3,816 shift choices and the makespan domain were identical. With equal budgets of eight deterministic units, the two presolves consumed 0.174876 and 0.262031 respectively, explored zero branches and returned UNKNOWN. This establishes stronger propagation under the stated restrictions. Whether an 882-cycle schedule exists remains open. [Paired store receipt](stores.json)

A paired feasibility solve adds one equality to that same branch, c12025 = 879. Only c12026 can now contribute any credit, at most eight, below the required 11. With one deterministic unit allowed per arm, the control returned UNKNOWN after 1.012196 units; the strengthened model proved INFEASIBLE in 0.00000013 units. Both had zero branches. This excludes the additional equality under the common probe. The feasibility of the broader two-store branch is still unknown. [Bad-value proof receipt](bad-store.json)

## Reproduction

Main commit `252750d5` includes the measured lab API and proof checker. The archived uncompressed model has SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. Run the checks from the project root using the solver slot.

```sh
export PYTHONPATH=.:packages/cpsat_lab
proof=docs/research/native-proof-strength
uv run python -m scripts.build_slot run --slot S --who native-boundary-client --minutes 3 \
  --purpose 'compare proved native drain clock bounds' -- \
  uv run python docs/research/cpsat-lab-native-boundary/study.py "$proof" --horizon 882 --stage presolve --budget 8
```

```sh
uv run python -m scripts.build_slot run --slot S --who native-store-client --minutes 3 \
  --purpose 'compare native store-credit propagation' -- \
  uv run python docs/research/cpsat-lab-native-boundary/stores.py "$proof" --budget 8
```

The bad-value arm uses `cpsat_lab.proof.compare_proof_effort` from commit `84272c5e7143c3b75a2accbb3c0696677375b628`. Set `lab` to the path of that checkout's `packages/cpsat_lab` directory.

```sh
PYTHONPATH=".:$lab" uv run python -m scripts.build_slot run --slot S --who native-bad-store-client --minutes 2 \
  --purpose 'compare native bad-value feasibility proof' -- \
  uv run python docs/research/cpsat-lab-native-boundary/stores.py "$proof" --bad-store --budget 1
```
