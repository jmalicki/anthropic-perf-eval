# Repack records that already store a child pointer

The normal Stage 1 record provider can offer a signed relative layout for
an existing linear parent and child table when each child record already
contains its rightmost descendant's pointer. The ordinary cover retains
the existing table and its address choices. The optional cover repacks the
first two tables inside the same index allocation and drops only the
earlier carry into the repacked child. The stored pointer still supplies
the Tree table lookup and its outgoing carry.

The geometry follows from the original row count, payload widths, and
available index words. Four signed bands sit around the parent band.
The provider checks their full read and write widths. It resolves both
setup and output addresses from the actual header operands, traces all
demanded payload fields to the original tree words and XOR constants, and
checks every stored pointer against the rightmost child at the actual Tree
origin. The SSA checks verify each lane of the stored-pointer lookup, the
completed hash word that supplies each affected path bit, and the
retained chain of outgoing raw Tree addresses through its final gather.
The verifier checks each demanded selector's packet order, field offset,
predicate and lanes written by its XOR consumers. It declines unclassified
load forms and absolute reads outside the proved entry header window.
Fixed relative reads use u32 address arithmetic. Each complete read must
fit its proven Tree, Index, or Values region on both header layouts.

For the full single-pointer input, the index staging uses 20 aligned
eight-word STOREs instead of 19 within the existing 256-word index
allocation. Both emit the same 48 Tree STOREs starting at Tree + 119, the
same 32 output stores, and 192 ordered gather cursors. The extra index
block has no fixed input observer. The input uses the graded contract
because the Tree table is permanent.

| Native cover | Cycles | ALU | VALU | LOAD | STORE | FLOW | ALU + 8 VALU |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Existing stored pointer | 889 | 10,521 | 5,304 | 1,710 | 99 | 828 | 52,953 |
| Signed relative parent and child | 887 | 10,437 | 5,290 | 1,715 | 100 | 814 | 52,757 |

The native scheduled tapes pass the declared memory contract and all
output Values for two seeds on each ABI. The new tape writes 160 index
words, 384 Tree words, and 256 Values words. No Header or extra-room
words are written. These are native scheduler observations. The optimal
makespan remains open.

Run the normal entry, unchanged-cover control and observer regressions
with the native extension on this branch.

```sh
PYTHONPATH=. python -m pytest -q tests/test_stored_child_record_replacement.py
```
