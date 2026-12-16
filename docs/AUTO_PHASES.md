# Automatic selection before greedy scheduling

The three switches are independent and off by default. Run the full search from a release build of the scheduler with the `cpsat` feature.

```sh
uv run python generate_ssa_kernel.py --use-greedy --auto-phase1 --auto-phase2 --auto-phase3 \
  --validate --output-json auto.schedule.json --save-kernel auto.kernel.json
sh scripts/check_upstream.sh --strict --kernel auto.kernel.json
```

For a cumulative ablation, run the following under the project's build slot. Omit any phase or use its explicit `--no-auto-phaseN` spelling to disable it. For example, compare `--auto-phase1 --auto-phase3` against the last arm to isolate Phase 2.

```sh
uv run python scripts/run_ablation.py --rounds 16 --batch-size 256 \
  --shared-args="--use-greedy --execution-contract graded --memory-contract frame-preserving" \
  --arm baseline --arm "basic:--auto-phase1" \
  --arm "bands:--auto-phase1 --auto-phase2" \
  --arm "chains:--auto-phase1 --auto-phase2 --auto-phase3" \
  --validate --fail-on-validation-error --output auto-ablation.json
```

## Full benchmark on 2026-12-16

One cumulative run on the changes based on `455ae31d9`, with 16 rounds, batch 256, height 10, graded execution, frame-preserving memory and values-only output. Intermediate scores come from the winning native trial in each phase. The compiler rebuilt and validated the final winner.

| Enabled | Simulator cycles | Scheduled ticks | Native trials including incumbent | Early CP-SAT deterministic units in this phase |
|---|---:|---:|---:|---:|
| Baseline within Phase 1 | 1,990 | 2,005 | 1 | 0 |
| 1 | 1,088 | 1,088 | 56 | 0 |
| 1 + 2 | 893 | 893 | 7 | 0.009654 |
| 1 + 2 + 3 | **884** | **884** | 13 | 0.025430 |

Phase 1 retained 42 scratch-feasible candidates. Phase 2 ranked 63 unplaced programs. Phase 3 ranked 97 and selected a child-first record chain at depths 3, 5 and 7, raw roots, strided reads and form B at all 32 matched address sites. The model's leading proposal estimated 880 with 22 full-bias sites. Greedy placed that variant in 905 cycles and the same implementation without full bias in 884. This illustrates why the model only proposes placements.

The final instruction list has SHA-256 `9092f55a56845bdaf21a923716f0585a9c3a864caa713403e831c424320cadf6` using compact JSON in emitted order. It passed symbolic dataflow replay, reference validation and frame checks on both header layouts. The strict upstream harness confirmed 884 cycles, correctness and all eight speed thresholds.

## What each switch adds

1. **Basic representations** (`--auto-phase1`). The compiler tries both index forms, both hash forms, and seven cached access variants (standard, then bits, bits-flow and Möbius with index or path bits). It uses the caller's scheduling policy and a wavefront policy with round barriers removed, unlimited groups in flight, stagger 9, final loads last, split shifts, inflation threshold 0.95 and at least ten justification iterations. The default input produces 56 distinct trials. This phase uses greedy only.
2. **Packet bands** (`--auto-phase2`). The native layout generator checks available memory, batch, tree and visit counts. The compiler offers shallow and deep layouts with their available pointer carries, bank, strided readout and cleanup variants. It compares bits and bits-flow caches. The original program remains eligible.
3. **Connected records** (`--auto-phase3`). The compiler follows real hash, path and load operands in the ordinary SSA. It enumerates adjacent record chains with compatible memory leases and verifies setup-to-lookup dependencies. The alternatives combine field order, strided or plain readout, address carry, raw or adjusted roots, two-bit paths, and matched address forms. Phase 3 starts discovery on the ordinary input even when Phase 2 won. The previous winner remains the first greedy trial.

The packet phases use the scheduling policy selected by Phase 1, or the caller's policy if Phase 1 is off. They require untraced graded execution. The current packet candidates target depth-three caches and values-only output. Full output retains the ordinary build. The packet families use mirrored path-bit addressing and merged hashes. The chain matcher starts with bits-flow. The search compares complete compiler-generated implementations, including their shared setup, without a saved plan, an address map from a previous run, or a target cycle count.

## How to interpret a result

Phases 2 and 3 each run a separate small CP-SAT model on costs from unplaced programs. Each model chooses a compatible implementation and prices the aggregate constant and select encodings, mandatory engine work, pooled arithmetic, critical path and head/tail demands. For record chains it also prices a count of full-bias addresses, charging shared broadcasts per round. Eligible sites are tried in round/group order. The original address implementation is also scheduled. Address forms A/B/C are offered uniformly across matching sites. Mixed per-site forms, arbitrary record layouts and all possible rewrite orders remain outside this finite search.

`--auto-shortlist` defaults to six distinct proposals per packet phase. `--auto-dtime` defaults to two deterministic units **total per packet phase**, shared across successive solves. It excludes SSA enumeration, native greedy builds and validation. The Python solver runs in a child process to keep the two OR-Tools libraries separate. A proposal estimate can be optimistic or pessimistic. It is never an exclusion or a proof about the final schedule. When no proposal is available the previous program survives.

All placements use the native greedy compiler. A scratch refusal discards only that trial. Ties keep the first candidate, starting with the caller's build. Only the overall winner is rebuilt with the requested export and validation. The switches do not invoke a scheduling solve, physical retiming or tape passes.

The scheduler JSON contains the effective options and `run_options.auto_baseline` for the original values of varied fields. Each enabled `run_options.auto_phaseN` contains a zero-based `selected` index and `trials` with option changes relative to the original caller. The packet reports include their complete catalogue, refusals, proposals, solver status and consumed deterministic time. Read `trials[selected].cycles` for simulator cycles. The ablation runner reports `simulator_cycles` separately for successful arms and compares them when available. Its `makespan` field measures scheduled ticks and may differ if the tape has empty or pause bundles.
