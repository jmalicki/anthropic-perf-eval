# Pricing a minority of D7 sibling VLOADs

The native #406 D7 table already packs both siblings and all four D8 children in six consecutive words. A group can load the earlier triplet and read both siblings without adding table entries, a fourth visit, a tree lease, or setup stores. Other groups keep their original packet locations.

The 883 native SSA computes a parent pointer Q and then P = Q − 3b6. The earlier sibling pointer is Q − 3. Using it in place of P deletes one vector FMA, worth eight arithmetic lanes per group. D9 also consumes P. Since three D7 words represent four D9 index steps, the carried address needs a correction of 0 or 4. Selecting its bias from b6 and b7 takes three vector selects in place of one. This comparison retains the original D9 suffix FMA and gives both additional selects free input operands.

On matched native SSA and tape, six of 32 groups have both rebased R7 broadcast values available as contiguous eight-word uniforms at the original select on both headers. The remaining 26 have neither. At R9 no group has either new offset-four vector. These live-value counts are sampled on seed 123 at the incumbent ticks. The price below allows the ordinary compiler to materialize two additional vectors once for all promoted groups and grants all D7 setup for free. Each broadcast costs eight arithmetic lanes. A program producing uniform words through other ports has a different setup cost.

## Branchless readouts

Relative to the earlier sibling, the two D7 roots occupy offsets 2 and 5. Its D8 children occupy 0, 1, 3 and 4. The readout keeps the original predicate vector in item order and uses one VLOAD per item. A lane selecting two words separated by d reads offsets x + lane and x + lane + d. Two live pairs from distinct input records cannot overlap their pair spans at one vector issue. The later record's eight-word VLOAD writes its entire span, erasing an endpoint of the earlier pair if their spans overlap. Consequently at most two items can issue together when d = 3, and at most four when d = 1. A natural predicate bank supplies one selected word per item at an issue.

* **Select by b6 first.** Each lane chooses a root and two alternative children from pairs separated by three words. Twenty-four binary selections require at least 12 FLOW issues. After the D7 hash, one additional select by b7 chooses the child. The old D8 lookup used two selects. Including the two extra D9 address selects gives at least 13 extra FLOW per group.
* **Select the children by b7 first.** The D7 root still takes at least four FLOW issues for eight pairs separated by three. After computing the D7 hash, the two adjacent child pairs per lane take at least four issues for 16 selections. One final b6 select chooses the child. With the D9 correction and old D8 credit this gives at least nine extra FLOW per group. This order grants free retention of all four child words until b7 is ready.

The fixed physical allocation is more restrictive for the first order. All 32 groups place consecutive loads of the same parity two scratch words apart. For each of the 24 selections the checker derives the source-vector alignment and interval from the load through the next clobber by another VLOAD of that group. It ignores all other writes and FLOW occupancy. Six possible alignments suffice statically, but the minimum number of issues to hit all the intervals is 24 for every group. The last safe issue can read on the same tick as the overwriting VLOAD.

## Partial promotion and mixed ports

The #461 881-cycle physical tape has 858 FLOW issues. The envelope enumerates every number of promoted groups from zero to 32. It credits each group with eight retired arithmetic lanes, uses the cheaper synchronous readout at nine additional FLOW issues, charges shared setup only once, and permits arbitrarily many excess FLOW issues to move to arithmetic. The price of one or two arithmetic lanes per displaced issue is a sensitivity parameter. Ordinary scalar arithmetic selection from arbitrary raw arms generally needs both a difference and a multiply-add. Actual vector transfers may cost substantially more. The model grants free scratch, free time displacement and zero cost for the D7 bias setup and assembly of already-selected outputs. Every selector that consumes raw fields reads directly from the original VLOAD slots; moving unselected fields can change the issue bounds.

| Horizon | Free setup, one lane per FLOW | Two broadcasts, one lane per FLOW | Two broadcasts, two lanes per FLOW |
| ---: | ---: | ---: | ---: |
| 859 | 0 | 0 | 0 |
| 861 | 2 | 0 | 0 |
| 880 | 19 | 3 | 0 |
| 881 | 20 | 4 | 0 |

Each entry is the largest modeled net saving in arithmetic lanes. At 880 the three-lane result promotes three groups. At two lanes per displaced issue and two charged broadcasts, retaining all original groups is optimal. With free setup at the same two-lane price, promoting two groups saves 16 modeled arithmetic lanes at 880. The screen keeps the real 883 values and protected memory unchanged on both headers. It emits no new scored program. It covers these two synchronous readout trees with original raw payloads, natural predicates and the four-bias D9 correction. Duplicated predicates, a recomputed D9 producer, fused hash consumers, cross-group issue, or extra storage/loads change that search space.

Run with the #406 scheduled SSA and its matching 883 tape, followed by the #461 inverse physical 881 tape. The contender supplies only whole-machine FLOW occupancy.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who sibling-pricing --minutes 1 --purpose 'check sibling routing and live uniform costs' -- python docs/research/d7-sibling-promotion/screen.py /path/to/883.ssa.json /path/to/883.kernel.json /path/to/inverse-881.kernel.json
```
