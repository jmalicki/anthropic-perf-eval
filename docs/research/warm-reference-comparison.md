# Matched warm packet comparison

The executable semantic reference, pinned public 880 donor fragment, and optimized
alternative execute from identical entry scratch and memory on the frozen `Machine`.
The four pointers, four parent words, four Boolean predicates, and eight observable
outputs use the same compact 39-word physical mapping in all four programs.
The scalar reference reads the selected child and parent words. Each packet
implementation reads the union of four eight-word packet windows. All perform no stores
and leave the full memory image unchanged. The explicit `FragmentMemory` frame
checks the access permissions and final image, while the semantic evaluator checks
all eight outputs. Initial scratch is randomized identically for all programs. Scratch outside
the ports is available as temporary storage.

| Program | Full capacity | Half capacity |
| --- | ---: | ---: |
| Literal scalar-word reference | 12 | 12 |
| Packetized literal reference | 8 | 8 |
| Public fixed-encoding donor | 5 | 5 |
| Optimized alternative | 4 | 5 |

The table measures fragment cycles. The literal compiler produces a deterministic baseline. Donor and optimized
schedules are independently solved, with matching compact ports and footprint.
The test exercises all 16 predicate combinations with distinct, identical, and
overlapping packet windows, and compares machine execution for 64 seeded entries per profile. The CLI
default runs 4,096 entries per profile. For each entry, readable memory outside the semantic inputs
is also perturbed and all outputs rechecked. A separate Z3 test checks values and
read permissions for arbitrary input words, scratch, and aliased pointers using
one shared symbolic memory. The packet windows must be valid, and the four
predicates must be Boolean. The optional local donor capture is checked against
the fixture's pinned program hash.

Run from the repository root with dependencies installed.

```sh
python -m scripts.research.compare_warm_reference --cases 4096
python -m scripts.research.compare_warm_reference /path/to/880.kernel.json --cases 4096
PUBLIC_880_TAPE=/path/to/880.kernel.json python -m pytest tests/test_compare_warm_reference.py
```
