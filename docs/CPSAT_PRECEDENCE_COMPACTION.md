# CP-SAT precedence compaction

Full-kernel CP-SAT models use precedence compaction by default. Use `--no-cpsat-compact-precedence` to inspect the original rows or compare solver behavior. The positive CLI flag is `--cpsat-compact-precedence`. Python and Rust tuning APIs use `compact_precedence`, and the effective value appears in `run_options.cpsat_tuning`. [CLI options](../kernel_build_args.py#L905), [Rust tuning field](../scheduler_rs/src/cpsat_scheduler/config.rs#L367).

The native builder runs the rewrite after its last use of constraint handles, immediately before protobuf export and solve. Per-section feasibility models and window probes keep their original constraints. In a two-round, 16-item window probe, both exported models were byte-identical with the switch enabled and disabled. [Native call site](../scheduler_rs/src/cpsat_scheduler/model.rs#L4627).

## What the rewrite preserves

The pass deletes a one-sided difference row if a retained edge or a two-edge path proves the same bound. The retained edge or path must connect the same endpoints, and its total lag must meet or exceed the removed row's lag. Each supporting row's enforcement literals must be a subset of the candidate's, so when the candidate is enforced, the whole path is enforced. The pass sums lags using widened integers. A finite two-sided row can supply a supporting edge. Every supporting row stays in the model across all deletions. [Compaction implementation](../scheduler_rs/src/cpsat_scheduler/precedence_compaction.rs).

For example, two unconditional rows imply `prec_mem_waw_1803_1799`, which requires `c1803 >= c1799 + 1`.

1. `prec_raw_1800_1799` requires `c1800 >= c1799 + 1`.
2. `prec_mem_war_1803_1800` requires `c1803 >= c1800`.

Adding the retained bounds cancels `c1800` and recovers the removed bound. Every assignment satisfying the original model satisfies its retained rows. Conversely, any assignment satisfying the compact model also satisfies each deleted row by its retained proof, or vacuously when the deleted row's guard is false. The rewrite therefore preserves all feasible assignments, including auxiliaries, and their objective values. Production applies it across all schedules in the open model. The makespan cutoff used below belongs only to the benchmark.

Retained constraints keep their relative order. Deletion remaps interval indices in cumulative, no-overlap and two-dimensional no-overlap constraints. If a reference is malformed, the pass leaves the model intact for solver validation. Variable indices, domains, objective, hints, assumptions and search strategies are preserved.

## Measurements

On the full 16-round, batch-256 VC9 fixture, the native pass removed 33,236 of 404,048 constraints, leaving 370,812 and keeping all 75,086 variables. The rewrite alone took 0.104–0.115 seconds in five in-memory runs, with a median of 0.108 seconds. These timings exclude protobuf decoding and encoding. Each output had the same digest, and an independent comparison verified every non-constraint field, retained row and remapped interval reference.

| Solver measurement | Stock | Compact |
|---|---:|---:|
| Full fixture, median presolve-only wall seconds (three runs per arm) | 41.149 | 36.372 |
| Full fixture, first 928-cycle solution, wall seconds (one fresh pair) | 590.52 | 595.24 |
| Full fixture, total solver wall seconds | 590.61 | 595.32 |
| Full fixture, deterministic seconds | 5.271328 | 5.168376 |
| Four-round, batch-64 fixture, median first 138-cycle solution, wall seconds (three runs per arm) | 2.1628 | 2.0231 |

Presolve finished sooner in the isolated full-fixture trials. In the fresh full solve, compact used less deterministic work and took longer to reach the first improved schedule. Both arms found the same 928-cycle assignment, with bound 886, 52,741 branches, zero conflicts and 3,344 Boolean propagations. Integer propagations were 11,728,264 stock and 11,691,559 compact. The compact assignment passed a direct check against the original model.

The four-round presolve-only runs took 1.1132, 1.0775 and 1.1032 seconds stock and 0.9728, 1.0735 and 0.9184 seconds compact. All six searches had the same branch, conflict and propagation counts. These paired experiments used one worker, seed 1 and linearization level 0. The temporary makespan cutoff was one below the original complete hint. [Raw measurements and settings](studies/precedence-compaction/solver-measurements.json).

Two native end-to-end checks also measured generation, export and solver overhead.

- On an Apple M3 Pro, six alternating release-extension runs with `--rounds 4 --batch-size 16 --cpsat-deterministic-time 0.1 --cpsat-time-limit 100 --no-validate` took 2.605, 2.602 and 2.768 seconds stock and 2.540, 2.603 and 2.886 seconds compact. Compaction removed 445 rows in 0.001, 0.001 and 0.002 seconds, with a stable digest per arm. Another solver was active, and the machine's load average near the end was 5.58/4.84/5.22.
- A current native 16-round, batch-256 generation exported 558,400 stock and 538,095 compact constraints with 115,799 variables in both. The pass removed 20,305 rows in 0.147 seconds. The exports matched on all non-constraint fields and retained rows after interval remapping. Whole-process wall times were 4.267 and 4.336 seconds. Both runs stopped without a solution at the 0.001 deterministic-time limit.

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
