# Native whole-VALU shift projection

In a native full-kernel experiment, projecting synchronous implicit VALU-to-ALU shifts reduced the deterministic work to accept an existing complete hint by 37.6%. Two-unit deterministic optimization slices on the projected and explicit synchronous models both ended at 903 cycles with bound 878.

## Exact synchronous model

At one issue cycle let A count fixed scalar ALU slots, V count all vector instructions with a VALU base mode, and F count the ones that must stay on VALU. First enforce A ≤ 12. Since F ≤ 6, max(0, V − 6) eligible vector issues can be moved to ALU. This minimum number of moves fits exactly when A + 8V ≤ 60 if V ≥ 6. For V < 6 the ALU bound alone suffices and implies the joint inequality. Therefore the three rows eliminate the per-operation mode literals when all eight shifted lanes retain their shared issue cycle and downstream readiness, and no other constraint or objective distinguishes eligible operations' modes. An exhaustive check over 1,547 small per-cycle counts matched direct shift-count enumeration and verified this reconstruction. The prototype retains a single existential whole-shift count in the existing redundant makespan work rows.

The real CP-SAT scheduler permits independent lane times and uses those times for completion and scratch lifetimes. A two-cycle example has six mandatory VALU issues and eight fixed ALU slots at both cycles. An additional eligible vector can split into four scalar lanes per cycle, while shifting eight at either cycle would exceed the ALU width. Native greedy supports synchronous whole shifts, but the CP-SAT sections and repair windows still create split timings. No operation in the test graph had its own issue time and all eight shift lane times fixed by singleton domains. A fully fixed CP-SAT replay can pin a whole shift along with its mode.

The scratch arms retain full-kernel scratch, dependency, memory and other instruction alternatives. Both are configured for ordinary makespan and standard machine capacities. The prototype excludes settings that require broader reconstruction, including CP-SAT repair windows, per-op mode pins, arbitrary alternate groups, compact precedence rewrites, eliminated broadcasts and externally reserved resources. Production lane-split scheduling is unaffected.

## Native measurements

All three arms use the same emitted 16-round, batch-256, height-10 graph based on the committed 884 address plan plus `late-pure-cse`, using a native whole-shift greedy hint at 903. The issue start hints agree for all 12,027 operations (SHA-256 `7c5f831e0676b5acd3329b43095c17ba6b840268e9bdb1e88f2c1c93b5980155`). The published 884 schedule uses the broader split-lane semantics and is a separate comparison point. All arms used two requested deterministic units, one interleaved worker, and a 300-second wall backstop. All three completed their deterministic slices in native OR-Tools `9.15.9999`. Native traces label the sole incumbent in each slice `complete_hint`.

| Arm | Variables | Constraints | Branches | Consumed deterministic time | Best | Bound |
|---|---:|---:|---:|---:|---:|---:|
| Stock lane split | 71,132 | 376,306 | 8,234 | 2.0185603533504803 | 903 | 878 |
| Explicit synchronous shift literals | 32,972 | 154,730 | 8,248 | 2.0001413001804025 | 903 | 878 |
| Projected synchronous shift | 29,157 | 147,099 | 869 | 2.0000447620832125 | 903 | 878 |

Projection removes 3,815 variables and 7,631 rows relative to the synchronous literal control. All responses are FEASIBLE with the unchanged 903 objective and 878 lower bound. Branch counts differ but no arm discovers an objective improvement or stronger bound at the matched cap.

Both synchronous answers pass symbolic dataflow and simulation at seeds 123 and 9241 on both layouts, use 1,054 scratch words, and emit 5,384 VALU, 9,583 ALU, 1,656 LOAD, 860 FLOW, and 95 STORE issues. The stock/literal tape hashes as `83f1774af5888abd0bcc9adf4eecda50df4fc006bbe7ae0ab148eb8995460b74`. The deterministic projected reconstruction can choose a different set of eligible operations within a tick. Its distinct tape hashes as `ee8afbe996eb9740ad9fab56f65622239717602072685b9b9ec37e2ae7842b90`. Hashes are SHA-256 of the compact JSON instruction list. The projected tape also passes the vendored frozen correctness and all eight strict speed tests at 903, including the independent frozen7 frame report on two seeds (`project-strict.log`).

