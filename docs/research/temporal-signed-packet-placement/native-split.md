# Native two-origin signed tiles

An ordinary height-8, batch-256, seven-round build supports two signed tiles when
the contract declares Tree and Indices disposable. The first tile lives in
Tree `[8,208)` and the other in Indices `[0,200)`. R3 computes the chosen
tile's physical base from the runtime header pointers. R5 uses the same
physical R3 cursor plus its signed local step. The two tiles need 40 setup
VSTOREs. The packed comparator uses 31.

| Matched native greedy arm | Charged cycles | LOAD | STORE | FLOW | VALU | ALU | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Packed | 489 | 603 | 63 | 211 | 2701 | 3313 | 805 |
| Split signed | 477 | 603 | 72 | 276 | 2629 | 3235 | 1055 |

The packed instruction list is byte-identical under the protected and explicit
Tree-overwrite contracts. Ranking the two complete native greedy candidates by
charged cycles selects split where eligible and packed under the protected
contract. These are greedy calendars and a portfolio selection over those
calendars. There is no joint CP-SAT model or optimum claim. The
[smaller matched CP-SAT comparison](cpsat.md) gives separate physical
incumbents and emission bounds for each provider.

Both layouts and seeds 123 and 9241 replay against the reference for each arm.
The split trace checks all 256 actual R3 addresses and 256 actual R5 addresses
per run against independent row arithmetic and the reference path. In each
round the two seeds use 134/122 and 129/127 Tree/Indices cursors, respectively,
on both layouts. Captures and raw prefix reads were checked before the first
write to the same word. The split stores write 160 Tree words within the
declared tile, and the Header and all memory outside the allowed regions
retain their expected values. Both arms also pass the SSA-to-machine
dataflow checker. See [native-split.json](native-split.json).

## Admission and scheduling

The opt-in field belongs to a signed parent descriptor. The relative child
names the exact same descriptor in its source geometry. Each full eight-word
read must fit its original logical prefix tile, live fields cannot overlap,
and STORE blocks cannot contain another table's live fields. The Tree tile
starts after the frozen header's potential root alias. Tree and Indices must
both have `may-overwrite` rules and each complete tile must fit its region.
No other packet family is admitted in this prototype.

The emitter captures both source bands into scratch before any setup store.
The parent reads three source VLOAD blocks and the child twelve, as in the
packed emitter. Covering writes use the actual Tree or Index region per block.
The native typed reader footprint uses `SplitPacket`, including all eight
physical words of each possible read. Staging is emitted at the first
packet round after ordinary prefix reads. The scheduler then uses ordinary
WAR and RAW edges to order the concrete reads and writes. A raw reader after
staging or an unexpected writer overlapping a staged block causes refusal.
The runtime address uses the existing prefix FMA and local signed hop. The
base delta itself takes two scalar arithmetic issues, one ADD and one SUB,
plus the stride broadcast. All helpers and retained input words contribute
to the measured resource counts above.

The reduced nine-round negative control reaches a later R7 raw LOAD after
staging. Its conservative typed bounds cover the whole Tree, so the first
diagnosed block is Tree+88. This diagnostic proves an overlap of footprints.
It does not claim that the LOAD's concrete address is Tree+88. The Index-only
signed control also fails because both complete tiles cannot fit in its single
256-word slab. Under the stronger contract the split provider is rejected
and the packed candidate preserves all of Tree.

## Full ordinary input

The exact native 932-bundle parent of the pinned retimed 929 tape recompiles
byte-identically under both contracts. It has 1,660 LOAD, 1,087 STORE, 845 FLOW,
5,420 VALU and 9,617 ALU issues before the physical retimer. Forcing the split
recipe beside its ordinary packet family is rejected under either contract.
This is the first real native admission failure with the original options.
Removing only that family leaves a second refusal on the signed-provider
guard for active WindowFlow and per-round address reuse. Removing those
options too exposes the typed late R7 raw LOAD. These last two diagnostics
alter the original graph and do not establish a full replacement schedule.
See [native-full-admission.json](native-full-admission.json).

The existing address graph explains why changing the storage region alone
does not supply the full continuation. Across all 32 original groups, R5
reads the actual R3 address through two FMAs. R8 consumes the actual R5 address
through an FMA and subtraction. R9 and R10 each continue with a factor-two
FMA using the previous address. The fixed-other-operands multiplicative
coefficients modulo 2^32 are 2863311540, 3067833784, 2 and 2, respectively.
Replacing R5 with a nonlinear signed row ordering requires paying for the
old logical cursor separately or changing the R8 continuation and its data
placement. For this specific tile, even retuning a single shared multiplier
cannot preserve the old R8 addresses with a shared bias. The old D5 pitch of
7 under its R8 coefficient gives an 8-word delta per adjacent D5 row. The two
native signed child branches have steps +41 and −39 for the same low-bit
change. Holding the later selector operands fixed, a shared multiplier
would require `41m = -39m = ±8 (mod 2^32)`. Then `80m = 0 (mod 2^32)`
forces `m` to be a multiple of `2^28`, contradicting the required delta.
This leaves branch-dependent corrections, another cursor or another codec as
distinct options. No paid full 929 split arm is admitted.

## Reproduction

Build the ordinary native scheduler extension and set `PYTHONPATH=.:packages/cpsat_lab`
with the extension importable. The full driver uses the pinned 929 scheduler
JSON from the [ordinary mixed packet address study](../ordinary-mixed-packet-address/README.md),
with a final instruction digest beginning `b4009ae5` and pre-retiming digest
beginning `d4c562eb`.

```sh
study=docs/research/temporal-signed-packet-placement
out=$(mktemp -d)
python "$study/split_control.py" "$out/reduced" > "$out/native-split.json"
python "$study/full_admission.py" "$ssa929" "$out/full" > "$out/native-full-admission.json"
```
