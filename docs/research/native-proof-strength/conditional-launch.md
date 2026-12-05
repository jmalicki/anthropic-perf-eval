# Conditional launch service on the native model

The first mandatory LOAD clock `c1` must be zero whenever native makespan is at most 882 and the number of shifts minus optional vector issues is 905. A delayed launch requires at least 906 net shifts at that makespan. The rules below are source-specific and hold across the original makespan domain.

Let `M` be makespan, `S` the shift count, `K` the count of optional vector issues, `Vw` the number of all vector issues before tick `w`, and `Pw` the compulsory arithmetic work in that prefix, in weighted lanes. The comparator is the original native model with both previously certified [global service rows](global-service.md).

## Launch certificates

The necessary W4 projection keeps original source choice guards, projected signed lags, and per-engine issue capacities. With `c1 ≥ 1`, asking for `V4 + T ≥ 15` is infeasible, where `T` is the number of shifts in operations 10 through 14. Hence `V4 + T ≤ 14`. An unconditional check also certifies `V4 + J ≤ 23`, where `J` counts shifts in operations 10–14, 876, 877, 878, 880, 884, 892 and 7133. With six vector slots per intervening tick and at most eight drain vectors, the vector-work identity yields these full-model rows.

| Guard | Inequality |
| --- | --- |
| `c1 ≥ 1` | `6M + S − K − T ≥ 6197` |
| Always | `6M + S − K − J ≥ 6188` |

At `M = 882` and `S − K = 905` the unconditional row limits the twelve bits in `J` to at most nine. The conditional row makes all five bits in `T` zero whenever that net shift count is paired with a delayed launch.

The clipped W5 projection independently checks actual vector starts. With `c1 ≥ 1`, asking for 20 or more vector issues in W5 is infeasible. This check places no lower bound on compulsory arithmetic work. With `c1` free, the same projection with a 151-lane minimum admits 20 vector issues and 166 compulsory lanes. The positive control checks the projection's integer clocks, Boolean rows, optional intervals, and cumulative resource limits.

The vector-work identity and the eight-vector terminal cap give `V5 ≥ 6217 − 6M − (S − K)`. Combining this with the delayed-launch cap of 19 yields the third full-model row, guarded by `c1 ≥ 1`.

```text
6M + S − K ≥ 6198
```

At any makespan, binding the original vector floor at 6197 therefore forces `c1 = 0`. At M882 a delayed launch requires at least 906 net shifts. The threshold W5 projection also tests the saturated case with 14 vectors in W4 and six at tick four, leaving compulsory work unconstrained. The full candidate adds one exact Boolean channel for `c1 ≥ 1` and the three service rows. The native 883-cycle donor extends to the channel and passes the independent checker for every row of the complete candidate.

The previous [LOAD landmark](load-startup.md) also gives `M − c1 ≥ 879` and `15M − 2c1 − K ≥ 13225`. Let `q = 6M + S − K − 6197`. The new row gives `c1 = 0` at `q = 0`. For positive q, the landmark bounds c1 by two at M882, and `M − 879 ≤ 2 + 2(M − 882)` at M883 and later. Thus `c1 ≤ 2q + 2(M − 882)`, or `14M + 2(S − K) − c1 ≥ 14158`. The root comparison uses the three startup service rows and does not include this derived inequality.

## Matched native root probes

Both arms use the same feasibility query, one worker, seed zero, and a two-unit deterministic budget per arm. The exact-floor query leaves makespan uncapped and gives both arms `6M + S − K = 6197`.

| Query | Global-service comparator | Candidate | Deterministic time, comparator / candidate |
| --- | --- | --- | --- |
| Exact vector floor, no makespan cap | `c1 in [0,882]` | `c1 = 0` | 0.200137 / 0.200219 |
| H882, net shifts free | `c1 in [0,678]` | `c1 in [0,678]` | 0.196496 / 0.199726 |
| H882, net shifts 905 | `c1 in [0,678]` | `c1 = 0` | 0.195473 / 0.195548 |
| H882, net shifts 905, `c1 ≥ 1` | `c1 in [1,678]` | INFEASIBLE | 0.196702 / 0.00000026 |

The root probes explored zero branches. Every probe other than the candidate's incompatible query stopped with UNKNOWN after root propagation. [Certificate and root receipt](conditional-launch-receipt.json) · [Clipped positive-control assignment](conditional-launch-witness.bin.gz)

## Reproduce

Run from the repository root in the project OR-Tools environment. The first command rebuilds the global comparator, runs the small certificates and measures paired full-model root domains. It reports requested and consumed deterministic time separately.

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot S --who conditional-launch --minutes 5 \
  --purpose 'certify conditional native launch and compare root domains' -- \
  python "$study/conditional_launch.py" "$study/native-control.pb.gz" \
  --write-clipped-witness "$scratch/clipped-witness.bin" > "$scratch/launch.jsonl"
python "$study/conditional_launch.py" "$study/native-control.pb.gz" \
  --replay-clipped-witness "$study/conditional-launch-witness.bin.gz"
```