## First incumbent on the exported models

Under Python OR-Tools `9.15.6755` with stop-after-first, the stock split model accepted its 903 hint after 1.3776642542235136 deterministic units. The explicit synchronous model took 0.8795832451148784 and the projected synchronous model took 0.5487693421130981. All three returned FEASIBLE at 903 with bound 878 and zero branches and conflicts. Projection reduced deterministic work to accept the existing hint by 37.6% against the equivalent synchronous control. This measures model preparation and hint acceptance. The separate native optimization arm found no improvement to objective or bound at 2d. The stock split result has a larger feasible domain and does not measure pure formulation improvement.


## Reproduction

The experiment used compiler commit `9a466413ad0512c5cdc929e5c9ec3a9876dd8ce0`. Apply [model.patch](model.patch) from this directory to an isolated worktree at that commit. Build the patched extension in release mode with `scripts/build_scheduler_rs.sh --release`. From the experiment worktree root, run the [probe](probe.py) with `PYTHONPATH=.`, using this directory's absolute path for the script and a task-owned scratch directory for its output. Use a build slot for the native arms and S for the exported-model replay.

```sh
PYTHONPATH=. uv run python /path/to/probe.py /path/to/output native
PYTHONPATH=. uv run python /path/to/probe.py /path/to/output first
scripts/check_upstream.sh --strict --kernel /path/to/output/project/native.kernel.json
```

The exact exported model SHA-256 values identify the three optimization inputs.

| Arm | Model SHA-256 |
|---|---|
| Stock lane split | `e5afab75e46b7edc52d3ecf5cf04934d578701aae0cb9b1ca74f5f79f247276c` |
| Explicit synchronous | `110984fab4358ace92eeb82892592bed5ea8e70d20659cb66bc4974dc0d0a709` |
| Projected synchronous | `08b79ca33fe55e6ef1f895823b2028581e8abaef1af0e4a344ce1ceb3a45e4b5` |

## Independent lane timing on the verified 881-cycle kernel

The exact 880-cycle capacity obstruction survives independent issue times for
all 2,936 binary vector instructions in the 881-cycle tape. The verifier
expands their lanes and rebuilds each scratch word's dependencies. A consumer
can read an individual lane as soon as its producer completes. The original
memory dependencies cover both header layouts. The two other vector
instructions, broadcast and multiply-add, keep their existing encoding.

Each expanded lane uses one unit of the combined arithmetic capacity of 60
lanes per cycle. This relaxation even permits partial vectors to use that
capacity without paying the separate scalar issue limit. It includes every
legal scalarization and every original whole-vector issue. A positive deficit
therefore rules out 880 for this instruction stream and physical scratch
assignment under independent binary lane timing.

| Model | Timed operations | Minimum priced work | Priced capacity at 880 | Deficit |
| --- | ---: | ---: | ---: | ---: |
| Whole binary vector issues | 18,373 | 52,583 | 52,572 | 11 |
| Independent binary lanes | 38,925 | 52,583 | 52,572 | 11 |

The certificate checker used 214 variable thresholds, 286 projected implications
and an integer maximum flow of 167 for the independent-lane result. The small
regression with one late operand demonstrates a case where independent timing
does lower the minimum priced work, from eight units to one.

The tape and prices are pinned in [the 881-cycle result](https://github.com/jmalicki/anthropic-perf-eval/tree/d2c12856b332c538704362e52758993624506305/docs/research/881-constant-issue).
From a checkout containing those artifacts, run the following in a shell with
the project dependencies installed.

```sh
study=docs/research/881-constant-issue
scratch=$(mktemp -d)
gzip -dc "$study/kernel.json.gz" > "$scratch/kernel.json"
uv run python -m scripts.research.retiming_price_certificate \
  "$scratch/kernel.json" "$study/target-880.json" --independent-lanes
```

The decompressed kernel JSON has SHA-256
`50919114b3595ae3e9e85a9691ed3525fb01b7844ad2873b0dce9370e179a9a8`.
Changing instruction selection, value dependencies, or physical allocation
creates a new graph that requires its own check.
