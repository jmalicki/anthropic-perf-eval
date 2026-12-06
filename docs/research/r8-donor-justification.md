# A 484-cycle fixed-instruction R8 donor with movable scratch

The [full-batch donor and output adapter](r8-renamed-donor.md) have 9,730 instructions. The tape uses the public frozen 16-round input header and produces all 256 values after eight rounds. Its finite memory footprints and the 459-cycle floor are unchanged.

The improvement alternates a backward and a forward list schedule on the same precedence graph. The backward schedule prefers the later issue times in the current schedule. Its resulting order then sets priorities for the forward schedule. The procedure keeps the reaching scratch dependencies, finite memory conflicts and version order within components tied by contiguous operands. After choosing clocks it reconstructs scratch in 1,536 words and checks the reaching issue and lane for every operand. Three passes from the late-source height schedule produce a **484-cycle** tape. The busiest half-tick has 1,147 live scratch words. The replay checks all 73,256 scratch reads, full final memory, and all 256 eight-round values on seeds 20,000–20,063.

| Model | Result |
| --- | --- |
| Finite address order, scratch movable | Lower bound 459, verified tape at 484 |
| Same 484 tape, physical allocation fixed | Analytical lower bound 480 |
| Previous 495 tape, physical allocation fixed | CP-SAT optimum 495 at 3.8646472718 deterministic units |
| Finite address order, scratch ignored, horizon 468 | CP-SAT unknown at 14.0006618748 deterministic units |

The 468 decision model preserves all engines and finite memory-order arcs. It drops scratch reuse constraints and uses exact issue capacities. Ancestor and descendant window propagation charges distinct issues preceding or following an operation by at least one tick. This cut the total number of allowed issue and tick pairs from 2,062,835 to 1,911,047. The solve produced no calendar. The native 468-cycle program remains inside the donor's 459–484 interval.

The justified tape has instruction SHA-256 `aa7af0167f4c0965c42c8d5fe31859af4151738770bab3e2e178189f3a125284`. Replay it with the original [public donor](public-kernels/README.md).

```sh
python -m scripts.research.r8_donor_justify artifacts/public-kernels/864.kernel.json \
  --out /tmp/justified-r8.kernel.json
```

Add `--deterministic-time 14` under solver slot S to reproduce the cone-window control. The fixed 495-cycle proof uses the [original retiming command](r8-renamed-donor.md) with `--fixed-deterministic-time 4`. Both controls use OR-Tools 9.15.6755 and one worker.
