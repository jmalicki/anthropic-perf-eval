# Uniform displacement between fields of one VLOAD

`AddressBounds::loaded_field_displacement` proves the wrapping word
difference `right - left` for two lanes of the same VLOAD. It enumerates
the finite overapproximation of the load's row bases and compares the two
words from **each common row**. Marginal bounds on each column alone lose
that correspondence.

Each field must be definitely written before the load. Every preceding
store that could reach it contributes to that field's bound. The proof
requires exact values with equal affine layout coefficients and one
consistent difference across the enumerated rows. Equal coefficients
make the difference independent of the seven- or eight-word header. An
unresolved write, mixed field values, an unproved memory order or an
unsupported row set causes refusal. A later aliasing store can be
excluded if native memory ordering puts its write after the load's
read. A same-bundle WAR edge is sufficient because the machine reads
before applying writes.

The query shares the existing stored-word visitor with individual lane
bounds. It neither changes instruction selection nor adds a scheduler
choice.

## Native control

The ordinary `anchor-strided-chain` export has 256 round-5 tree-access
VLOADs supplying the two anchor columns. Every load proves
`field[4] - field[3] == 6`; there are no refusals. The audit reads the
actual 12,642 emitted SSA operations and their original RAW/WAR edges.
The export omits memory-location annotations, so the audit recovers
the entry header only from the actual zero-address VLOAD before the
first write. Imported memory dependency lags are checked against
native read/write phases.

The audited input has SHA-256
`1be07295cb4038d66266c67c264f53f41d01a8020046c16186c643794a24f0e4`.
The unit controls independently exercise two equally shifted marginal
hulls with mismatched rows, overwrites, an unwritten table, an unknown
preceding write, an unknown later write with an explicit WAR edge, and
definitely separate stores.

## Reproduce

Use the project Rust and Python toolchains from the repository root.

```sh
export BUILD_FROM_PROJECT_ROOT=1
export PYO3_PYTHON="$(command -v python)"
cargo test --manifest-path scheduler_rs/Cargo.toml address_bounds
cargo test --manifest-path scheduler_rs/Cargo.toml loaded_address_field
NATIVE_VLOAD_FIELD_PAIR_SSA="$PATH_TO_ANCHOR_STRIDED_CHAIN_SSA" \
  cargo test --manifest-path scheduler_rs/Cargo.toml \
  native_export_uniform_field_scan -- --ignored --nocapture
```
