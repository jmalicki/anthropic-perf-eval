# What the 880 kernel buys with stores

**Measure one shared predicate across several vector selections before extending the one-site bank rewrite.** Our 953 and coalesced 951 kernels each have 712 SSA vector selections. In both, 582 selections reuse one of 106 predicate definitions across different tree-access regions. Each selection in a family has a distinct pair of payloads. All 66 packet/gather selections targeted by the earlier produced-lane experiment have singleton predicates. The shared families offer a different experiment: compute the lane addresses once and reuse them as different payloads arrive. Bank lifetimes, load slots and ordering decide whether this wins. No new kernel speedup has been measured.

## What each kernel spends

Counts are emitted slots, including constants on the load engine and pauses on flow. The 953 and 951 columns are the pinned values-only seed without and with load coalescing. The public column uses the straight-line lift in [Public kernel rescheduling](PUBLIC_KERNEL_RESCHEDULE.md).

| | Public 880 | Our 953 | Our 951 |
|---|---:|---:|---:|
| ALU | 10,418 | 11,275 | 11,264 |
| VALU | 5,239 | 5,656 | 5,651 |
| Load | 1,724 | 1,816 | 1,791 |
| Store | 1,591 | 47 | 47 |
| Flow | 843 | 732 | 730 |
| Unused store slots at observed simulator length | 169 | 1,859 | 1,855 |
| Unused load slots at that length | 36 | 90 | 111 |

All 47 of our stores are vector stores. Our 951 kernel fills both load slots in 892 bundles, including 886 bundles issuing no stores. Even a perfectly placed extra store can leave its bank reload waiting. At 880 cycles the load budget is 1,760, so the 951 kernel must remove at least 31 net load slots to fit that target. Its fixed split also exceeds the 880-cycle capacities by 371 VALU and 704 ALU slots. The public kernel's 1,544 extra store slots coexist with 67 fewer load slots.

### What the public counts establish

* **Pack tree data once, read packets many times.** The public analysis associates 31 early vector stores with 771 potential vector readers. The 953 seed already stages shallow and deep records. Extending deep records from three to seven words for every eligible group in the coalesced kernel reduces loads from 1,791 to 1,551. Flow rises from 730 to 826, stores from 47 to 63 and peak live scratch from 1,306 to 1,498. The result takes 963 cycles. This is a measured way to buy reload bandwidth, with a measured extraction cost. [Three-level packet experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/121)
* **Select and assemble lanes through ordered writes.** The 880 analysis reports 464 fixed scalar stores and 976 bit-addressed scalar stores associated with 314 vector readers. A fixed candidate can survive or be overwritten by a store directed to its lane or a disposable word. Ordering determines the result. The conditional-to-fixed ratio is 2.10. An emitter that always creates one fresh scalar flow select for every conditional store cannot match this tally: 976 exceeds the kernel's entire flow budget actually used (843) by 133. Reused addresses, address arithmetic, or both could account for the difference. The tally alone does not identify which. The public value-dependence path is 441 cycles and the fixed-address path is 873. Neither measures how many critical cycles this particular bank mechanism saved.
* **Broadcast and permute through stores.** The report associates 76 early scalar stores with 13 vector readers of broadcast data, and describes eight stores and one tail vector reload for a lane permutation. A broadcast source may be shared and a permutation can consume already-produced scalar lanes. Our baselines emit 55 native broadcasts and zero scalar stores. There is no cost evidence for switching all 55, and no evidence that our final output needs the same permutation.

The public store categories as summarized account for 1,587 of 1,591 slots if treated as disjoint (including 32 output stores). Leave the residual four unclassified. In `scripts/kernel_memory_use.py`, each pattern row unions reader op IDs reached by any store in that row. Reader IDs can overlap between rows. A symbolic store-to-load flow can be a may-alias path, and a reader can draw different lanes from different stores. Dividing 976 by eight does not prove 122 independent selects. Dividing 314 by the number of writes does not measure reloads per dynamically surviving write. The original exact public capture was unavailable for this comparison. Dynamic reuse remains a hypothesis. To test it on a local capture, label each committed memory word with its last writer, record the eight labels on each vector read **before** committing same-cycle stores, and histogram distinct reader ops per writer and changed lanes between successive reads of the same bank. Repeat across seeds and keep packet and conditional stores separate. [Public classification, assumptions and capture procedure](PUBLIC_KERNEL_RESCHEDULE.md)

### Why our isolated implementations did not pay

| Emission on the 953 seed | ALU | VALU | Load | Store | Flow | Simulator cycles |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 11,275 | 5,656 | 1,816 | 47 | 732 | 953 |
| #118 conditional addresses, one | 11,282 | 5,657 | 1,827 | 56 | 737 | 954 |
| #119 selected payload, one bank | 11,266 | 5,656 | 1,821 | 55 | 737 | 953 |
| #119 selected payload, four banks | 11,234 | 5,657 | 1,842 | 79 | 758 | 960 |

