# Cold typed composition through D10 and final Values

The executable control builds cold frame-safe packets for two, four, or 32 groups in the 256-item native memory layout. It starts from the actual header and Values array, with zero initial Indices. It computes all 16 rounds for the chosen items. Its scratch allocator reuses stale word addresses while keeping their writer identities distinct.

| Groups | Prehash words checked per input | Packet reloads | Indirect pair choices | Executed bundles, seven / eight header words |
|---|---:|---:|---:|---:|
| 2 | 256 | 32 | 8 | 901 / 925 |
| 4 | 512 | 64 | 16 | 1,739 / 1,787 |
| 32 | 4,096 | 512 | 128 | 13,471 / 13,855 |

Each row passed nine full-u32 inputs per layout. Both 32-group runs collectively exercised all 64 ordered operand keys. The 32-group image needs 944 addressed scratch words. Its 128 pair dispatches each execute one two-bundle case, then rejoin the common path.

The R4 interface supplies the full lazy state. The signed offset is formed directly with OR against `0xfffffffe`. D5 prepares the encoded root, both D6 children and the four D7 addresses from the raw tree. D5 and D7 store and reload actual width-eight records in a disposable Index ring. The audit verifies that every reload reads its own logical group, lane and epoch. For 32 groups, later groups reuse an Index tile only after both earlier record epochs have been read. This terminal native framing uses selected per-item records built from the raw tree. It replaces the archived donor's bulk table preparation with cold staged writes.

The D7 anchor follows the donor representation `1022 - 4*j`. Native common hash arithmetic produces the lazy state. D8 and D9 each use one C5 correction for the consumers that require true state. The D9 read uses the frozen-coordinate window start `i9 + 4`. The D10 address is `2*(i9 + 4) + true_bit`, so the native endpoint on eight-word layout consumes lane 1 without changing that address. The verifier follows the original raw-memory version to every D9 and D10 selected payload and checks the exact D10 hash result before wrapping. [Native state and D10 endpoint evidence](d5-d9-boundary.md)

The R14 lowering selects actual scratch operands through a 64-case shared-PC switch for each lane pair. A case produces the two raw nodes and four children in scratch. The R15 prehash selects between the corresponding child ports. At each join the verifier checks that the reached scratch versions came from a legal case writer, verifies the actual key against the independent reference walk, and then checks both children. The terminal cases use scratch copies instead of the 861 tape's protected writes and relocated reloads. The comparison to the 860 envelope therefore uses a different late lowering.

All memory effects are writes to the disposable Index tiles or selected final Values. The replay compares the full remaining memory image and records actual address bounds for physical LOAD and STORE slots, including overread lanes. The tests use separate machine and reference execution and include random padding after Values. These are sampled checks for the fixed-shape, zero-index workload. The simple streaming calendar is an executable interface and frame control. The [Stage 1 budget](stage1-boundary-selection.md) prices different code and has separate phase and frame obligations.

## What the evidence suggests

The narrower R4 cover is the stronger composition candidate in the current menu. It preserves the native D10/output boundary and has more than 200 arithmetic lanes after startup and the isolated late redirect. The broader literal-redirect cover leaves one lane on its compatible eight-word binding. This comparison applies to the priced retained tapes. It gives no budget credit for the cold prototype's record preparation or scratch copies.

The cold Index ring demonstrates that exact raw records and case outputs can have a protected frame with tight enough ownership to reuse storage across groups. Its sequential reuse does not establish that the same footprint fits when groups overlap in a fast schedule. A stronger construction still needs frame-preserving D5/D7 production at the priced boundary, a version graph for the overlapping calendar and phase-aware placement of the actual hash and late work. The observed live-word peak of the archived donor makes this a useful target for a different memory layout or order rather than evidence that either change suffices.


## Graph and reproduction

`--kernel` writes the actual instruction stream and geometry. `--graph` writes the corresponding concrete input and immediate use contracts. Every instruction is identified by static PC, engine and slot. The `reads` list pairs each physical scratch operand with its reaching writer. The `join_outputs` records give the closed set of concrete case writers accepted for each joined word. The `packet_epochs` identify committed Index record suppliers, and `raw_reads` give the selected payload lane of each D9/D10 LOAD. The `canonical_observations` map prehash, true-state, address and final-payload roles to their versioned physical words.

```sh
python -m scripts.research.cold_typed_region --groups 2 --header 8 \
  --seeds 1 123 9241 0 2 7 17 42 2026 \
  --kernel "$OUT/cold-w8-two.kernel.json" --graph "$OUT/cold-w8-two.graph.json"
python -m scripts.research.cold_typed_region --groups 32 --header 8 \
  --seeds 1 123 9241 0 2 7 17 42 2026
python -m pytest -q tests/test_cold_typed_region.py
```
