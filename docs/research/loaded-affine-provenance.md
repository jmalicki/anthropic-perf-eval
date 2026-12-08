# Loaded field differences and native source census

The pinned full native SSA has SHA-256
`84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b`
and 12,027 operations. `loaded_affine_census.py` finds 70 nested VSELECT roots
whose two inner selects share the same predicate: 30 at round 3, eight at round
5, and 32 at round 14. All 280 arm vectors are VBROADCAST results. None is a
loaded-lane pack, so this source does not directly exercise a four-loaded-pack
extension of #682. This structural census does not prove that no different
loaded-field transformation is possible.

The eight round-5 roots have a different, exact scalar expression: the four
input broadcasts are `[33-x, 30-x, 27-x, 24-x]` for the same scalar SSA value
`x` (for example root op 3875, common subtrahend v8008). This is a reusable
scalar-affine opportunity, not evidence that four loaded table fields have
those values. Introducing the needed weight vectors must be modeled and priced.

## Native choice

`--cpsat-affine-select-loaded` extends the common-base affine select pass
with a staged-record case. It leaves a three-VSELECT Boolean tree available
and offers two vector FMAs when the compiler proves the four arm packs
affine. For each output lane, it follows the private copies back to four
fields of one VLOAD and reuses `AddressBounds::loaded_field_displacement`.
All possible row addresses must be bounded, every row must have exact stored
values for the queried fields, and the two increments must agree across
lanes. The diagonal must equal the sum of those increments modulo 2³².
Both weight vectors must already be live proven constants. CP-SAT charges
the actual FMA issues and weight lifetimes.

The proof checks actual operand types, constant menus and all first-tag
suppliers. It validates that the memory accesses are in bounds and cannot
change the ABI pointers. It also requires every fully materialized alias
edge already present in the actual scheduler input. This conservative check
can decline a graph whose edges were pruned as implied. It covers recursive
address and value facts that can depend on loads other than the final packet.
Defined vector lanes must be unique and free of competing scalar definitions.
Read-only assembled packs remain valid. Scratch store views and their
unobserved padding are outside the proof.

## Matched native control

The same emitter fixture uses an Index-relative staged row and two Boolean
predicates from Values. It retains its original constant encoding menus.
These four native CP-SAT runs use one worker, seed zero, a deterministic
budget of two per arm and the makespan objective. The control fixes the
constant and select encoding modes to direct LOAD and VSELECT; the structural
FMA alternative remains available in the expanded arms.

| Model | Incumbent | Bound | Selected implementation | Scratch peak | Deterministic time consumed |
|---|---:|---:|---|---:|---:|
| Unexpanded original | 12 | 12 | Three VSELECTs | 70 | 0.104211071 |
| Expanded, fixed original | 12 | 12 | Three VSELECTs | 78 | 0.173910289 |
| Expanded, fixed affine | 10 | 10 | Two FMAs | 44 | 0.022331999 |
| Expanded, open | 10 | 10 | Two FMAs | 44 | 0.364351700 |

Each schedule passed engine-capacity checks, native scratch allocation and
physical lowering. The simulator then matched the original SSA program's
complete memory on both header ABIs and four input seeds per arm. Three
cases confirm that the compiler declines a non-affine row, missing memory
order and ambiguous lane ownership. Run the focused Rust tests with the
native CP-SAT feature:

```sh
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat \
  kernel_builder::transform::affine_select::tests -- --nocapture
```

The archived typed-table fixture was checked by the hosted Rust
job at source `7cd3206c`, using the native CP-SAT scheduler, one worker, seed
zero and a two-unit deterministic budget per arm. The original, forced affine,
and open arms proved 12, 10 and 10 cycles respectively, with matching bounds;
their deterministic times to proof were 0.175307583, 0.028396127 and
0.393543201. Full-memory interpreter replay passed for both implementations,
two header layouts and three input seeds. The checked fixture includes table
stores and their memory ordering; it is not the full native export. The
[hosted Rust log](https://github.com/jmalicki/anthropic-perf-eval/actions/runs/47590326465/job/145895029163)
contains the three solver receipts. No full-kernel transfer or physical replay
claim follows from this fixture.

The historical census command accepts the raw historical SSA and checks the
digest above:

```sh
python docs/research/loaded_affine_census.py PATH_TO_NATIVE_SSA_JSON
```

The same report was independently reproduced on regenerated SSA
`27c2c5f4974d2b4bcddfcea0ec7dd10f05a26c937335c4132cb807aa63be3de5`.
Its raw SSA bytes differ. It lowers to all 883 original physical bundles
in the same slot order. The regenerated census differs from
`loaded-affine-census.json` only in that recorded digest. Follow the
[pinned ordinary compiler invocation](scatter-packet-consumers/joint-r5.md#reproduction)
and pass `--expected-sha256` with the regenerated hash. The checker also
accepts gzip input and verifies the uncompressed digest.

An ordinary public build control used h5, batch 16, three rounds, the
mirrored index form, graded execution, frame preservation, Values-only
output, no greedy barriers and no CSE groups. With one worker, seed zero
and two deterministic units, both disabled and open runs proved 50/50
at 1.42054 consumed units. The open flag offered zero sites. Both emitted
the same compact instruction digest
`4638a96dcbc04572bc27c7d8d10237678ba36d9405688b695b2ec2f9ae3b0c4e`
and passed physical dataflow verification and reference replay on both
header ABIs.