* #118 initializes eight false lanes with one vector store, computes eight conditional addresses, writes eight true lanes, then reloads the bank. It removes one vector select and introduces eight scalar flow selects. Two fewer flow immediates leave a net increase of five flow slots. The 11 extra load slots are one bank reload and ten more constants. The restore/alias constraints add 52 retained memory edges. Peak live scratch actually falls by 24 words, yet the schedule lengthens. [Conditional bank implementation and measurements](https://github.com/jmalicki/anthropic-perf-eval/pull/118)
* #119 instead selects eight **values** on flow, writes them to fixed addresses, and reloads once. Sixteen SSA copies disappear at the one site, but net physical ALU falls by nine. The additional load slots consist of one vector reload and four constants. After four sites peak scratch reaches 1,453. The all-bank experiment used distinct leased slices, ran out of legal slices after 32 sites and needed 3,041 scratch words. The all-scratch alternative issued 1,194 flow ops. These experiments charged the selection at each site and gave each bank one reader. [Produced-lane implementation and measurements](https://github.com/jmalicki/anthropic-perf-eval/pull/119)

## Candidate experiments for stage 1

1. **Share lane addresses across a predicate family.** Match live SSA selections with the identical predicate VReg and lane order. On the two seeds, 64 families have three members, 30 have seven, and 12 have fifteen. All cross region IDs within the bits-flow path. Median first-to-last select issue spans on the 953 schedule are 5, 26 and 42 cycles respectively (upper middle observation). For one three-member family, stage 1 can try unchanged, two selected members, or all three, starting with neighboring uses in scheduled order. Reuse an eight-word bank plus a disjoint eight-word sink. Reinitialize the bank from each false payload and order each reload before the next initialization. Eight scalar address selects shared across three payloads still exceed the three removed flow selects. Also try forming the eight addresses with one vector multiply-add if the predicate is proved 0/1 and fixed lane bases and bank-to-sink stride are available. Charge broadcasts, constants and vector setup explicitly. For three payloads expect three vector selects removed, 27 store slots and three reloads added, plus address setup counted once. Require lane-wise select semantics, sound finite address footprints, producer availability, full restoration and no observers of either leased slice. The baseline cross-region spans are a warning about scratch lifetime and lost parallelism. Reject any cyclic ordering. Only empirical scheduling can price that serialization.
2. **Use the packet producer to assemble several output vectors.** Match a common packet-load family, exclusive scalar identity copies from known lanes, and consumers with provably compatible lane orders. Start at one packet group with a third level enabled. Compare original two-level seed, original seven-word extraction, and direct stores of the required producer lanes to a leased destination with one vector read per distinct assembled vector. Include a scratch-only direct pack. Share identical lanes or whole-bank reads only when SSA equality and absence of intervening clobbers prove it. Eight routed lanes cost eight fixed stores and one reload per materialized vector before setup. Only count copies or selects that actually become dead. Any remaining dynamic choice must receive an explicit lowering and cost. The measured 240 load slots saved by full third-level reuse provide an upper bound on the extra reloads one could add while preserving that load reduction. Measure how much of the 96 added flow slots disappears, along with ALU/VALU work, scratch and stage length. Require packet bounds for all eight physical read lanes, last-use ordering, both-layout lease restoration and intact observable output.
3. **Try a fixed lane permutation or repeated broadcast where it is consumed.** Match a vector assembled from eight known scalar lanes in a fixed order, or a scalar with vector-splat uses. Compare current lowering, scratch coalescing or native broadcast, and one leased contiguous store layout per value/version. For an eight-lane permutation the trial adds eight stores and one reload, and can remove up to eight otherwise-exclusive lane copies. For a single broadcast it adds eight stores and one reload to save one VALU slot, before address setup. Group repeated consumers of the same scalar and layout, and compare retaining the first vector in scratch against reloading it. Prove exact lane order, source dominance, correct memory version and complete lease restoration. Only enumerate these trials when the seed has an actual matching pack or broadcast and measurable local pressure on its original engine.

For all trials, stage 1 should keep the original as a candidate and compare matched builds at the same plan, layout and seed. Record engine slots by opcode, cycles with both load slots issued, predicate-to-result latency, peak live words, retained memory edges and frozen cycles. Reject scratch overflow, replay failures on either header layout, and regressions under the target output contract. Rank empirically by frozen cycles with the project's normal secondary criteria. The existing measurements support leaving defaults unchanged.

### Predicate reuse and CSE

