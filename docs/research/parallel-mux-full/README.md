# Full native shallow and parallel mux choice

The three native configurations keep the 48 shallow child selections on
and use the same single-worker, seed-zero, makespan settings. Each solve
requests two deterministic units. All issue clocks, shifts and encoding
choices are free except for the source arm under test.

| Native arm | Incumbent / bound | Selected R8 mux / FMA sites | Deterministic units |
| --- | ---: | ---: | ---: |
| Original muxes | 924 / 880 | 32 / 0 | 2.219925 |
| Forced FMA | 909 / 883 | 0 / 32 | 2.116330 |
| Grouped open | No incumbent / 879 | — | 2.083958 |

The original and forced incumbents pass machine-to-SSA verification and
reference replay on seeds 123 and 9241 under both headers. The grouped
open search stopped at its requested deterministic budget without a
replayable incumbent. The starts and bounds above are those of these
particular emitted models. [Reduced and greedy controls](../parallel-mux/README.md)

## Transfer a compiler calendar through the implementation choices

The compiler's 887-cycle forced calendar supplies the incoming clocks.
Its forced-model completion picks the two arithmetic-derived constant
encodings recorded in the replay. The transfer checks all 12,833 forced
issue identities, including 12,801 identical typed operations and 32
matched FMA output sites. The latter share the destination, typed
condition, lower mux and paid delta. For two selected ALU literal
encodings the transfer checks the exact precedence constraints naming
their producers. Native RAW metadata binds the model's op-index
coordinates to the source on each arm.

The previous `SelectChoice` graph retained 40 instructions on the
all-FMA branch. These are 32 exclusive upper VSELECTs, two shared
upper-palette broadcasts, four scalar additions or subtractions and
two scalar constants. The consumers of the 40 are inside that set or
the corresponding outer mux's guarded upper input. Neither upper
literal feeds a named ALU derivation elsewhere. No independent memory
edge touches the 40. Only the upper input's precedence and scratch
reads were guarded in the legacy model. The 32 upper FLOW intervals
were unconditional. The legacy model cannot complete these particular
887 primary coordinates even with every extra clock left free.
That restriction is a fixed-calendar test.

With guarded groups, 48,600 mapped coordinates include the 32 FMA
selections and zero presence for the 40 unused upper operations. A
separate CP solve completes the constrained assignment at 887 in
0.032992 deterministic units. An independent checker validates all
73,618 coordinates on the original unrestricted group model. Native
replay of that assignment lowers the same ordered physical tape as the
CP-completed forced arm, SHA-256
`282cf4c43b12ff4d7e6ed459a32f5770aa3fd82093019a2065c4e9a866431011`.
It uses 52,861 arithmetic lanes, 1,671 LOAD, 1,279 STORE and 842 FLOW
issues. All 32 physically lowered sites are FMAs. Full machine-to-SSA
verification and four ABI/seed physical replays pass.

## Same model, two open searches

On the exact grouped protobuf, both independent solver runs use one
worker, seed zero and the same two-unit request. The complete hint
changes only the model's hint field. All 32 choices remain free.
The hinted search retains the independently checked initial
assignment. This improves the incumbent and leaves the dual proof
unchanged.

| Start | Status | Incumbent / bound | Deterministic units | Branches |
| --- | --- | ---: | ---: | ---: |
| Emitted start | UNKNOWN | No incumbent / 879 | 2.083958 | 9,206 |
| Complete transferred start | FEASIBLE | 887 / 879 | 2.083958 | 9,206 |

The grouped native cold hint omits four nonfixed coordinates. Keeping
all of its supplied values and completing just those missing variables
produces a verified 924-cycle all-mux assignment in (10^{-8}) deterministic
units. Two omitted coordinates belong to the absent FMA delta and its
scratch lifetime. The other two select active LOAD intervals for the
upper-palette literals.

[Exact model identities, costs, mix, and replay receipt](receipt.json)

## Reproduce

Use the legacy native module at `93e3d709` and the repaired native
module at `ae79f39f`. Keep them in separate directories. The three cold
native builds use the repaired module. Export the forced and legacy
open sidecars, then the repaired open model and its group log. The
expected export-only diagnostic terminates after writing each model.
Recreate the forced 887 CP-completed `solution.json` using the
[original forced replay procedure](../parallel-mux/README.md).

```sh
study=docs/research/parallel-mux-full
for arm in original fma delta; do
  mkdir -p "$out/cold/$arm"
  PYTHONPATH="$repaired:." CPSAT_EXPORT_MODEL="$out/cold/$arm/model.pb"     python "$study/full_native.py" "$out/cold/$arm" "$arm"
done
for arm in fma delta; do
  mkdir -p "$out/$arm"
  PYTHONPATH="$legacy:." CPSAT_EXPORT_ONLY=1 CPSAT_EXPORT_MODEL="$out/$arm/model.pb"     python "$study/full_native.py" "$out/$arm" "$arm" > "$out/$arm/build.log" 2>&1
done
mkdir -p "$out/repaired"
PYTHONPATH="$repaired:." CPSAT_EXPORT_ONLY=1 CPSAT_EXPORT_MODEL="$out/repaired/model.pb"   python "$study/full_native.py" "$out/repaired" delta > "$out/repaired/build.log" 2>&1
PYTHONPATH=. python "$study/transfer.py" "$out/fma" "$out/delta" "$FORCED_887" "$out/legacy.solution.json"
PYTHONPATH=. python "$study/transfer_repaired.py" "$out/fma" "$out/delta" "$out/repaired"   "$FORCED_887" "$out/repaired/solution.json"
PYTHONPATH=. python "$study/repaired_compare.py" "$out/repaired/model.pb" "$out/repaired/solution.json" "$out/search"
PYTHONPATH="$repaired:." CPSAT_REPLAY_DIR="$out/repaired"   python "$study/full_native.py" "$out/checked" delta
PYTHONPATH=. python "$study/mix.py" "$out/fma" "$out/delta" "$out/cold/original" "$out/cold/fma" "$out/checked"
```
