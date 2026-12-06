# Reuse of setup address suppliers on the banked 888 calendar

The #868 grants for the 16 matched shallow groups and all matched R5/R9
address families leave 51,420 arithmetic lanes. Trace each executed
lane back to its physical instruction, intersect the surviving setup
roles on seeds 123 and 9241, and compare with the actual 861 dispatch
paths. [Grant definition](../ssa-gather-fields/banked-opportunities.md)

| Role | 888 after grants | 861 seed 123 | 861 seed 9241 |
| --- | ---: | ---: | ---: |
| Hash body | 40,960 | 40,960 | 40,960 |
| C5 repair | 1,024 | 768 | 768 |
| Tree preprocessing | 255 | 512 | 511 |
| Node XOR | 3,968 | 4,096 | 4,096 |
| Parity | 3,072 | 3,580 | 3,580 |
| Address | 1,160 | 1,248 | 1,248 |
| Secondary select or routing arithmetic | 544 | 12 | 12 |
| Broadcast | 208 | 48 | 48 |
| Constant and other setup | 229 | 244 | 241 |
| Dispatch key | 0 | 16 | 16 |
| Dead on this sample | 0 | 15 | 19 |
| **Total** | **51,420** | **51,499** | **51,499** |

The remaining 544 XORs feed competing child arms in R4, R6 and R15.
The C5 difference coincides with almost exactly one extra Tree
preprocessing lane per eliminated repair lane in the 861. That trade
has a separate input-word provenance audit. The addresses still include
512 R8 lanes, the FMA and subtraction pair left outside the #868 grant
grammar. [Child and C5 attribution](../lane-attribution-895-vs-public.md)

## Five paid setup aliases

The two-seed intersection contains 206 issued setup instructions in the
granted slice. The search considers total arithmetic and follows all
direct readers of a candidate's scratch version on the original full tape. Each surviving reader needs
an equal register operand at its original date. Equality is proved
symbolically on both ABIs, and any supplier reached from an instruction
that also disappears is excluded. Six issues qualify individually.
Across all 64 subsets, at most five can disappear together. In
particular, the two tick-7 definitions of the Values+31 address each
need the other as a reaching supplier at an early read.

| Removed issue tick | SSA id | Exact address | Existing supplier issue tick and destination |
| --- | ---: | --- | --- |
| 2 | 4729 | Values+7 | 2, scratch 1449 |
| 5 | 5613 | Values+15 | 4, scratch 1450 |
| 7 | 84 | Values+31 | 7, scratch 1453 |
| 12 | 5658 | Values+23 | 4, scratch 1451 |
| 17 | 4738 | Values+39 | 10, scratch 1455 |

Later readers may use another live equal version. The receipt gives the
exact reader operands and original supplier issues. The frozen 861
forms Values+15, +31 and +39 once each at PCs 1, 2 and 2 on both seeds.
For example, the Values+15 definition feeds the VLOAD at PC 2 and the
VSTOREs at PCs 57 and 751. The Values+39 definition reaches a late
VSTORE at PC 61888, executed at tick 845. This shows reference reuse
across input, staging and output rather than another issue to construct
the same scalar base.

The changed tape remains at 888 cycles. It issues 10,570 ALU operations
instead of 10,575, with all other ports unchanged. The physical read
boundary has a peak of 1,163 reaching live scratch versions instead
of 1,167, and the highest touched address remains 1,527. The original
and edited full tapes have equal symbolic memory footprints and final
words. The edit passes two reference and frame replays per ABI.
The same instructions read and write memory on the same bundle dates.
By induction over the unchanged bundles, each retained issue reads the
same words, including memory addresses. The dropped additions are
total, so this also preserves memory at a possible fault. Recomputing the original grant slice against the edited scratch
versions yields 51,415 lanes. The 860-cycle capacity margin in that
relaxation is 185 lanes before paying for replacement operations.
[Exact source, role, operand and replay receipt](receipt.json)

## Existing native CSE can express all five aliases

In ordinary SSA, the pairs 4729/73, 5613/78 and 84/5703 use
identical typed `Add` operands. The pairs 5658/81 and 4738/87 use
different addition chains that reach the same affine Values offsets.
The stock plan runs `pure-cse` before `packet-grandchild-bank`
constructs these duplicates. Adding the existing late pass therefore
catches the first three. Adding the existing affine address pass
catches all five before scratch allocation, using its normal check
that cross-supplier arithmetic cannot reorder a fault.

| Native greedy plan | Cycles | Arithmetic lanes | LOAD | Peak scratch words |
| --- | ---: | ---: | ---: | ---: |
| Original | 888 | 52,999 | 1,672 | 1,501 |
| Add `late-pure-cse` | 890 | 52,996 | 1,672 | 1,494 |
| Add `address-cse` | 889 | 52,994 | 1,670 | 1,498 |

STORE and FLOW counts stay at 1,279 and 860. The native regenerative
controls use the same plan, emitter options and compiler build
throughout, and the original exactly matches the pinned greedy
instruction digest. All three pass the all-input SSA-to-physical
checker and four frame replays each. The existing `address-cse`
path can produce this source change today. The fixed-calendar result
separately shows the five deletions fit within 888 when the rest of
the allocation and issue calendar is retained.
[Native greedy costs and surviving source definitions](native.json)

## Reproduction

Supply the #865 lowered native SSA and physical tape from the #868
receipt, and the pinned 861 instruction cache. The driver pins all three
inputs, repeats the grant analysis, verifies the edited physical tape's
memory effects symbolically and replays it on both headers.

```sh
PYTHONPATH=.:packages/cpsat_lab python docs/research/granted-888-roles/measure.py \
  "$run/baseline/ssa.json" "$run/baseline/kernel.json" "$CACHE/861.kernel.json" "$OUT"
```

Run native regeneration in a separate process with the native compiler
extension installed. The measured build is commit `7089d98d` from
[#794](https://github.com/jmalicki/anthropic-perf-eval/pull/794) with the
shared-DAG option at its default.

```sh
PYTHONPATH=. python docs/research/granted-888-roles/regenerate.py "$NATIVE_OUT"
```
