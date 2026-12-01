# Scratch placement before retiming the native header-7 arm

The bank-preserving header-7 arm takes 895 cycles and uses 1,501 scratch words. With its original scratch ordering, the interval from tick 254 through tick 757 requires 30,288 arithmetic lane issues at a proposed makespan of 894. The machine can issue 30,240. The interval still overflows if each binary VALU lane moves independently and memory ordering is completely relaxed.

The research postpass moves a whole vector definition and its observed consumers within the original scratch high-water mark. Each word occupies half-ticks from its producer's write through its last read. This admits reading an old word in the same bundle that overwrites it. An unread written lane still occupies its write half-tick. A packed read that combines several source definitions anchors those contributors. Within the original vector alignment, the allocator scores eligible addresses by the smaller gap to preceding and following live words, then the sum of both gaps. It keeps the incumbent on ties. This greedy score ranks locations. Operand-version equality across the full resulting tape checks semantics separately.

| Header-7 quantity | Original | Recolored |
|---|---:|---:|
| Frozen strict cycles | 895 | 895 |
| Scratch-word limit | 1,501 | 1,501 |
| Physical scratch critical path with binary arithmetic expanded per lane | 848 | 584 |
| Required arithmetic lanes in [254,758) at horizon 894 | 30,288 | 21,164 |

The pass moved 6,876 of 7,728 eligible vector definitions. All 40,246 operand ranges retained exactly the source issue and lane of every word they read, including initial scratch words. Bundle clocks, opcode order and memory issue order remain stable. With identical operand values, each memory write has its source address and payload for every input where the source runs. The original 895 calendar therefore remains a feasible witness. Deciding whether a 894-cycle schedule exists for the recolored tape requires a scheduling argument beyond this cut.

Rebuild the `artifacts/dual-header-arms/header-7.kernel.json` input using the [dual-header study](../research/dual-header-deep-diagnostic.md). The normalized instruction digest is `07e1d871d6b4f2b9ebfe892dc53053d33a28a63a48cf37401272df27bc10ecca`. The output digest is `70f0c036f7d12f4c66b97d8f29a75f38451326192a474fcdef835f7bf1e5a40f`.

```sh
python -m scripts.research.scratch_reuse_distance artifacts/dual-header-arms/header-7.kernel.json --out artifacts/recolored-header-7.kernel.json
python -m scripts.research.scratch_order_cut artifacts/dual-header-arms/header-7.kernel.json --horizon 894 --interval 254 758
python -m scripts.research.scratch_order_cut artifacts/recolored-header-7.kernel.json --horizon 894 --interval 254 758
sh scripts/check_upstream.sh --strict --kernel artifacts/recolored-header-7.kernel.json
```
