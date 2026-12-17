# CP-SAT precedence compaction

Full-kernel CP-SAT models use precedence compaction by default. Use `--debug-ablation no-cpsat-compact-precedence` to inspect the original rows or compare solver behavior. Both legacy spellings `--no-cpsat-compact-precedence` and `--cpsat-compact-precedence` still work. Python and Rust tuning APIs use `compact_precedence`, and the effective value appears in `run_options.cpsat_tuning`. [CLI options](../kernel_build_args.py), [Rust tuning field](../scheduler_rs/src/debug_ablations.rs).

The native builder runs the rewrite after its last use of constraint handles, immediately before protobuf export and solve. Per-section feasibility models and window probes keep their original constraints. In a two-round, 16-item window probe, both exported models were byte-identical with the switch enabled and disabled. [Native call site](../scheduler_rs/src/cpsat_scheduler/model.rs#L4627).

## What the rewrite preserves

The pass deletes a one-sided difference row if a retained edge or a two-edge path proves the same bound. The retained edge or path must connect the same endpoints, and its total lag must meet or exceed the removed row's lag. Each supporting row's enforcement literals must be a subset of the candidate's, so when the candidate is enforced, the whole path is enforced. The pass sums lags using widened integers. A finite two-sided row can supply a supporting edge. Every supporting row stays in the model across all deletions. [Compaction implementation](../scheduler_rs/src/cpsat_scheduler/precedence_compaction.rs).

For example, two unconditional rows imply `prec_mem_waw_1803_1799`, which requires `c1803 >= c1799 + 1`.

1. `prec_raw_1800_1799` requires `c1800 >= c1799 + 1`.
2. `prec_mem_war_1803_1800` requires `c1803 >= c1800`.

Adding the retained bounds cancels `c1800` and recovers the removed bound. Every assignment satisfying the original model satisfies its retained rows. Conversely, any assignment satisfying the compact model also satisfies each deleted row by its retained proof, or vacuously when the deleted row's guard is false. The rewrite therefore preserves all feasible assignments, including auxiliaries, and their objective values. Production applies it across all schedules in the open model. The makespan cutoff used below belongs only to the benchmark.

Retained constraints keep their relative order. Deletion remaps interval indices in cumulative, no-overlap and two-dimensional no-overlap constraints. If a reference is malformed, the pass leaves the model intact for solver validation. Variable indices, domains, objective, hints, assumptions and search strategies are preserved.

## Measurements

On the full 16-round, batch-256 VC9 fixture, compaction removed 33,236 of 404,048 constraints and preserved all 75,086 variables. Five rewrites produced the same output digest. An independent comparison verified every non-constraint field, retained row and remapped interval reference.

| Solver work in deterministic time | Stock | Compact |
|---|---:|---:|
| Full fixture, presolve | 2.145972 | 2.126253 |
| Full fixture, first 928-cycle solution | 5.271328 | 5.168376 |
| Four rounds, batch 64, presolve | 0.043287 | 0.043293 |
| Four rounds, batch 64, first 138-cycle solution | 0.317535 | 0.317541 |

On the full fixture, compaction reduced presolve work by 0.92% and total work to the first improvement by 1.95%. Both arms returned the same 928-cycle assignment with a lower bound of 886, 52,741 branches, zero conflicts and 3,344 Boolean propagations. Integer propagations fell from 11,728,264 to 11,691,559. On the four-round fixture the difference in deterministic work was negligible. These results support enabling compaction on whole-kernel models, with an opt-out for testing other instances.

Each search used one worker, seed 1, linearization level 0 and a makespan cutoff one cycle below the starting hint. The deterministic timings measure solver work. They exclude the native rewrite. [Recorded measurements and settings](studies/precedence-compaction/solver-measurements.json)

## Tests and replay

The Rust tests cover the rewrite. The Python integration test builds and solves with both settings, validates the schedules and recorded configuration, checks retained rows and interval references, and compares the window exports. Run these commands in the project's configured Rust and Python environments after building the native extension with CP-SAT support. [Integration test](../tests/test_cpsat_precedence_compaction_export.py).

```sh
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat precedence_compaction
pytest -q tests/test_cpsat_precedence_compaction_export.py
```

To replay the production rewrite on a saved proto, choose a new output path. The ignored Rust fixture test prints the number of removed rows and the in-memory rewrite time.

```sh
CPSAT_COMPACTION_INPUT=/absolute/path/raw.pb \
CPSAT_COMPACTION_OUTPUT=/absolute/path/compact.pb \
cargo test --manifest-path scheduler_rs/Cargo.toml --locked --release --features cpsat \
  replay_exported_model -- --ignored --nocapture
```

If the release test reports unresolved Python symbols on macOS, set `PYO3_PYTHON` to the project interpreter and link its Python library for this invocation.

```sh
python_library=$("$PYO3_PYTHON" -c 'import pathlib, sysconfig; print(pathlib.Path(sysconfig.get_config_var("LIBDIR")) / sysconfig.get_config_var("LDLIBRARY"))')
CARGO_ENCODED_RUSTFLAGS="-Clink-arg=$python_library" \
CPSAT_COMPACTION_INPUT=/absolute/path/raw.pb \
CPSAT_COMPACTION_OUTPUT=/absolute/path/compact.pb \
cargo test --manifest-path scheduler_rs/Cargo.toml --locked --release --features cpsat \
  replay_exported_model -- --ignored --nocapture
```

The full research fixture has input SHA-256 `0c9666861574547a74517e22ecedfdc2e2c62e0a743cfb04b0221f20f37dd60d` and compact SHA-256 `e4c9341fee286a8b4d60102fa7762b13bc46d76f6b8c68f29f4f1701bf081b7a`. The extended export and benchmark recipe is in `docs/studies/precedence-path-reduction.md` on the local `research/compact-precedence-rows` branch at `87ab972c`.
