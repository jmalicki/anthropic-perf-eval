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

`AddressBounds::loaded_fields_difference` is a conservative proof primitive
under development. It enumerates every possible bounded record address and
compares the two stored-field values on each row modulo 2³². It refuses unknown
or uncovered words and does not infer a row relationship from independent
interval hulls. It requires typed straight-line SSA, an immutable zero,
validated ConstChoice encodings and supplier chains, assumption-free facts,
and every fully materialized memory edge in the actual scheduler input. The
last condition intentionally rejects graphs that omitted an edge as implied;
a future path proof could safely recover those cases. An opt-in
`--cpsat-affine-select-loaded` path now attempts this proof for four private
lane packs whose corresponding fields come from the same packet in each lane.
All lanes must prove the same two differences, and both weight vectors must
already be live; otherwise the original program remains. Every defined vector
must have eight unique scalar lanes with no scalar definer or other defined
vector owner; read-only assembled vectors remain allowed. This conservative
guard applies to the whole proof graph, including upstream value provenance.

The emitter-constructed typed-table fixture was checked by the hosted Rust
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

The immutable-zero condition is required even for a Load-only ConstChoice:
the optimizing scheduler can introduce an AddImm encoding. The edge check is
global because address and stored-value proofs can recursively consult other
loads; checking only edges incident to the final packet is insufficient.

Reproduce the census with `python docs/research/loaded_affine_census.py
PATH_TO_NATIVE_SSA_JSON`. The script rejects any different source digest; the
archived output is `loaded-affine-census.json`.
