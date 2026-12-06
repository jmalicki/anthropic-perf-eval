# Reuse packed lane addresses in packet setup

Sixteen address definitions can each supply a D5 packet lane and a D7 setup store on the protected native anchor recipe. The affine address pass now retains a directly defined assembly member as a possible representative. If a suitable standalone definition occurs earlier, it can write the assembly member at its original position and continue supplying its earlier readers. Both paths preserve the existing VLOAD and VSTORE operations, footprints and order. Ordinary dataflow and scratch allocation charge the longer lifetimes.

The native recipe restores D3 in the tree, stages D5 at Indices offsets [0,128), and stages lookbehind D7 records at Indices-relative offsets [128,512). The stored rightmost pointer in D5 row p is `I+132+12p`. D7 setup stores are at `I+128+8k`. The formulas agree for the 16 odd D5 rows on both headers. The compiler uses canonical affine address facts and SSA users to discover equivalence. The offsets and record sizes appear only in this measurement.

On the stock tape, the 16 anchor definitions are all ready before their matching D7 stores, but their original scratch slots have already been overwritten. The pre-guard study at `3b5e7602` coalesced all 16 matches. Five used the existing assembly member and eleven bound an earlier initial Values load address to the assembly lane. Its shared definitions served 16 assembly inputs, 27 VSTORE pointer uses, 11 VLOAD pointer uses and 10 scalar ADD uses. The current guard requires a bidirectional fault-order proof before sharing and admits the same sixteen matches.

| Wavefront arm | Cycles | Peak scratch | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Stock protected anchor | 888 | 1,266 | 52,959 | 1,666 | 828 | 102 |
| Existing address CSE | 888 | 1,265 | 52,928 | 1,666 | 828 | 102 |
| Earlier assembly members (pre-guard) | 888 | 1,306 | 52,923 | 1,666 | 828 | 102 |
| Both sharing directions at `3b5e7602` (pre-guard) | 888 | 1,375 | 52,912 | 1,666 | 828 | 102 |
| Protected at `304835be` (first numeric-tag guard) | 888 | 1,271 | 52,925 | 1,666 | 828 | 102 |
| Protected at `e97d5d96` (symmetric guard) | 888 | 1,266 | 52,959 | 1,666 | 828 | 102 |
| Protected at `12b50625` (proved header extent and uniform tags) | 888 | 1,375 | 52,912 | 1,666 | 828 | 102 |
| Ordinary reserve (historical CSE) | 883 | 1,243 | 52,625 | 1,655 | 861 | 95 |
| Ordinary reserve at `e97d5d96` | 883 | 1,224 | 52,655 | 1,655 | 861 | 95 |
| Ordinary reserve at `12b50625` | 883 | 1,243 | 52,625 | 1,655 | 861 | 95 |

All schedules in the table passed native physical-to-SSA verification, reference output and the protected frame on both ABIs. The first numeric-tag guard admitted three of the sixteen protected matches. The symmetric guard admitted zero on both full inputs. Its protected tape is identical to stock. The ordinary reserve run kept its 883 cycles and retained 30 arithmetic lanes that historical CSE removed. With the header extent and uniform tag proved, both full tapes at `12b50625` are byte-identical to their historically shared equivalents. The independently checked pooled 880 physical incumbent also preserves the header and tree, and is a separate offline retiming result. [Pooled native tape](../packed-pooled-880/README.md)

A diagnostic build of `e97d5d96` printed the first guard rejection for
each attempted comparison and reproduced both machine tapes byte-for-byte.
The protected run had 31 first rejections at the typed header VLOAD and
five at a tagged broadcast of a typed scalar literal. The ordinary run had
30 first rejections, all at the same header VLOAD. This is a count of first
rejections. A comparison can have other rejecting ancestors.

## Admission

The pass requires an earlier live and uniquely defined scalar with the same header-relative address modulo 2³². A packed source must be a direct scalar definition of an assembled vector, with neither an implicit vector definer nor a scheduler temp alias. Deletions preserve all packed lane identities. The retargeting case also requires a pure earlier standalone ADD, a VSTORE that reads the assembly member as payload, and a later duplicate used as a VSTORE pointer. The pass preserves explicit readers through SSA rebinding and computes fresh dependencies through the existing surgery path. Consumers may gain or lose only total computations outside the shared mandatory ancestry. That check follows assembled lanes and the numeric producer tags used by alternative constant encodings. Every matching tag must come from a typed scalar literal or its uniform broadcast, including any explicit producer tagged zero. The exact read of the first eight heap words is total only when the declared layout guarantees an eighth physical word. Pointer facts from that read also require the existing entry-header reaching-definition check. Tests preserve memory before a division-by-zero or out-of-bounds load, including when another reader keeps the failing computation live. An additional test keeps the old packet dependency when a potentially trapping computation precedes a literal with the same numeric tag.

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
