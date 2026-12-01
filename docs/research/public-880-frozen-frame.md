# Preserving the full 880 donor on frozen7

A wrapper around the complete public 880-cycle program runs in **888
cycles** and preserves the header and tree of the seven-word frozen ABI.
The final values agree with the frozen reference. The index array is
disposable at exit under the values-only frame. The witness measures
the preservation cost on the donor calendar. The local eight-word ABI
and a from-scratch compiler reconstruction are separate measurements.

## Proven address envelope

The pinned program is the Sakauma 880 capture at source commit
`cb2e0554`. The constructor verifies the canonical instruction SHA-256
`40df13783044d0d9f41c58cf749978663383cef8e956a02171d736581c64cfb4`
using the public archive manifest. [Provenance and archive instructions](public-kernels/README.md)

The fixed header is `[16, 2047, 256, 10, 7, 2054, 2310]`. The
2,566-word image has header `[0,7)`, tree `[7,2054)`, index
`[2054,2310)`, and value `[2310,2566)` ranges, with no trailing room.
The native benchmark reference starts with **all 256 indices zero**.
The wrapper proof uses only the four initial zero words `[2090,2094)`
that the donor may read before a definite store. It treats the other
252 index words and all tree and value words as arbitrary unsigned
32-bit contents. The four-zero condition alone establishes preservation
of donor behavior under the wrapper. Agreement with the independent
reference is tested on standard all-zero-index inputs. In the
perturbation checks, the reference still runs on that standard entry
while the wrapper receives arbitrary contents in the other 252 cells. A
separate regression leaves all 256 entry index words unconstrained and
checks that the abstract address envelope is identical. The reference
comparison retains the four-zero precondition.

The straight-line abstract interpreter uses finite sets or the full
word domain. Each operator overapproximates its result, and each load
and store requires a bounded, in-image address set. A singleton store
address is a definite write. A variable address joins the old and new
values for each possible target. Loads and scratch operands see
pre-bundle state. The access proof includes every lane of each vector
load and store.

| Address class | Read envelope | Write envelope |
| --- | --- | --- |
| Header and tree | `[0,2054)` | `[0,256)` |
| Index | `[2054,2062)`, `[2070,2078)`, `[2086,2094)`, `[2102,2110)` | Same four spans |
| Values | `[2310,2566)` | `[2310,2566)` |

The possible and definite protected write sets coincide. The donor
dirties **7 header and 249 tree words**, one contiguous run with
**32 eight-word blocks**. The last possible donor touch of `[40,256)`
is at bundle 709, and the last possible touch anywhere in the dirty
run is at bundle 867. Exactly 224 index words lie outside the donor
access envelope, including the wrapper's private spill range
`[2124,2284)`.

## Scratch and issue costs

At entry to donor bundle 433 all 256 words in the dirty run have been
overwritten. Backward per-word liveness leaves 352 scratch words
available at this cut. Those words contain only 12 disjoint contiguous
eight-word spans, even at arbitrary bases. Holding every
backup in unsplit vectors across the cut would require 32 spans with
the donor's original scratch allocation. This cut leaves split
storage, different allocations, and earlier restores proved by a
finer memory analysis open.

The wrapper reuses 32 original vector loads for the complete backup
windows and takes the final two protected words from one more donor
load as scalars. The original windows at bases 0, 7 and 14 overlap.
Their restores agree on both shared words. The constructor spills
20 vectors to 160 untouched index words and holds 12 vectors and two
scalars in 98 of the donor's 99 unused scratch words. The remaining
word supplies zero. Scratch operands for relocated loads keep their
original reaching definitions. A provenance checker recomputes the
envelope and checks slot limits, scratch interference, spill reads
after commit, and restored entry words after the last possible donor
touch.

| Added operations | Count | Coissued with donor |
| --- | ---: | ---: |
| ALU | 27 | 25 |
| VALU | 11 | 11 |
| Flow | 26 | 26 |
| Load | 20 | 20 |
| Store | 54 | 39 |
| **Total** | **138** | **121** |

The 20 loads reload spill vectors. The stores comprise 20 spill
stores, 32 vector restores, and two scalar restores. One inserted
bundle before donor bundle 42 carries two spills and two scalar
copies. Seven appended bundles finish restoration. With the donor
calendar fixed, both load slots are occupied through bundle 860.
If spill reloads use only free load slots, only seven donor store
slots remain after the first reload can commit. This leaves 13
vector restores and requires at least seven additional bundles
at two stores per bundle. The witness meets this suffix bound under
those constraints. The complete eight-cycle overhead is a
constructive upper bound.

## Reproduction

The full run checks 66 seeds twice for 132 stronger-memory replays.
Every run takes 888 cycles. The strict vendored upstream harness
also passes at 888. The negative tests overwrite a live donor
pointer and then observe the changed load address, and remove a
restore and then observe a final protected-word mismatch.
Both mutations are also rejected by the static verifier. A separate
archive regression checks that a single changed donor instruction fails
the pinned digest.

With the verified 880 capture available at the path shown, run from
the checkout.

```sh
archive=artifacts/public-kernels/880.kernel.json
uv run python -m scripts.research.public_880_frame "$archive" \
    --emit artifacts/public-kernels/880.framed.kernel.json
PUBLIC_880_TAPE="$archive" uv run pytest -q tests/test_public_880_frame.py
scripts/check_upstream.sh --strict --kernel artifacts/public-kernels/880.framed.kernel.json
```

The constructor accepts other local archive paths as its positional
argument. The output JSON is optional and belongs in the ignored
artifact directory. The proof, constructor and tests are checked
in with the archive digest. [Address proof](../../scripts/research/frozen_frame_envelope.py) ·
[Constructor and verifier](../../scripts/research/public_880_frame.py) ·
[Regression tests](../../tests/test_public_880_frame.py)