The shared predicates above are already one SSA definition with multiple readers, not repeated predicate computations. On each seed, the 712 selections read 236 distinct predicate VRegs: 130 have one selection reader and 106 have 582 readers (64 definitions with 3 readers, 30 with 7, and 12 with 15). All 236 predicate producers are vector `&` operations. Counting distinct producers with identical operands finds **zero** duplicates; a conservative recursive value-numbering audit also finds zero. It treats loads, constants and choices as distinct leaves, includes engine, width and region in each pure-operation key, and canonicalizes only commutative operands. It does not prove that different expressions cannot be algebraically equivalent. Different payload pairs also mean the selections themselves cannot simply be merged.

There is a separate address CSE opportunity: both saved seeds have **32 pairs** of distinct scalar `+` producers with identical operands, each pair feeding an early vector load and a late vector store. For example, on the 953 seed `v247_s` and `v18620_s` both compute `v20_s + v0_s`; their load and store issue in cycles 3 and 834. In the 951 seed the corresponding store issues in cycle 933. One pair adds `v0`, the reserved zero VReg: `reserve_zero_vreg` fixes it to scratch address 0, initialized to zero, with no SSA defining op. Identity folding can remove both of those `+ 0` producers; CSE alone removes at most one. The other 31 pairs add nonzero offsets (for example 8 and 16). CSE could remove at most one ALU operation per pair, subject to valid rewriting and dead-code removal; do not add the identity and CSE counts for the zero pair. Sharing extends the addresses' lifetimes across most of the kernel and could increase scratch pressure. Rematerializing near the late store costs an ALU operation but avoids that lifetime. These are operation counts, not measured cycle savings. This census examines scalar VRegs used directly as memory addresses; 1,696 distinct address VRegs are vector lanes without a standalone destination in the JSON and are not classified as duplicate expressions. The recursive audit found no further pairs among the directly defined address producers.

The emitter caches constants and broadcasts, while `emit_alu` creates a fresh result; scheduler CSE groups cover the shared subtract alternative for SelectChoice, not general address expressions. For #118, `memory_bank_select::fixed_address` creates a fresh `base + constant` for every nonzero offset, and #119's produced-lane route calls the same helper. A future multi-site transformation could reuse an address only when base, offset, width and placement are compatible, or use a checked SSA CSE pass before scheduling. Likewise, route selects can share only when the predicate lane **and both** address operands match. The present one-site implementations do not demonstrate repeated route expressions across sites, and no routed SSA was available for a measured count. Any sharing must preserve region metadata, memory ordering and lifetimes and be rescheduled and validated; the 32 observed baseline pairs are not evidence that the route expressions duplicate.

## Reproduce the seed census

The [compiler at `a1ebe84`](https://github.com/jmalicki/anthropic-perf-eval/tree/a1ebe84a882265ed0ab5ef8024d39e8c5887e802) includes the [953 values-only plan](https://github.com/jmalicki/anthropic-perf-eval/blob/a1ebe84a882265ed0ab5ef8024d39e8c5887e802/docs/emission_plans/values_tree_xor.json) and the coalescing rule. From the checkout containing [the audit](../scripts/audit_store_seed.py), run the following in a POSIX shell. The builds differ only by the coalescing flag.

```sh
study_checkout=$(git rev-parse --show-toplevel)
git fetch origin study/empirical-memory-integration
git worktree add --detach ../store-seed-repro a1ebe84a882265ed0ab5ef8024d39e8c5887e802
cd ../store-seed-repro
sh scripts/build_scheduler_rs.sh --release
common='--use-greedy --forest-height 10 --batch-size 256 --rounds 16
  --emission-plan docs/emission_plans/values_tree_xor.json
  --greedy-barriers none --greedy-priority wavefront --greedy-split-shift
  --pressure-inflation-threshold 0.95 --greedy-load-priority final-last
  --greedy-groups-in-flight 32 --greedy-stagger-cycles 9 --merge-hash-stages
  --index-form mirrored --greedy-justify 10 --greedy-flow-priority chain-first
  --greedy-alu-priority native-first --reassociate-gather-xor --select-bit-source path
  --values-only --index-early-terms none'
uv run python generate_ssa_kernel.py $common \
  --output-json seed-953.ssa.json --save-kernel seed-953.kernel.json
uv run python generate_ssa_kernel.py $common --transform coalesce-loads \
  --output-json seed-951.ssa.json --save-kernel seed-951.kernel.json
for cycles in 953 951; do
  uv run python "$study_checkout/scripts/audit_store_seed.py" \
    "seed-$cycles.kernel.json" "seed-$cycles.ssa.json"
  sh scripts/check_upstream.sh --strict --kernel "seed-$cycles.kernel.json"
done
```

The frozen harness includes two pauses in the cycle count. For the isolated bank and route variants in the table, see the separate recipes in [#118](https://github.com/jmalicki/anthropic-perf-eval/pull/118) and [#119](https://github.com/jmalicki/anthropic-perf-eval/pull/119). The duplicate-expression census uses the two seeds above.
