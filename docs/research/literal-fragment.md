# Literal semantic-fragment baseline

The baseline interprets straight-line semantic statements and lowers the same statements to native ISA bundles. The compiler uses one fixed encoding per operation, first-fit scratch allocation, and adjacent coissue in declaration order. It coissues only when engine capacity and physical scratch dependencies permit it. Stores issue alone to preserve sequential memory effects. No donor tape, schedule, or optimization solver is required.

## Warm 880 packet

Four ready pointers name readable eight-word memory windows. Their first three words are the left child, right child, and parent. The four results are pairs `X[i] = S[i] ^ memory[P[i]+2]` and `C[i] = memory[P[i]+B[i]]` with ready u32 states `S` and Boolean predicates `B`. Windows may overlap or share a base. Memory is immutable and scratch outside the live-outs is dead at exit.

The program uses the matched 39-word compact scratch layout. The stride-two port bases for `P/S/B/X/C` are `31/8/15/32/23`. The canonical reference declares two logical word reads per lane at `P+2` and `P+B`, with address arithmetic and one XOR. Its executable memory contract identifies only the selected child and the parent as semantic inputs. It permits speculative reads within each eight-word window. The separate packetized ablation emits one native eight-word load per lane and accounts for all eight physical scratch writes.

| Program | Full cycles | Half cycles | ALU/VALU/LOAD/STORE/FLOW issues |
| --- | ---: | ---: | --- |
| Literal logical-word baseline | 12 | 12 | 8/0/8/0/4 |
| Literal packetized baseline | 8 | 8 | 4/0/4/0/4 |
| Retimed donor | 5 | 5 | 4/0/4/0/1 |
| Independent synthesis | 4 | 5 | 10/0/4/0/2 full, 4/0/4/0/4 half |

These figures characterize the fixed compiler pipeline and the scope of the published donor and synthesis results. The packetized baseline uses four serial packet/consumer pairs with the XOR and select coissued. Both baseline cycle counts are executable upper bounds.

## Direct-cover store

Eight lanes start with `H`, `L`, and `R` and produce `X[i] = H[i] ^ ((H[i]&1) ? R[i] : L[i])`. The memory live-out writes the ready eight-word vector `Q` at `base - 1 + (H[0]&1)`. All other memory words retain entry values. The compiler emits one native vector store of the contiguous input, charged after scalar route evaluation and address formation. This program takes 27 cycles for each profile, issuing 17/0/1/1/9 slots. The direct-cover contract is separate from the 861 donor memory handoff.

Each baseline entry point defaults to 4,096 Machine replays per issue profile. The packet sampler covers every combination of predicate bits with disjoint, identical, and overlapping windows. The store sampler covers both target branches. Replay checks declared scratch outputs and the entire final memory image using the interpreter. It checks the simulator's per-bundle addresses and final memory against the executable fragment memory contract as well. Regression tests cross-check each fixture against its closed-form transfer, perturb every word outside the semantic input address union for warm cases, and verify that the canonical reference loads only semantic inputs.

```sh
python -m scripts.research.literal_fragment warm-word
python -m scripts.research.literal_fragment warm-packet
python -m scripts.research.literal_fragment bank-handoff
python -m pytest -q tests/test_literal_fragment.py
```
