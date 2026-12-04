# What forces 880 cycles on the packed instruction graph

The [packed 880-cycle native tape](https://github.com/jmalicki/anthropic-perf-eval/pull/506) attains the minimum for its selected operations and scratch producer-to-reader relationships. At horizon 879, a capacity certificate still fails by **five priced units** after allowing arbitrary scratch renaming, dropping every main-memory dependence, and allowing each eligible binary vector's eight lanes to issue at independent times.

| Scratch and memory dependencies retained | Timing of eligible vector lanes | Precedence edges | Minimum priced demand | Priced capacity at 879 |
| --- | --- | ---: | ---: | ---: |
| Physical scratch and both-header memory ordering | Synchronous | 157,150 | 52,534 | 52,512 |
| Physical scratch and both-header memory ordering | Independent | 288,442 | 52,534 | 52,512 |
| Scratch operand producers and both-header memory ordering | Synchronous | 78,349 | 52,530 | 52,512 |
| Scratch operand producers and both-header memory ordering | Independent | 129,554 | 52,530 | 52,512 |
| Scratch operand producers alone | Synchronous | 52,430 | 52,517 | 52,512 |
| Scratch operand producers alone | Independent | 103,635 | 52,517 | 52,512 |

The checker derives a producer edge from the last write reaching each actual scratch operand. This includes in-place operations when the same edge also orders writes. Releasing reuse removes other scratch write-after-read and write-after-write edges. Dropping main-memory order even admits loads before the stores that supply them. The independent-lane relaxation charges each lane of an eligible vector operation to aggregate arithmetic throughput and retains its actual word operands. It admits synchronous vector execution and any legal scalar timing. Every original schedule therefore has a representative in the relaxed problem.

All rows use the same nonnegative resource prices on the opening LOAD and FLOW slots, the middle arithmetic slots, and the final STORE slot. Exact minimum-cut verification gives the least possible weighted demand subject to the surviving precedences. In the weakest model, 38,924 physical lane or whole-operation clocks yield 1,115 variable cutoff events and 1,059 implications. A feasible 879-cycle calendar would have to fit every priced resource and could spend at most 52,512 units. The result excludes it without an optimizing CP-SAT run.

The packed tape issues 52,622 arithmetic lanes. Perfect utilization supplies only 51,660 at 861 cycles, so that target requires removing or transferring at least 962 arithmetic lanes as well. A change in producers, operation selection, or data representation can alter both bounds. The five-unit deficit measures weighted demand at 879, not a universal count of instructions that must change.

## Reproduce

Use the kernel and price certificate from the packed record archive. Its machine-order instruction digest is `98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c`. With those artifacts available, run:

```sh
record=docs/research/packed-pooled-880
gzip -dc "$record/kernel.json.gz" > /tmp/packed-880-kernel.json
python -m scripts.research.retiming_price_certificate /tmp/packed-880-kernel.json "$record/target-879.json" \
  --independent-lanes --dependency-scope scratch-dataflow
```

The checker reports `capacity_infeasible`, a minimum of 52,517, and a deficit of 5. Use `--dependency-scope renamed` to retain memory ordering, or `physical` to retain the original scratch assignment as well. Omitting `--independent-lanes` tests synchronous timing.
