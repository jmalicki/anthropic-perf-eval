# How the fast programs supply uniform inputs to vector selects

In rosadelmar's 861-cycle program, eight scalar ALU results supply **472 eight-word VSELECT arms**. Each arm reads the original result alongside seven copies from a single VLOAD. Tracing those copies back to the scalar results finds eight VLOADs, 31 scalar STOREs and 25 VSTOREs. The copies occupy 13 distinct Indices words over time. The full footprints of the 56 store instructions cover 19 Indices words. The select reads a scratch window starting one word before the VLOAD destination in 408 uses and one word after it in 64. Both measured inputs give these counts. The arithmetic producers are additions, subtractions and XORs. [Pinned programs and replay procedure](../public-kernels/README.md)

| Full program | Executed VSELECTs | Arms with one reaching definition | From explicit broadcast | From eight reloaded words | From one resident word and seven reloaded words | From initial scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| rosadelmar 861 | 819 | 699 | 162 | 65 | 472 | 0 |
| txdywy 864 | 833 | 704 | 96 | 608 | 0 | 0 |
| Kiet1308 865 | 843 | 320 | 32 | 288 | 0 | 0 |
| Sakauma 880 | 826 | 634 | 160 | 362 | 0 | 112 |
| Native 889, ten R7 anchor groups | 840 | 878 | 878 | 0 | 0 | 0 |

Each VSELECT reads two arms. The table counts reads, so a repeatedly used packet appears many times. The tracer follows each word backward through broadcasts and memory data edges to its producing instruction lane or initial word. It stops at arithmetic and earlier selects. A row counts an arm as uniform only when all eight words reach the same definition. The tracer represents untouched scratch with a common initial zero. An earlier select or independent arithmetic can also produce equal values. The frozen simulator checked the reference Values on seeds 123 and 9241 for all five programs. The committed result includes the complete distribution for both seeds. [Machine-readable traces](select-suppliers.json)

## Consequences for instruction selection

For a uniform operand with several users, the allocator can keep its scalar producer at the edge of an eight-word view and place a VLOAD beside it. Seven stored copies can then supply the other lanes. The compiler must account for the extra lane read by the VLOAD, the adjacent scratch words and their live ranges, and the memory observers of the staging area. Charge the address operands of the selected stores. A VSTORE can cover several words using one supplied base. Restore any overwritten memory required by the program's contract. The observed 56 stores and eight reloads measure the traced payload operations. They exclude address setup and any final restoration. The number of uses does not predict a cycle saving.

There is a separate opportunity when only a few lanes of the result are observable. On the same native 889 program, the tested single-lane selection rewrite eliminates two broadcasts at the existing issue dates. The broader sparse rewrite saves 39 arithmetic lanes on a complete tape when it can spend one more FLOW issue and one ALU issue. A conditional shared-staging composition reaches 51,590 arithmetic lanes, but requires 32 externally supplied R7 vectors and exceeds scalar ALU capacity at 860 by 126 operations. [Single-lane compiler pass](https://github.com/jmalicki/anthropic-perf-eval/pull/778) · [Shared-staging measurements](https://github.com/jmalicki/anthropic-perf-eval/pull/779)

The full eight-store implementation already exposes a timing constraint. On the native 889 calendar, even with a restored bank and all eight existing address values, the tested reload needs an additional bundle. Testing the seven-store form therefore requires charging the LOAD port and the availability of a correctly placed scalar. [Eight-store calendar study](https://github.com/jmalicki/anthropic-perf-eval/pull/774)

## Reproduce

From the repository root, populate the local public kernel cache using the manifest above, then run the following command. The native tape is tracked in this repository.

```sh
PYTHONPATH=. python docs/research/reference-stage-gap/select_suppliers.py artifacts/public-kernels
```
