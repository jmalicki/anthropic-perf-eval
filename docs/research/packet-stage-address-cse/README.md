# Reuse packed lane addresses in packet setup

Sixteen address definitions can each supply a D5 packet lane and a D7 setup store on the protected native anchor recipe. The affine address pass now retains a directly defined assembly member as a possible representative. If a suitable standalone definition occurs earlier, it can write the assembly member at its original position and continue supplying its earlier readers. Both paths preserve the existing VLOAD and VSTORE operations, footprints and order. Ordinary dataflow and scratch allocation charge the longer lifetimes.

The native recipe restores D3 in the tree, stages D5 at Indices offsets [0,128), and stages lookbehind D7 records at Indices-relative offsets [128,512). The stored rightmost pointer in D5 row p is `I+132+12p`. D7 setup stores are at `I+128+8k`. The formulas agree for the 16 odd D5 rows on both headers. The compiler uses canonical affine address facts and SSA users to discover equivalence. The offsets and record sizes appear only in this measurement.

On the stock tape, the 16 anchor definitions are all ready before their matching D7 stores, but their original scratch slots have already been overwritten. The old affine pass chooses an even earlier initial Values load address for 11 of the D7 stores and leaves the D5 assembly writer separate. Allowing existing assembly members to represent addresses handles the other five. Binding the 11 initial-load addresses to the corresponding assembly destinations removes the remaining duplicates. The 16 final definitions serve 16 assembly inputs, 27 VSTORE pointer uses, 11 VLOAD pointer uses and 10 scalar ADD uses.

| Wavefront arm | Cycles | Peak scratch | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Stock protected anchor | 888 | 1,266 | 52,959 | 1,666 | 828 | 102 |
| Existing address CSE | 888 | 1,265 | 52,928 | 1,666 | 828 | 102 |
| Also use earlier assembly members | 888 | 1,306 | 52,923 | 1,666 | 828 | 102 |
| Also coalesce earlier definitions into assembly members | 888 | 1,375 | 52,912 | 1,666 | 828 | 102 |
| Ordinary reserve with address CSE | 883 | 1,243 | 52,625 | 1,655 | 861 | 95 |

The final protected encoding exceeds 880-cycle arithmetic capacity by 112 lanes. All schedules in the table passed native physical-to-SSA verification, reference output and the protected frame on both ABIs. The ordinary reserve control has the same tape under the old and new address CSE. The independently checked pooled 880 physical incumbent also preserves the header and tree, and is a separate offline retiming result. [Pooled native tape](../packed-pooled-880/README.md)

## Admission

The pass requires an earlier live and uniquely defined scalar with the same header-relative address modulo 2³². A packed source must be a direct scalar definition of an assembled vector, with neither an implicit vector definer nor a scheduler temp alias. Deletions preserve all packed lane identities. The retargeting case also requires a pure earlier standalone ADD, a VSTORE that reads the assembly member as payload, and a later duplicate used as a VSTORE pointer. The pass preserves explicit readers through SSA rebinding and computes fresh dependencies through the existing surgery path. A discarded address may lose only total computations outside the replacement's mandatory ancestry. That check follows assembled lanes and the numeric producer tags used by alternative constant encodings. Every matching tagged producer must be a typed scalar literal, including any explicit producer tagged zero. Tests preserve memory before a division-by-zero or out-of-bounds load, including when another reader keeps the failing computation live. An additional test keeps the old packet dependency when a potentially trapping computation precedes a literal with the same numeric tag.

The measurements compare paid ordinary compiler schedules with and without the address pass. The existing solver address-binding representation covers a load address read from a previously loaded VLOAD field. A store operand bound to a produced assembly lane would need an equivalent optional-address contract and conditional scratch lifetime constraints before the solver could select it per site.

## Reproduction

Build the release native extension from this checkout and use the project's Python environment.

```sh
study=docs/research/packet-stage-address-cse
out=$(mktemp -d)
PYTHONPATH=. python "$study/measure.py" "$out/stock" --without-cse
PYTHONPATH=. python "$study/measure.py" "$out/shared"
PYTHONPATH=. python "$study/audit.py" "$out/stock/result.ssa.json" "$out/stock-addresses.json"
PYTHONPATH=. python "$study/audit.py" "$out/shared/result.ssa.json" "$out/shared-addresses.json"
```
