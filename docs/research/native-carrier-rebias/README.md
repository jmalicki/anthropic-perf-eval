# Folding a gather translation into an affine carrier

The optional native whole-kernel pass `--cpsat-carrier-rebias` matches a vector carrier `p` formed from a select followed by one or more FMA addends. When a gather uses `t = p+d`, shifting both select arms by `d` produces `t` directly at the last FMA. For each other use `p*s + select(q,C,D)`, shifting both of its select arms by `−s*d` gives the original result with the translated carrier. These equalities hold lane by lane modulo 2³² for arbitrary predicates and scalar palette contents.

The translation can be a vector add or a subtraction of a uniform literal. The compensation scale must also be a uniform literal. The pass checks every selectable constant encoding against its actual first named suppliers and rejects effectful ancestry. Palette arms must be regular broadcasts, but their scalar inputs can be run-time values. Private carrier intermediates and compensation selects must have the matched uses, including any scratch lane aliases. The gather address and compensated results keep their original output VRegs and lane ownership. All memory operations, footprints and ordering edges stay in the program. Unmatched uses, independent ordering and unsupported aliases cause the pass to leave the program as emitted.

The solver receives one guarded group for the compatible sites it matches. Both implementations retain their actual port and scratch demands. An alternate scalar addition and broadcast are shared only if their scalar producer and displacement match. Original producers needed elsewhere remain live. The option declines combinations with earlier alternative groups or incompatible fixed shift and shared-subtraction encodings.

## Reduced native replay

An independent runtime-palette fixture and a two-site fixture replay the original and rebased implementations against direct reference arithmetic on both header layouts. They cover positive and negative offsets, non-Boolean predicates, wrapping products and both operand orders of the compensated multiplication. The full memory comparison includes unchanged header and tree words. An untranslated scalar escape and an explicitly ordered reader each prevent admission. A valid derived literal is admitted, while an incorrect ALU encoding and a correctly valued encoding with a faulting first supplier are rejected.

| Input | Compared scheduler | Original cycles | Rebias cycles |
| --- | --- | ---: | ---: |
| One site, early predicate | Greedy, fixed implementations | 14 | 15 |
| Two sites, early predicate | Greedy, fixed implementations | 19 | 21 |
| Two sites, late predicate | Whole-kernel CP-SAT, original vs open | 32 | 31 |

The matched CP-SAT runs closed their makespan bounds with a cap of two deterministic units per arm, one worker and seed zero. The late predicate permits the shared setup to issue before the carrier becomes ready. The open solve chooses the rebased implementation. It removes five now-unused original vector producers.

The ordinary height-10, batch-256, 16-round graded plan still emits and physically replays at 883. The existing producer rejects changing just the D7 packet to a permanent Tree band while preserving the R7 and R9 carries. Its carry admission currently excludes a Tree-resident target and a non-restored Tree-resident source. The reduced SSA result applies to a graph that already exposes the translated address and does not require that layout change.

```sh
./scripts/test.sh rust-shallow -- carrier_rebias --nocapture
```
