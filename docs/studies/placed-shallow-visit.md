# Removing a shallow packet visit after native placement

An opt-in backend can remove one mandatory round-14 vector load from the strict 883 tape and from its retimed 882 descendant. The full programs still execute in 883 and 882 cycles. The change spends eight scalar ALU and six FLOW slots on each standard execution, including runtime layout checks and termination. It saves one LOAD and leaves VALU and STORE issue unchanged.

| Tape | Cycles | LOAD | ALU | VALU | FLOW | STORE | New scratch extent | New static bundles |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Native reserve control | 883 | 1,655 | 10,471 | 5,273 | 861 | 95 | | |
| Native reserve with CFG region | 883 | 1,654 | 10,479 | 5,273 | 867 | 95 | 1,339 | 3,619 |
| Retimed control | 882 | 1,654 | 10,489 | 5,269 | 860 | 95 | | |
| Retimed with CFG region | 882 | 1,653 | 10,497 | 5,269 | 866 | 95 | 1,536 | 3,619 |

## Selection and execution

The backend matches a round-14 XOR, its source VLOAD, the corresponding row of a demanded packet select, and the round-15 XOR. It follows physical reads through the straight-line program to exclude any other observable use of that load. A finite-word interpreter evaluates the prefix over arbitrary tree and input payloads for each supported header. It requires the target register to have exactly eight admissible addresses and checks every preceding memory write. The 24 cached words must come from exactly three initial vector stores with no later mutation before the packet read.

The program reuses the original scalar packet address as the indirect PC. In the frozen layout the eight entries are at 2,054 plus three times the record number. Each local-layout entry is one bundle higher. The entry issues the original background bundle and jumps to its record-specific continuation. That continuation XORs the cached record's node directly. A later conditional jump picks its left or right child, whose XOR uses the cached child directly. All paths rejoin the original continuation. This preserves the calendar of unrelated slots.

The compiler extends the original scalar/vector scratch versions through their new uses. The 883 calendar has room to move the affected components above its original high-water mark. The 882 calendar needs a fresh allocation of the tied components within 1,531 words to leave five guard words. Every original reaching scratch read is verified after allocation.

CP-SAT compares the original tape and the feasible issue placements, with a deterministic budget. An input price specifies how many scalar arithmetic or FLOW slots a saved mandatory LOAD is worth. The default price preserves the control. At price 15 the solver chose group 21, lane 2, on both inputs from 30 offers. The 883 layout uses a guard in cycle 748, indirect entry at 765, child decision at 811 and a return in cycle 854. The corresponding cycles on the 882 layout are 747, 764, 810 and 853. Both choices were OPTIMAL at 0.00000513 deterministic time. This is an optimal choice among this lowering's offers.

## Scope and validation

The native build contract is 16 rounds, 256 items, a 2,047-node height-ten tree and three-word shallow records. The runtime guard checks the forest base and adjacency of forest, index and value arrays. Unsupported layouts follow the original recolored machine suffix. Both controls and candidates were checked in 136 executions each, spanning both machine implementations, all 32 direct target/child combinations, and layouts with shifted headers or nonadjacent value arrays. All candidate final memory matched the corresponding original. Both standard layouts and the shifted-header fallbacks produced the reference output. Deliberately moving the values away from the indices violates the existing native plan's adjacency assumption, and its original reference mismatch was reproduced by the fallback.

Both selected tapes passed the frozen correctness tests, all speed thresholds, and the sampled frame check. The dispatch is a LOAD-for-ALU/FLOW trade at fixed cycles. Its legal cases do not supply the other reductions needed to reach 859.

## Reproduction

Use a placed SSA and its exact machine image from the native reserve pin. The command writes the selected standalone machine image and a JSON receipt. An input with a different issue multiset is rejected.

```sh
python scripts/build_slot.py run --slot S --who native-visit --purpose "price and replay placed CFG regions" --minutes 5 -- python -m scripts.research.native_visit_lowering original.ssa.json original.kernel.json --load-price 15 --output artifacts/visit
sh scripts/check_upstream.sh --strict --kernel artifacts/visit/kernel.json
```

The 882 study starts from the guarded scratch recoloring, singleton shift split and explicitly substituted slot in the physical assignment. The adapter reconciles the original native tuple, the pre-guard arithmetic tape, the guarded tape, the scheduling graph and the final assignment. It verified 145,999 scratch read versions and bound 18,254 native ports. The other 113 physical slots remain opaque to typed matching. Its output records the surviving native source roles and all issued slots separately.

```sh
python -m scripts.research.rebind_native_visit_ports original.ssa.json original.kernel.json calendar-unit.kernel.json both883.kernel.json both883.graph.json affine-flow-882.assign.json affine-flow-882.kernel.json artifacts/882.binding.json
python scripts/build_slot.py run --slot S --who native-visit --purpose "price and replay retimed CFG regions" --minutes 5 -- python -m scripts.research.native_visit_lowering artifacts/882.binding.json affine-flow-882.kernel.json --load-price 15 --output artifacts/visit882
```
