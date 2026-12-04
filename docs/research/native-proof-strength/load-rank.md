# Interior clock bounds from the 64 mandatory LOAD forks

The [source fork proof](fork-join.md) identifies 64 producer/join pairs with eight distinct compulsory LOADs per pair, 512 distinct LOAD intervals in all. For each fork with producer `p` and join `q`, the eight one-tick LOADs must issue from tick `p+1` through tick `q−2`, inclusive. There are two LOAD slots per tick. The [six-span study](load-group-energy.md) charges all these issues between selected sets' earliest producers and latest joins. The rank rows below also constrain interior groups whose membership depends on clock values.

## Order-statistic proof

Sort the 64 producer dates and 64 join dates independently in ascending order, with a fixed arbitrary order for ties. For ranks `i ≤ j`, at least `65−i` forks have a producer at or after `p_(i)`, and at least `j` have a join at or before `q_(j)`. The two sets intersect in at least `j−i+1` forks. Their distinct LOADs need four ticks per fork, so

```text
q_(j) − p_(i) ≥ 4(j − i + 1) + 2.
```

For fixed dates `a,b`, write `P(<a)` for the number of producers strictly before `a`, and `Q(≤b)` for joins at or before `b`. At least `Q(≤b) − P(<a)` forks have both `p ≥ a` and `q ≤ b`. Their available LOAD interval has `max(0,b−a−2)` ticks. Therefore

```text
Q(≤b) − P(<a) ≤ floor(max(0,b − a − 2) / 4).
```

The strict producer comparison retains producers exactly at `a` in the window. The inclusive join comparison includes joins at `b`. A negative difference satisfies the inequality directly.

## Three compact rows

The [postpass](load_rank.py) emits exact two-way threshold indicators, one per clock on each counted side, and named sums. Four counted sides use 256 threshold Booleans. The named counts and their difference add five integers, and one Boolean channels the makespan cap. The postpass adds three inequalities to the full native optimization model.

| Source premise | Added consequence |
| --- | --- |
| Every producer is at or after tick 113, from unconditional source clock closure | At most 31 joins can occur through tick 242. The 32nd join is at or after 243. |
| All joins occur by tick 816 whenever makespan is at most 882, from capped source clock closure | At least 33 producers occur through tick 686 while the cap holds. |
| The complete donor's 31st producer and 32nd join pick dates 486 and 498 | At most two more joins occur through 498 than producers strictly before 486. |

The donor has 32 joins through 498 and 30 producers before 486, so the interior row is tight. Moving just `c7433` and `c7786` from 467/480 to 486/492 gives an endpoint calendar with difference three. All 64 individual lag inequalities remain satisfied, and all six prior extrema keep their original values. This calendar shows that those rows alone cannot imply the interior inequality. A separate signed timing replay also obtains the counts 32 and 29 at makespan 882 with the known 905-shift donor modes. It preserves all six extrema, checks the original signed precedence arcs and both global workload rows, and puts 24 mandatory fork LOADs into ticks 487–496. These ten ticks supply only 20 LOAD slots. [Source and signed timing receipt](load-rank-construction.json)

The postpass checks the archived fork and group inputs, regenerates the six-span model and the earlier two-row workload comparator, and replays the complete 883-cycle source hint on the augmented original objective model. The paired root comparison gives both arms the same indicator definitions and existing inequalities. The free probe caps makespan at 882. Its companion fixes only the aggregate of 32 completed forks by tick 498, so original modes and individual dates remain free.

## Matched native root results

At H882 with original modes and dates free, the three rows tightened these reported count domains. The reference contains the same indicator definitions, the 64 single-fork rows, all six group spans and both global workload rows.

| Projected count | Reference | With rank rows |
| --- | ---: | ---: |
| Joins through tick 242 | 0–64 | 0–31 |
| Producers through tick 686 | 0–64 | 33–64 |
| Joins through 498 minus producers strictly before 486 | −64–64 | −64–2 |

When the companion probe fixes only the aggregate of 32 joins through 498, the count of producers before 486 tightens from 0–64 to 30–64. Every individual threshold flag retains domain `[0,1]` in both arms of both probes. The arms stop at root with `UNKNOWN` and zero branches. Each free arm consumes 0.196878 deterministic units and each companion arm 0.196877, from a budget of two per arm. [Raw root reports](load-rank-root.json.gz)

## Reproduce

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
export PYTHONPATH=packages/cpsat_lab:.
python "$study/load_rank_cases.py"
python "$study/load_rank.py" "$study/native-control.pb.gz" "$scratch/static-check"
python scripts/build_slot.py run --slot S --who native-load-interior-rank \
  --purpose 'Compare native LOAD interior rank rows' --minutes 6 -- \
  python "$study/load_rank.py" "$study/native-control.pb.gz" "$scratch/load-rank" --root --budget 2
```
