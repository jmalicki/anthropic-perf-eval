# The memory dependences in the fixed 881-cycle bound

The [pinned 881-cycle tape](README.md) has instruction-list SHA-256 `b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e`. Rebuilding both header layouts isolates a one-unit obstruction to 880 cycles using scratch read-after-write edges and eight STORE-to-VLOAD edges. All eight edges can end at a single VLOAD. This works independently for each of the 256 destination VLOADs.

| Retained edges | Minimum priced work | Priced capacity |
| --- | ---: | ---: |
| Scratch RAW | 52,565 | 52,572 |
| Scratch RAW plus all STORE-to-LOAD flows in the pinned lift | 52,581 | 52,572 |
| Scratch RAW plus eight edges into one VLOAD | 52,573 | 52,572 |
| Either tested single-VLOAD support with one of its eight edges deleted | 52,572 | 52,572 |

The two supports at ticks 102 and 767 are inclusion-minimal under their single-edge tests. The all-destinations check establishes sufficiency for the other 254 supports. The global minimum over all supports and price vectors remains open.

| STORE issue tick | Physical op ID | Words written relative to `indices_p` |
| ---: | ---: | --- |
| 56 | 1176 | 192–199 |
| 57 | 1204 | 216–223 |
| 58 | 1220 | 200–207 |
| 60 | 1261 | 232–239 |
| 60 | 1262 | 208–215 |
| 61 | 1291 | 224–231 |
| 61 | 1292 | 240–247 |
| 64 | 1357 | 248–255 |

## Value dependence and forwarding

Each STORE initializes an eight-word portion of a prefolded packet table. The selected eight blocks replace zero-valued initial index words. The live VLOAD lanes can select each block on some input. On each header, the saved witnesses cover all eight producers at the tick-102 VLOAD and again at the tick-767 VLOAD. Replacing a single genuinely read word with its prior zero value changes a final output in each replay. Each of the 16 displayed arcs is individually implied by another positive-lag path in the full physical graph. A transitive reduction can remove such an arc without removing the live value dependence or relaxing its order.

Of the 256 destination VLOADs, 245 use only lanes 0–2 before those scratch lanes are overwritten. Seven also use lane 7, three also use lane 6, and one also uses lane 5. Dropping loaded lanes that are overwritten before any scratch read leaves all 2,048 selected STORE-to-VLOAD pairs. Original STORE operand lanes have already been overwritten at these reloads, so forwarding their original physical registers does not recover the stored version.

There is a different forwarding choice. For all 128 aligned rows, let `r` be the logical row selected by the VLOAD and `p = 127 + r`. The first three words at `indices_p + 120 + 3r` are

```text
(tree[2p + 1] XOR K, tree[2p + 2] XOR K, tree[p] XOR K)
K = 0xb55a4f09
```

The checker proves this equality over bitvectors on both headers, checks that the 384 cells have one stable initialized version, and checks that the original tree remains immutable through the last destination. The two child words are consecutive. The parent word lies outside their vector window.

A compiler can offer a VLOAD on the immutable children and a scalar LOAD on the immutable parent, followed by the common fold on the live words. It can reuse the logical parent selector instead of decoding a physical packet pointer. This replacement can eliminate the staged STORE-to-LOAD flows for the 245 first-three-only reloads. The other 11 require a wider forwarding plan or the existing packet load. The alternative adds one LOAD per replaced packet before removing any now-unused preparation. Its scheduling cost and final write footprint must be evaluated with the rest of the kernel.

Changing just a few destinations leaves other single-VLOAD supports. Breaking every displayed support by editing only these direct edges, while preserving the scratch RAW graph and price vector, requires an edit for each destination. A new encoding may instead change a shared producer, its lifetimes, or other dependence rows.

## Reproduce

The [support manifest](memory-flow-support.json) pins physical op IDs, the immutable packet geometry and seeds for the two single-VLOAD supports. The optional all-destinations check replays every disjoint support separately.

```sh
study=docs/research/881-constant-issue
uv run python scripts/build_slot.py run --slot any-build --who 881-memory-flow \
  --purpose 'check pinned memory versions and reduced 880 proof' --minutes 8 -- \
  uv run python -m scripts.research.retiming_memory_flow \
  "$study/kernel.json.gz" "$study/target-880.json" "$study/memory-flow-support.json" --all-destinations
```
