# Ordered STORE ties in native scheduling

`--allow-ordered-store-ties` allows two potentially overlapping STOREs to share a bundle when their order within the bundle agrees with SSA program order. It applies to scalar STOREs and VSTOREs whose full windows fit a bounded region of the native shape on both ABIs. A VSTORE with a potentially faulting suffix retains its strict edge. Header and unbounded ExtraRoom stores retain strict edges as well. The switch is off by default. Straight-line SSA without structural alternatives is eligible. The compiler keeps the original precedence in a program with a pause, branch, halt or debug print.

Both machine implementations read memory and scratch at the start of a bundle and buffer each whole-word store. The second STORE slot replaces the first slot's buffered value at any shared address. Consequently, assigning an overlapping pair to an ordered bundle produces the same final memory as issuing the stores in separate cycles. This holds for every pair of runtime addresses, including partial vector overlap. An intervening load that can read a word written by the first store and overwritten by the second retains its strict RAW from the first store and weak WAR to the second store. That gives the stores a cycle of separation and lets the load observe the intermediate word before the second STORE commits.

The dependency pass marks only real main-memory WAW edges between two STORE ops. It does this before adding packet scratch hazards. The CP-SAT rows use the edge's zero latency, and the greedy scheduler can try a newly ready ordered STORE in the same cycle. The common lowering verifies the actual STORE identities, cycles and order in the slot list. The Python emitter appends these slots in that order. Schedule JSON exports these edges with kind `waw` and latency zero.

## Measurements

A reduced program emits a VSTORE followed by an overlapping scalar STORE and a final read. Native CP-SAT proves a four-cycle schedule with the ordered tie versus five cycles with strict WAW. Inserting a read between the stores proves five cycles in both arms. Greedy places the pair together only in the first case. The lowering test reverses the lowered slots and verifies that the validator rejects the result. A separate test keeps the strict edge when either the region is unbounded or the full VSTORE could fault after committing a prefix.

| Ordinary kernel | Strict greedy | Ordered greedy | Same-cycle alias pairs in ordered SSA |
| --- | ---: | ---: | ---: |
| Height 7, batch 256, eight rounds, one bank site | 906 | 906 | 6 |
| Same shape, two bank sites sharing a sink | 906 | 906 | 16 |
| Published height-10 graded 890 recipe | 890 | 891 | 0 |

At the two reduced-bank configurations, both machines execute bundles in which the two STOREs write different values to the same physical address. Each compared tape produces the reference Values and each strict/ordered pair finishes with identical full memory for seeds 7, 123 and 9241 under both header layouts. The 890 recipe replay also preserves full memory for those samples. The ordered 891 points reduced peak live scratch from 1,504 to 1,485.

For the height-7 cases, the native single-worker CP-SAT comparison requested two deterministic units per arm. All four runs exhausted the deterministic budget with a feasible 907-cycle tape and a lower bound of 604 on their respective candidate models. The observed consumptions were 2.000573 and 2.000176 for strict and ordered single-bank, and 2.000278 and 2.000650 for strict and ordered shared-bank. The returned tapes in these runs use separate cycles for every ordered WAW pair. The one-cycle gain is proved for the reduced mixed-width STORE program. No whole-kernel gain was observed in these controls.

## Reproduce

Build the native extension from this checkout with the CP-SAT feature. Run the Rust controls and use the repository solver slot for CP-SAT. Each comparison writes the two emitted tapes and their schedules to a fresh directory, and prints cycle counts, issued ties, physical conflict counts and replay digests.

```sh
./scripts/test.sh rust-shallow ordered_store_slots
script=docs/research/ordered-store-ties/compare.py
PYTHONPATH=. python "$script" single "$out/single-greedy"
PYTHONPATH=. python "$script" shared "$out/shared-greedy"
PYTHONPATH=. python "$script" graded890 "$out/graded890-greedy"
PYTHONPATH=. python "$script" single "$out/single-cp" --cp
PYTHONPATH=. python "$script" shared "$out/shared-cp" --cp
```
