# LOAD demand across several forks

The full compiler export contains 64 producer/join pairs with eight distinct, compulsory one-tick LOAD operations each. The 512 LOADs have distinct source interval identities. Each has an unconditional three-edge path from its producer through the LOAD and its consumer to its join. The LOAD can therefore start no earlier than `producer + 1` and no later than `join − 2`. A single fork requires its join at least six ticks after its producer. [Individual fork proof and source paths](https://github.com/jmalicki/anthropic-perf-eval/pull/600)

Consider any set of these forks. Write `p` for its earliest producer and `q` for its latest join. All of its LOADs must fit in the half-open interval `[p + 1, q − 1)`. With two LOAD slots per tick, a set containing `N` distinct LOADs satisfies

```text
q − p ≥ 2 + ceil(N / 2).
```

This is a cumulative scheduling energy bound. The native difference paths give both ends of the interval in terms of the original producer and join clocks. For the general interval-capacity argument, see [Ouellet and Quimper, section 2, equation 3](https://cquimper.github.io/publications/energetic.pdf).

This holds at every makespan. Distinctness matters across forks as well as within each fork. The checker rejects duplicate LOAD identities. It retains every original row, mode, date, objective and hint, and introduces two exactly defined extrema for each selected set. Each native schedule has one extension. The verified 883-cycle assignment passes the augmented model.

## Full-size instance

All 64 forks together need **258 ticks** from first producer to last join. The five additional sets were selected by looking for windows that the 883-cycle donor fills completely. A donor chooses which inequalities to emit. Their validity follows from the source paths and capacity for each selected set.

| LOADs | Minimum producer-to-join span | Donor producer and join dates |
| ---: | ---: | --- |
| 16 | 10 | 778 to 788 |
| 16 | 10 | 792 to 802 |
| 24 | 14 | 792 to 806 |
| 32 | 18 | 792 to 810 |
| 40 | 22 | 792 to 814 |
| 512 | 258 | 135 to 814 |

At a horizon of 882 with all modes free, the unconditional source difference bounds and 64 individual fork constraints put the earliest of the 64 producers in `[113,794]` and the latest join in `[140,816]`. Applying the 258-tick span tightens these aggregate bounds to **[113,558]** and **[371,816]** respectively. Restricting the earliest producer limits how late *all* producers can be. Restricting the latest join guarantees at least one join that late. These are arithmetic consequences on the two extrema.

For an independent separation, take the four forks whose donor envelope runs from 792 to 810. Require their producers at 792 or later and their joins at 809 or earlier. The checker reconstructs the 905-shift donor, checks it on the full 883 source, then uses its 4,434 Boolean values in the H882 conditional difference graph. A single integer assignment to all 71,133 original coordinates passes every extracted signed difference and all 64 individual fork lags. Its first producer is at 792 and its last join is at 798. The four forks require a span of 18. Even using the full probe window would leave only 15 eligible LOAD ticks for 32 issues. This point demonstrates a missing deduction in the precedence relaxation. Full native calendars must satisfy their original resource and lifetime constraints as well.

There is also a positive control at makespan 882. On the same 905-shift modes we can retain every producer and join date, every active LOAD date and a peak of two LOADs from the full 883 donor. One integer assignment simultaneously satisfies the activated signed difference system and all six group spans under those conditions. The other engine capacities and remaining native constraints still require a joint decision.

## What CP-SAT actually deduced

At the full-model root with `M ≤ 882`, both arms preserve all instruction choices and observe the same extrema. The six energy constraints moved the earliest-producer domain from **[113,793] to [113,557]** and the latest-join domain from **[140,815] to [371,815]** across all 64 forks. Both runs returned `UNKNOWN` after about 0.19652 deterministic units, with zero branches and 1,000 LP iterations.

For the four-fork test, the way we posed the same resource shortage mattered. When all four producers were at 792 or later and all four joins at 809 or earlier, both arms proved infeasibility at presolve. When we asked only that the latest join be at most 17 ticks after the earliest producer, the window could slide anywhere. The control returned `UNKNOWN` after 0.196494 deterministic units. The candidate proved `INFEASIBLE` in 0.00000013 units. This test shows how the relative constraint connects the scheduler's clocks.

| Unrestricted original objective | Incumbent | Lower bound | Deterministic units | Branches | LP iterations |
| --- | ---: | ---: | ---: | ---: | ---: |
| Two global workload constraints and 64 individual fork lags | 883 | 882 | 8.001003 | 11,654 | 21,704 |
| Same model plus collective LOAD spans | 883 | 882 | 8.000366 | 11,663 | 21,705 |

The unrestricted run showed no improvement in the objective gap. [Matched native receipts](load-group-energy-probes.json.gz)

## Reproduction

Run from the checkout root with `PYTHONPATH=packages/cpsat_lab:.`. The static command reconstructs the source, checks the 883 assignment and the separate integer clock potential, and prints the source, model and potential digests.

```sh
python docs/research/native-proof-strength/load_group_energy.py --check
python -m scripts.build_slot run --slot S --who load-fork-energy --minutes 10 \
  --purpose 'Compare joint LOAD windows' -- \
  python docs/research/native-proof-strength/load_group_energy.py --compare --budget 8
```

In the native probes, both arms include the previously proved global workload inequalities and the 64 single-fork lags. Both root arms also define the same extrema. The unrestricted original-objective comparison measures the cost and effect of the entire addition, including the extrema.
