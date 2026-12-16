# Automatic selection before scheduling

The three switches are independent and off by default. The phases screen candidates with greedy scheduling. The final build uses the requested scheduler. Use a release build of the scheduler with the `cpsat` feature and run under a project build slot. To keep the greedy placement, run the following command.

```sh
uv run python generate_ssa_kernel.py --use-greedy --auto-phase1 --auto-phase2 --auto-phase3 \
  --validate --output-json auto.schedule.json --save-kernel auto.kernel.json
sh scripts/check_upstream.sh --strict --kernel auto.kernel.json
```

## Whole-kernel CP-SAT after selection

Omit `--use-greedy` to schedule the winner with CP-SAT. The compiler generates the candidates and the starting schedule from the benchmark input. The final solve needs no external schedule, layout or plan.

```sh
uv run python generate_ssa_kernel.py --auto-phase1 --auto-phase2 --auto-phase3 \
  --cpsat-deterministic-time 60 --cpsat-time-limit 14400 \
  --validate --output-json final.schedule.json --save-kernel final.kernel.json
sh scripts/check_upstream.sh --strict --kernel final.kernel.json
uv run python -m scripts.memory_contract_report --kernel final.kernel.json \
  --contract frame-preserving --layouts all --enforce
```

Only the winner goes through the final scheduler. Automatic selection enables per-lane split-shift hints and defaults to policy-only bounds for the greedy start so the solver can use the winning placement. Explicit `--cpsat-greedy-bounds full` can change that start. `--greedy-full-bounds` applies to both screening and the start. With all three phases off, the usual solver defaults still apply.

By default each packet family gets its own `--auto-dtime` allowance. The final scheduling budget comes from `--cpsat-deterministic-time`. Record the solver's actual `deterministic_time` from the response summary. Interleaved search can exceed the requested budget in a single batch. The wall time is only a backstop. A run that hits it is incomplete.

## Shared early shortlist

By default, Phase 2 and Phase 3 each get six proposals and two deterministic units. Add `--auto-shared-shortlist` with both phases enabled to give packet bands and connected records **one** shortlist and one budget. Phase 1 stays optional. For example, to rank both families together and then run the normal whole-kernel solver, use

```sh
uv run python generate_ssa_kernel.py --auto-phase1 --auto-phase2 --auto-phase3 \
  --auto-shared-shortlist --auto-shortlist 6 --auto-dtime 2 \
  --cpsat-deterministic-time 60 --cpsat-time-limit 14400 \
  --validate --output-json shared.schedule.json --save-kernel shared.kernel.json
```

Both families start from the same ordinary program. The early solver compares complete alternatives in one catalogue, with the original listed once. It can spend all proposals on one family. This search does not combine parts of two implementations. Greedy evaluates the incumbent first, each proposed alternative, and the same layout without full bias for any proposal with full bias. The number of placements can therefore exceed the proposal limit. If no proposal is available, the incumbent remains eligible.

Read `run_options.auto_shared_shortlist` in place of the two individual packet reports. Each proposal's `index` identifies the catalogue row and its `family`. The proposal's `trial_indices` identify the greedy placements in `trials`, with index zero reserved for the incumbent. The report gives the shared `budget`, consumed `deterministic_time` and `selected` trial. Add `--use-greedy` to measure the placement before whole-kernel optimization.

## Greedy ablation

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

### Whole-kernel results

Release builds on 2026-12-16, height 10, batch 256, 16 rounds, graded, frame-preserving and values only. Each final solve requested 60 deterministic units with native OR-Tools 9.15.9999 and eight interleaved workers. To reproduce the plain run, omit all phase switches from the whole-kernel command above on `455ae31d9`.

| Selection | Commit | Early deterministic units | Final deterministic units | Starting ticks | Final ticks | Bound for emission | Simulator cycles | Upstream speed tests |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Plain main | `455ae31d9` | 0 | 430.535 | 1,992 | 1,992 | 1,257 | 1,991 | 3/8 |
| Separate shortlists | `6b0776fd2` | 0.035084 | 392.883 | 884 | 884 | 880 | 884 | 8/8 |
| Shared shortlist | `9f00f4337` | 0.085682 | 392.883 | 884 | 884 | 880 | 884 | 8/8 |

All three runs finished before the wall-clock backstop. Each interleaved search overshot the requested budget in one batch. The table reports actual consumption. All three solves returned FEASIBLE, leaving optimality open. The bounds apply only to the corresponding emission. All passed symbolic replay, numeric validation, memory checks on both layouts and upstream correctness.

