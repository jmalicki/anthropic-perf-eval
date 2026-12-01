# Dispatching and relocating the framed 880 donor

This study uses the pinned public 880-cycle program for the height-10,
256-item, 16-round benchmark. It builds on the
[888-cycle frozen frame](public-880-frozen-frame.md). The native arm is the
existing [895-cycle graded build](address_forms_producer.md). Each guarded
image is generated once and replayed unchanged under both simulators.

## Measured cycles

| Image | Frozen7 | Header8 |
| --- | ---: | ---: |
| Standalone framed donor | 888 | — |
| Standalone relocated donor | — | 1,112 |
| Guarded framed and relocated donor | 891 | 1,115 |
| Guarded framed donor and native fallback | 891 | 895 |
| Standalone native control | 895 | 895 |

Each applicable image and layout completed 148 strong replays. The corpus
uses 66 ordinary cases and eight cases with full-width and boundary
32-bit inputs, with each case replayed both before and after workspace
perturbation. Both exact guarded images also passed the strict vendored
frozen correctness and speed suites.

The header8 relocation checks 3,343 static memory issue sites. It
retargets 795 vector loads and reuses 571 already available addresses,
including 496 stores and 75 loads. The packing model selected 90 vector
adjustments covering 535 scalar requests. The 224-cycle standalone
difference consists of two header-entry bundles, two new spill bundles
and 220 address-adjustment bundles. The resulting cycle counts are
constructive upper bounds for this donor-derived benchmark and layout
contract. The address proof is conservative over the allowed input words.
Agreement with the independent reference is established by the replays.

## Layout and memory

The adapter reads the tree-base field at header word 4. It dispatches on
the two values supplied by the benchmark image builders, 7 and 8. The
native fallback reads the header vector during its own startup. A delayed
hash broadcast keeps that startup from writing any scratch word the
frozen arm reads at entry. The three guard bundles cost the native arm no
additional cycles.

The genuine header8 arm keeps the donor's logical coordinates. Physical
word `a + 1` represents logical word `a`. The entry adapter constructs the
seven-word header view and root in scratch. The original local header
travels through the frame backup separately and is restored. Physical
word zero stays untouched. A resident backup covering logical words
`[246, 254)` moves to unused index space, which frees eight scratch words
for the rebasing vector. The spill is reloaded and restored in the
existing drain.

The physical lowering uses per-word reaching definitions. It moves a
vector load's live reads one lane forward when that lane remains available,
or shifts the destination one word back when the added destination is
dead. It can also reuse an existing scratch version when finite-set
execution proves it holds a particular address plus one. It pushes a bias
through compatible producers whose consumers all request that bias.
Remaining uses receive an explicit scalar or vector adjustment. The
packing model groups address reads fed by a vector producer, subject to
old-value consumers, scratch occupancy and issue capacity.

Finite-set execution checks the concrete emitted header8 arm at every
memory slot, including each vector footprint and each additional spill
operation. The frozen frame's own save/restore check also runs during
generation. Final replay compares all 256 values to the independent
reference and compares the entire header, tree and local extra RAM to
the entry image. The donor may borrow the first 256 logical words while
it runs and use the index array as disposable storage. The reference comparison holds the four early-read index words at offsets
36 through 39 at zero. Paired tests perturb the other 252 index words and
fill the entire local extra RAM tail with nonzero words.

## Reproduction

Use an existing pinned capture as `$archive`. The repository capture CLI
documents how to obtain and verify it. Keep generated programs under the
ignored `artifacts/` directory.

```sh
uv sync --locked
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.verify_address_execution_contracts \
  --out artifacts/abi-native
uv run python -m scripts.research.public_880_dual "$archive" \
  --out artifacts/abi-dual --native artifacts/abi-native/graded.kernel.json
sh scripts/check_upstream.sh --strict \
  --kernel artifacts/abi-dual/donor-dual.kernel.json
sh scripts/check_upstream.sh --strict \
  --kernel artifacts/abi-dual/donor-native-fallback.kernel.json
```
