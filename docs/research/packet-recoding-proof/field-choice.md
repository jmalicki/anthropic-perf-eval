# Price the two predicates that select a carried pointer

The public 861 stores four possible R7 pointers in each D5 record. To price
this as a native instruction choice, the selector must depend on the two
branch bits computed after D5. Granting the finished pointer as a live-in can
make its last bit producer disappear. The distinction is **256 arithmetic
lanes** on each of the two native tapes below.

The [861 trace](reference-routing.json) finds all 256 round-6 low bits on
each of seeds 123 and 9241. The program issues 256 scalar ANDs. Their only
direct consumers are predicate inputs to 64 VSELECT issues. There are 445
explicit uses because some bits feed two selections. The executed branch
that wins the final bank write depends on fewer bits. Following just those
winning writes misses work performed by the program. Even granting all 16
indirect jump targets leaves all 256 bit extractions live through the
original memory operations.

## Full native issue counts

The physical slice roots the existing stores, follows every scratch input of
each retained instruction, and rebuilds each pointer's actual upper and lower
predicate dependencies lane by lane. A vector assembled by scalar ANDs can
have eight different reaching producers. The baseline walk reproduces every
original engine count. The hypothetical alternatives consume the same selected
pointer at all downstream uses, including R9.

| Native tape and available inputs | Arithmetic lanes | FLOW | LOAD | Arithmetic excess at 860 |
| --- | ---: | ---: | ---: | ---: |
| Dual16, original 887 | 52,120 | 860 | 1,715 | +520 |
| Finished pointers supplied at entry | 51,464 | 844 | 1,665 | −136 |
| Ideal routing after both real bits | 51,720 | 844 | 1,665 | +120 |
| Four ready fields and three VSELECTs per group | 51,720 | 940 | 1,665 | +120 |
| Ten additional high anchors, original 889 | 52,054 | 860 | 1,720 | +454 |
| Finished pointers supplied at entry | 51,478 | 834 | 1,660 | −122 |
| Ideal routing after both real bits | 51,734 | 834 | 1,660 | +134 |
| Four ready fields and three VSELECTs per group | 51,734 | 930 | 1,660 | +134 |

Ideal routing charges zero instructions for selecting or delivering the four
fields. For the four-register case, each of 32 groups selects two pairs with
the high bit, then selects their result with the low bit. This requires 96
FLOW issues. The two cases both leave the low-bit extraction live. The
physical counts retain 541 and 621 source STORE issues respectively. A
transformation that removes old banks, changes setup, uses another selector
circuit, or packs partly used instructions can change this accounting.

The 889 result motivates pricing an actual replacement at its **producer**
as well. There are 60 fewer LOADs and 26 fewer FLOW issues in its ideal
slice. A feasible alternative must pay for field construction and routing,
recover at least 134 further arithmetic lanes or change their binding,
and deliver the operands before the consumers that need them. Global LOAD
headroom alone cannot establish the last condition.

## Which work remains after the old bank retires?

The [whole-memory retirement study](https://github.com/jmalicki/anthropic-perf-eval/pull/771)
finds 25 more arithmetic lanes in obsolete bank helpers and 17 in independent
cleanup. Retaining both predicates and granting the finished pointer now leaves
51,692 lanes, **92 above 860**. All 63 scalar additions that define the old
anchor fields still supply addresses to D7 staging stores.

On both sampled inputs, those 51,692 lanes include 33 physical broadcasts.
The 861 executes six. Of the 33 surviving native broadcasts, 17 have an
identical constant operand under both ABIs, eight have a different known
constant under each ABI, and eight have an operand the symbolic evaluation
does not reduce to a constant. The existing trace labels assign 231 native
lanes and 48 public lanes primarily to broadcasting. Those labels describe
the original computations filtered to surviving issues. The opcode counts
include lanes also serving an anchor or dead on a sampled path.

The core hash, hash correction and node mixing still match exactly.
Changing how the compiler supplies a vector of equal values is consequently
a second candidate alongside selecting the R7 pointer. A replacement needs
to pay for its data, setup, engine capacity and delivery date.
[Matched role counts](retained-roles.json)

## Dependence windows after arithmetic normalization

The existing [expression checker](README.md) additionally grants free
constant construction, lane repacking, scratch and common-subexpression
elimination. The ten-group source has a lower bound of **863** in that model.
Supplying final pointers at entry drops it to 853. With both predicates
retained and an ideal one-tick router, it is **858**. At H860, the
arithmetic window [3,859) contains 51,185 mandatory results and has room for
175 more. The corresponding test with explicit two-level VSELECTs also has
floor 858. Those are lower bounds on these particular relaxed graphs. An
860-cycle physical schedule has yet to be found for the proposed field route.
[887 receipt](fields-887.json) · [889 receipt](fields-889.json)

## Reproduce

The 889 input comes from the [ten-group native program](https://github.com/jmalicki/anthropic-perf-eval/pull/767).
Its instruction digest is recorded in the receipt. Use the repository's pinned
local public kernel cache for the independent reference measurement.

```sh
export PYTHONPATH=.
d=docs/research/packet-recoding-proof
git show 8eddc231:docs/research/dual16-anchor-supply/pooled-889.json.gz > /tmp/field-choice-889.json.gz
python "$d/field_choice.py" /tmp/field-choice-889.json.gz | diff "$d/fields-889.json" -
python "$d/field_choice.py" docs/research/interleaved-pooled-retiming/dual16-887.json.gz | diff "$d/fields-887.json" -
python "$d/reference_routing_bits.py" artifacts/public-kernels/861.kernel.json | diff "$d/reference-routing.json" -
# RETIREMENT is a worktree at 8e6798139921b4ade5e6875ebabf03b4c4e0b74f
PYTHONPATH=".:$RETIREMENT" python "$d/retained_roles.py" \
  "$RETIREMENT/docs/research/dual16-anchor-retirement" artifacts/public-kernels/861.kernel.json | diff "$d/retained-roles.json" -
```
