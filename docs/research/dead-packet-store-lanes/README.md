# Fixed physical store-lane elimination

## Compiler stage

`python generate_ssa_kernel.py --physical-dead-store-producers ...` runs the proof after physical scratch allocation and before saving or validating the kernel. SSA dead-code elimination keeps all eight producers feeding a vector store because the store's assembly is one use. The physical pass follows each lane through scratch and memory last writers, so it can remove a pure producer even when other lanes from the same store remain live. Every memory address, write destination and final word must agree on both layouts. The proof checks the full width of each load against the guaranteed memory range. A load whose range cannot be proved observes all previously committed memory, which must also agree before that bundle. The pass preserves the original bundle calendar and records its result and native parent digests in `physical_postpass`.

On the 889-cycle [pooled tape](https://github.com/jmalicki/anthropic-perf-eval/pull/767), the direct VSTORE screen below retired zero issues from 656 candidates. The compiler stage retired one scalar ALU, two VALU, nine FLOW and one immediate LOAD, saving all 17 arithmetic lanes identified in the [store-retirement study](https://github.com/jmalicki/anthropic-perf-eval/pull/771). It kept 2,315 memory events and 768 written words on both layouts. All load accesses were proved in bounds. The resulting instruction SHA-256 is `ec93390cc2695563436845c8fdda772740becb1a08f6f8ddae08be31782cc13a`. All eight whole-memory replays at seeds 1, 67, 123 and 9241 on the two ABIs stayed at 889 cycles.

To apply the same proof to a saved straight-line kernel JSON, invoke `python -m scripts.research.dead_packet_store_lanes INPUT OUTPUT --transitive`. Set `values_only` to `false` in the input to use the compiler stage's full-memory observation. The standalone proof requires matching benchmark shape declarations and a whole-kernel tape without a scratch live-in or live-out contract.

### Partial broadcasts

`--physical-partial-splats` tags individual VBROADCAST and VSELECT result lanes with the same proof. A selected lane can use a scalar SELECT when its original broadcast sources still hold the same reaching values. The pass then retires broadcasts without an observable use. When a broadcast still has a few required lanes, the compiler can issue scalar OR copies in its original bundle if they fit the available ALU slots. Both paths preserve read-before-write behavior and use the existing scratch allocation.

On each 889-cycle tape from #767 and #771, one VSELECT narrows to a scalar SELECT and makes two VBROADCASTs unnecessary. This frees two VALU slots, or 16 arithmetic lanes, without consuming ALU slots or changing the calendar. The other sparse broadcasts stay in the tape. All eight final-memory replays per tape passed on the two ABIs at seeds 1, 67, 123 and 9241. The rewritten digests are `0a13e4c443ce6f9b7e52a432eaa15c0432e7f0c3c59b003f4b42557b824cccb6` and `3dde1aabbbf84ed337a8785124bf1a597cc2d9ec12efd51fd4daf945a5af6d37`, respectively.

For an existing kernel JSON, run `python -m scripts.research.partial_splat INPUT OUTPUT`. Set `values_only` to `false` to match the compiler stage. The generator runs partial splat lowering before dead producer retirement when both are enabled.

### Fixed-address retiming control

With the audited memory order, fixed scratch addresses and synchronous VALU shifting, both the original and the retired tape are infeasible at horizon 888. Both proofs finished before branching and consumed zero deterministic time. The LOAD floor on the original is `118 + ceil(1541 / 2) = 889`. On the retired tape it is `113 + ceil(1551 / 2) = 889`. The available issue slots can be explored by a subsequent scheduler with more freedom.

The two input paths below accept plain or gzipped tapes, either as a list of bundles or a kernel JSON. The second input is the result of the transitive pass above.

```sh
export PYTHONPATH=.:docs/research/interleaved-pooled-retiming:docs/research/scatter-alias-retiming:docs/research/ssa-gather-fields
python - ORIGINAL RETIRED <<'PYTHON'
import sys
from pathlib import Path
from compare import lift
from scripts.research.affine_select_repack import read_json
from scripts.reschedule_kernel import cpsat

for path in map(Path, sys.argv[1:]):
    raw = read_json(path)
    tape = dict(forest_height=10, batch_size=256, rounds=16,
                instrs=raw if isinstance(raw, list) else raw["instrs"])
    graph, _, _ = lift(tape)
    clocks = [op.cycle for op in graph.ops]
    _, _, stats = cpsat(graph, clocks, 4, float("inf"), workers=1,
                        seed=0, valu_shift=True, project_valu_shift=True,
                        log=False, target_horizon=888)
    print({key: stats[key] for key in ("status", "deterministic_time", "branches", "capacity_floor")})
PYTHON
```

## Direct store-operand screen

A packed record can contain a physical word that every later vector load reads and no result uses. The postpass finds scalar ALU definitions whose only readers are VSTORE payload lanes. It follows the reaching scratch versions through complete bundles, excluding every use as an address. Concrete word provenance proposes a set of deletions on two frozen inputs. A second screen replaces every proposed scalar with a distinct arbitrary symbolic word and computes which tags can reach a memory address or protected output. Before emitting any result, both the seven- and eight-word layouts independently replay the original and candidate symbolically. They must agree on the address of every memory instruction, every write destination and every protected final memory word. The `values_only` contract permits residual data in the index array. Other contracts preserve that array too.

The full height-10, 256-item, 16-round input has ordinary three-word D5 records at input offset 408, and four-word D7 records. The first 32 D7 rows borrow the final 128 tree words and restore them before the D10 leaf read. The rest occupy input offsets 0 through 383. D3 is at offset 384. The D7 packet address derives from the preceding D5 record pointer using modular multiplication by the inverse of its three-word stride. At D9, converting the D7 physical pointer to the raw tree coordinate has multiplier one. The four-word D7 layout holds three independently consumed payloads and a padding word.

The source layout emits 128 scalar XORs solely to initialize these unused words. Removing those instructions lowers the arithmetic count from 52,826 to 52,698. Both tapes issue 1,707 LOAD, 861 FLOW and 127 STORE. They both run in 921 cycles on the source calendar. Symbolic checks preserve every memory address and the 640-word write footprint on both ABIs. Exactly 64 disposable index words differ in the final state. All 256 final values and the complete protected frame also agree with the reference on seeds 1, 7, 123 and 9241. The 883-cycle reserve uses 52,655 arithmetic lanes, 1,655 LOAD, 861 FLOW and 95 STORE.

The original pitch-four instruction SHA-256 is `2f1a50ef4c00aa4416143bf7c24202f41c7adebb5ecd8d7956e020f86fc50f1d`. The generic pass examined 792 scalar candidates and retired exactly 128. On the unchanged 883 it examined 656 and retained all instructions; on the public straight-line 864 it examined 600 and retained all instructions. The resulting 128-lane witness is `f9227f61be4fdac8222fa7530a7f4fa19f1276e24249371d98745168efc5b59c`. Changes to other intermediate scratch values and disposable staging memory are permitted by the values-only contract.

Run the postpass on the [original tape](pitch-four.kernel.json.gz) with a new output path. The source compiler prototype is [ad9eaa9c](https://github.com/jmalicki/anthropic-perf-eval/commit/ad9eaa9c). A source-schedule match and all frame checks are independent of CP-SAT performance.

```sh
python -m scripts.build_slot run --slot any-build --who dead-store-lanes --minutes 1 --purpose 'prove and remove unused packet fields' -- python -m scripts.research.dead_packet_store_lanes docs/research/dead-packet-store-lanes/pitch-four.kernel.json.gz /tmp/dead-store-lanes-new.kernel.json
```

### Matched fixed-instruction controls

The original full schedules certify feasibility with the physical scratch addresses, both headers, and four seeds. For a lower bound, retain every original instruction and its scratch RAW/WAR/WAW edges and remove all memory ordering constraints. This admits every legal fixed-address schedule. The padded and pruned tapes both have a 921-cycle scratch critical path. A final STORE cannot issue before tick 920. The reserve has an 882-cycle scratch path and 703 FLOW instructions with at least 180 subsequent clocks, giving a lower bound of 883. Since the original schedules attain these lower bounds, each fixed-instruction optimum is decided. The 128 retired ALUs reduce issued work, while the critical path through the remaining fixed scratch versions still requires 921 clocks.

To repeat the matched fixed-encoding CP-SAT control on each input with one worker, seed 0 and 2 deterministic units, run the driver from the project root. Its upper bound uses the original physical tape and its full reference replays. The CP-SAT result applies to the relaxation.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who store-lane-fixed --minutes 2 --purpose 'compare full fixed physical tapes' -- python docs/research/dead-packet-store-lanes/fixed_control.py reserve.kernel.json docs/research/dead-packet-store-lanes/pitch-four.kernel.json.gz /tmp/dead-store-lanes-new.kernel.json
```

Use the full reserve emitted by the repository's `stage1-graded-883-plan.json`. The checked-in pitch-four archive and the postpass command above supply the two other inputs.

All three CP-SAT runs returned OPTIMAL. The reserve used 0.047827 deterministic units, the padded tape 0.053184 and the pruned tape 0.052693. Each solver incumbent and bound matched the physical VM upper bound shown above.
