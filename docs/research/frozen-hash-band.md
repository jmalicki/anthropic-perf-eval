# Spec-derived hash bands in the public 880 schedule

A single 880-cycle executable combines the [62-stream packet witness](frozen-packet-envelope.md)
with seventeen complete eight-lane hashes and the fused tail for D14 group 23.
The hash compiler emits 262 arithmetic slots (190 VALU and 72 ALU).
Of these, 230 have changed encodings compared with the replaced arithmetic, and
24 hash lane operations move to another issue cycle.
The packet compiler moves 124 VLOADs and 116 root XORs. Across the two
nonoverlapping operation sets, the compilers emit 820 slots. The preceding ten-band witness emitted 153 hash
slots (136 changed encodings) and kept the original hash issue cycles.

| Spec-derived region | Hash ports supplied to unchanged code | Arithmetic slots |
| --- | --- | ---: |
| D3 and D4 groups 0–7 | Lazy hash word and normalized lazy bit, eight lanes per group | 239 |
| D8 group 0 | True hash word and normalized true bit, eight lanes | 12 |
| D14 group 23 | Tail affine word, tail shift word and true parity encoded as 0 or 65536, eight lanes | 11 |

The D14 group's child consumer combines the two word taps after mixing in
the child node. Its hash region has no independent final hash-word
observation. Several lanes of the affine tap are overwritten in cycle
866 while other lanes remain live through cycle 867. Reserving the
whole vector until its latest reader incorrectly rejects this splice.
Individual output-lane lifetimes recover it.

## Compilation and boundary proof

The compiler constructs the DAG from the vendored `HASH_STAGES`. It
folds the affine shift-add stages and expands the shifted arm of the
biased middle expression using 32-bit modular arithmetic. It offers
three associations for the head XOR and both full-width VALU and
scalar ALU forms where the ISA supports them. The scalar option can
issue lanes independently. The tail mode is an explicit per-region
ABI choice. At D14, if `e = m*j+C4`, the low bit of `e` is the low bit
of `j` XOR the low bit of C4 because `m` is odd. C4 and C5 have the
same low bit. The true hash parity is therefore bit 16 of `e XOR (j << 16)`,
which is also bit 16 of `e + (j << 16)`. This yields the side FMA
and makes the shifted mask a different port type from a normalized bit.

Two reference executions identify donor lane-round sites. A separate
physical reaching-version walk proves the original operands match
the canonical formulas and rejects partially classified vector slots.
It resolves the actual constant setup using the declared frozen7
header and exact scratch sources. The caller still supplies the prehash
producers, constant setup, issue window, outside reservations and
physical tap requirements. The compiler searches scratch destinations
over the architectural address space, subject to lane bounds and live
ranges. It takes no per-operation donor issue or private destination
hints. The former sites define the enclosing window and its removed
reservations. Original producer sites remain as provenance in the report.

CP-SAT maximizes the number of vector forms under actual issue
capacities, dependencies and the selected lifetime grammar. The
combined witness closed that objective at 190/190. Associations
that serialize the head XOR miss a D3 group 0 boundary by one cycle.
Noncontiguous prehash inputs and scattered export pins are rejected.
The model reserves whole private temporaries through their final use
and tracks output versions per lane. The study does not establish a
bound outside this menu or cover the remaining donor hashes.

A final full-tape pass proves 1,592 generated word definitions and checks
143,097 scratch-word reads of retained sites against original reaching
versions or typed replacements. Memory operations remain in the same
bundles as in the input packet witness. Thirty-two fresh frozen
executions match that witness's final memory and the canonical 256
outputs. The input packet witness also matches the pinned donor's final
memory on those cases. The standalone D14 execution and the combined
tape are both 880 cycles. The combined tape also passes the strict
vendored correctness and speed suites. Tests exercise the true-state boundary and
reject a wrong coefficient, a missing branch tap and a clobbered
generated dependency.

## Reproduce

Use the no-hint packet witness from `a4b750e8` and the
[verified local public capture](public-kernels/README.md). The emitted
tape stays outside version control and the destination must be new.

```sh
CAPTURE=artifacts/public-kernels/880.kernel.json
PACKETS=/tmp/ape-880-retimed-independent.json
WITNESS=/tmp/ape-880-packets-and-hash.kernel.json
uv run python -m scripts.research.frozen_hash_band \
  --kernel "$CAPTURE" --input-witness "$PACKETS" \
  --band 3 0 --band 3 1 --band 3 2 --band 3 3 \
  --band 3 4 --band 3 5 --band 3 6 --band 3 7 \
  --band 4 0 --band 4 1 --band 4 2 --band 4 3 \
  --band 4 4 --band 4 5 --band 4 6 --band 4 7 \
  --band 8 0 --band 14 23 --split-scalar --unaligned-temporaries \
  --seconds 30 --cases 32 --witness "$WITNESS" > /tmp/ape-880-hash-report.json
sh scripts/check_upstream.sh --strict --kernel "$WITNESS"
PUBLIC_880_TAPE="$CAPTURE" uv run pytest -q tests/test_frozen_hash_band.py
```