The plain schedule had one empty tick. Its greedy-only control scored 1,990 cycles. With separate shortlists, greedy and CP-SAT produced identical phase reports. CP-SAT changed just one operation in the emitted instructions, moving a scalar XOR from tick 330 to 329 (zero-based). This improved the tie-breaker and left the simulator score unchanged.

The shared catalogue matched the union of the separate catalogues after removing the duplicate original. It contained the original, 62 packet bands and 96 connected records. All six proposals were child-first record chains. The incumbent and two placements per proposal made 13 packet trials, down from 20 with separate shortlists (7 + 13). The two approaches both ran 56 additional Phase 1 trials. The shared model spent more early deterministic work despite screening fewer placements. The proposal caps differed by design, six total versus six per family.

Both selection modes gave the same whole-kernel model fingerprint `0x3bdf67b8f0e5ec2`. The independently solved kernel JSONs were byte-identical. Their ordered instruction SHA-256 was `be1c8315912da6e938ba92f72e27e8b2c5c164397391cd87b3ba639b29926045` using the same compact serialization as the greedy run.

## What each switch adds

1. **Basic representations** (`--auto-phase1`). The compiler tries both index forms, both hash forms, and seven cached access variants (standard, then bits, bits-flow and Möbius with index or path bits). It uses the caller's scheduling policy and a wavefront policy with round barriers removed, unlimited groups in flight, stagger 9, final loads last, split shifts, inflation threshold 0.95 and at least ten justification iterations. The default input produces 56 distinct trials. This phase uses greedy only.
2. **Packet bands** (`--auto-phase2`). The native layout generator checks available memory, batch, tree and visit counts. The compiler offers shallow and deep layouts with their available pointer carries, bank, strided readout and cleanup variants. It compares bits and bits-flow caches. The original program remains eligible.
3. **Connected records** (`--auto-phase3`). The compiler follows real hash, path and load operands in the ordinary SSA. It enumerates adjacent record chains with compatible memory leases and verifies setup-to-lookup dependencies. The alternatives combine field order, strided or plain readout, address carry, raw or adjusted roots, two-bit paths, and matched address forms. Phase 3 starts discovery on the ordinary input even when Phase 2 won. The previous winner remains the first greedy trial.

The packet phases use the scheduling policy selected by Phase 1, or the caller's policy if Phase 1 is off. They require untraced graded execution. The current packet candidates target depth-three caches and values-only output. Full output retains the ordinary build. The packet families use mirrored path-bit addressing and merged hashes. The chain matcher starts with bits-flow. The search compares complete compiler-generated implementations, including their shared setup, without a saved plan, an address map from a previous run, or a target cycle count.

## How to interpret a result

Phases 2 and 3 use small CP-SAT models on costs from unplaced programs, either separately or together. Each model chooses a compatible implementation and prices the aggregate constant and select encodings, mandatory engine work, pooled arithmetic, critical path and head/tail demands. For record chains it also prices a count of full-bias addresses, charging shared broadcasts per round. Eligible sites are tried in round/group order. The original address implementation is also scheduled. Address forms A/B/C are offered uniformly across matching sites. Mixed per-site forms, arbitrary record layouts and all possible rewrite orders remain outside this finite search.

`--auto-shortlist` defaults to six distinct proposals per shortlist. `--auto-dtime` defaults to two deterministic units **total per shortlist**, shared across successive solves. It excludes SSA enumeration, native greedy builds and validation. The Python solver runs in a child process to keep the two OR-Tools libraries separate. A proposal estimate can be optimistic or pessimistic. It is never an exclusion or a proof about the final schedule. When no proposal is available the previous program survives.

All screening placements use the native greedy compiler. A scratch refusal discards only that trial. Ties keep the first candidate, starting with the caller's build. Only the overall winner is rebuilt with the requested scheduler, export and validation. The phase switches do not enable physical retiming or tape passes.

The scheduler JSON contains the effective options and `run_options.auto_baseline` for the original values of varied fields. Each phase or shared report contains a zero-based `selected` index and `trials` with option changes relative to the original caller. The packet reports include their complete catalogue, refusals, proposals, solver status and consumed deterministic time. When a trial succeeds, `trials[selected].cycles` gives its greedy simulator score. The final solver can change the schedule. Use the upstream simulator for the final score and the schedule JSON for scheduled ticks and lower bounds. The ablation runner reports `simulator_cycles` separately for successful arms and compares them when available. Its `makespan` field measures scheduled ticks and may differ if the tape has empty or pause bundles.
