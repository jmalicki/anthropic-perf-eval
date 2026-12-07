# Shared R14 anchors and a partial R7 carrier

The ordinary native SSA already computes the requested selected-anchor form.
In the pinned 883-cycle source, all 32 round-14 gather addresses have the
shape `selected_anchor + bit * (-3)` modulo 2³². Each selected anchor is a
three-VSELECT tree over the same four broadcasts. The underlying scalars are
the Indices header pointer plus 3, 9, 15 and 21. The checker follows the
actual SSA definitions, validates the constant encodings it encounters, and
finds the header pointer at lane five of the header VLOAD. The exact native
SSA SHA-256 is `84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b`;
the matching physical 883 kernel is
`d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213`.
The census is an audit of this source, not a new compiler matcher or a proof
of safe rewrites for arbitrary SSA.

The `−3` vector is shared more widely: it is an operand of 32 R3, 24 R5,
32 R7 and 32 R14 FMAs. Each R7 final FMA consumes a distinct prior vector FMA
as its base; those 32 bases are not the four shared R14 anchor broadcasts.
Thus a joint representation can reuse an already-paid multiplier, but changing
R14 alone cannot retire that multiplier while the other consumers remain.
The audit does not prove that a new shared memory layout is impossible.

## Paid alternatives already measured

The existing [full-offset form d](../../studies/full-offset-addresses.md)
selects one of eight paid biases, replacing the final FMA with four extra
VSELECTs per changed group. Its baseline kernel digest matches the pinned
kernel above. On ordinary input, the recorded five-group R14 build goes from
883 to 896 cycles, 52,655 to 52,651 pooled arithmetic lanes, 1,655 to 1,657
LOADs, 861 to 881 FLOW issues, and peak scratch 1,224 to 1,304 words. The
recorded 16-group build uses 52,563 pooled lanes, 1,657 LOADs, 925 FLOW and
1,358 peak scratch words, running 943 cycles. These builds passed the cited
both-header checks; the five-group tape also passed the strict frozen suite.
The individual ALU, VALU and STORE counts of those altered tapes are not
available in the retained study, so this note does not infer them from the
pooled count. In the same study a two-unit deterministic projected search at
two remaining R3 sites retained the original form; that is not an open R14
or joint-carrier comparison.

The existing [five-field carrier study](https://github.com/jmalicki/anthropic-perf-eval/blob/06838cae488a3692b28ae2427231e55bd7548f7e/docs/research/scatter-packet-consumers/five-fields.md)
uses two stored D7 anchors and a last-bit correction. Its two paid raw
physical variants include setup, banks and restoration:

| R7 carrier | Groups | ALU | VALU | LOAD | FLOW | STORE | Pooled arithmetic |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Dual reload | 11 | 10,464 | 5,212 | 1,710 | 855 | 501 | 52,160 |
| Dual reload | 16 | 10,464 | 5,207 | 1,715 | 860 | 541 | 52,120 |

Each archived receipt reports both ABI frame checks and eight whole-machine
samples. Both use a 1,536-word configured scratch allocation; the receipt
does not report their peak live words. The sets are not nested: only eight
groups overlap. Consequently the table's difference is a whole-variant
comparison, not the marginal cost of adding five groups. At 860 cycles the
11-group arm has ten LOAD slots and five FLOW slots of capacity, but is 560
pooled arithmetic lanes over capacity even before a new R14 implementation.
The 16-group arm has five LOAD slots, no FLOW slack, and is 520 pooled lanes
over. Neither is itself an 860-cycle schedule.

The carrier in that archive is constructed and replayed as a physical tape;
it is not an ordinary compiler SSA producer or an open native choice. The
published R14 form-d and carrier measurements use different builds and group
sets. Adding their deltas would not account for shared setup, live ranges,
allocator pressure or memory-version interactions and is not a measured joint
implementation. A native candidate must first derive its R7 carrier payloads
from actual stored values with both-ABI lease/last-writer proof, expose original
and carrier choices through guarded memory dependencies, and price the R14
anchor alternatives against those actual shared definitions. Then a matched
original/forced/open compile and replay can determine whether any sharing pays.
No such joint result or improvement is claimed here.

## Reproduce

`five-fields.jsonl` is copied byte-for-byte from commit
`06838cae488a3692b28ae2427231e55bd7548f7e`, SHA-256
`b7dbbba93d0157f618070eacf72c64d2315aec10e310af02c6a502c92c2cd20c`.
Provide the independently retained original SSA and kernel files matching the
above digests. The census emits [the recorded result](census.json); it does
not solve or rebuild the kernel.

```sh
python scripts/research/r14_anchor_carrier.py "$SSA" \
  docs/research/r14-anchor-carrier/five-fields.jsonl --kernel "$KERNEL"
python -m pytest -q tests/test_r14_anchor_carrier.py
```
