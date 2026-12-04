# Fixed STORE banks for D3 child and D5 prefix delivery

The public 864 tape has 530 STORE issues with singleton addresses under the frozen7 layout. Of these, 392 scalar stores target one eight-word index bank. The 256 hot stores in the R7 address path assemble scalar fields from prior D5 packet VLOADs. A VLOAD of the index bank then supplies a whole operand of the remaining R7 address FMA. The bank does not supply the address of that VLOAD. The donor's 63 fixed tree VSTOREs and 26 Values VSTOREs principally stage packet data. The [protected-frame repair](public-864-frozen-frame.md) measures the additional work required to restore the borrowed tree and header words.

The [four-field D3 witness](d3-pointer-pair/README.md) already loads two child words and the two corresponding D5 prefix addresses. The STORE owner uses each scalar field at its original scratch location. For each eight-item group it writes both false-arm vectors to two fixed banks. Two VSELECTs produce the true-arm store destinations from the fixed per-lane bank and sink addresses. Sixteen scalar overrides write the true-arm values, either into the corresponding bank lane or into a private sink. The second override stream is rotated by one lane so coissued stores never use the same sink. Two VLOADs then produce contiguous child and prefix vectors. The original D5 FMA consumes the prefix vector.

Each group charges 32 STORE, two LOAD, and two FLOW issues. The shared address bank costs one FLOW and 23 scalar additions using the already resident one. It needs 24 consecutive disposable words and contains no per-item gather. Within a single owner, 32 STOREs require at least 16 STORE ticks and the final bank reload needs a later tick. The emitted owner attains that 17-tick bound. The visit remains subject to the surrounding packet readiness and load deadlines.

## Full-batch control

Both tapes perform all 16 rounds for 256 items at height ten. They share the same four-field D3 producer and stride-three D5 reference table. The owner starts at index offset 136, after the complete D3/D5 table. Final index stores overwrite the entire temporary bank and the original packet words. Four seeds on each header matched every reference memory word, including the indices. An exhaustive 256-mask unit test checks both returned vectors and the bank write footprint.

| Full serial witness | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
|---|---:|---:|---:|---:|---:|
| Existing scratch readout and pointer copies | 17,040 | 94,592 | 3,943 | 465 | 136 |
| Fixed STORE owner | 16,872 | 94,359 | 4,007 | 274 | 1,160 |
| Change | −168 | −233 | +64 | −191 | +1,024 |

These cycle counts measure the emitted serial fixtures. The independently scheduled result in the four-field study and the fast native 880 record use different schedules. The FLOW saving is also relative to the serial four-field witness. On the fast native 880 graph the existing D4 child path and D5 bias use three FLOW issues for each of 24 ordinary groups. The proposed two FLOW issues fit that per-group allowance. This correspondence assumes the new fields can be delivered by the original D3 packet VLOADs and sequenced with the owner's STORE and LOAD issues.

## Native placement scope

The fast native 504-word layout retains 24 D3, 96 D5 and 384 D7 payload words in the 512-word input slab. Extending the eight D3 records to hold two more fields requires 16 additional words. This owner requires another 24 words that are disjoint from its packet inputs. A static placement that keeps all three native tables live while adding those fields and the owner needs 544 words, 32 beyond the slab. The scope holds the existing table payloads and their overlapping residency. A relocated table or a proved reuse epoch changes the placement question.

The SHA-256 digests of the emitted JSON files are `349ac4a023d464f4964bcbc7948811741e4640f48962e7ff903814bdc1d4690b` for the scratch control and `ccf29c230bcaefedeaef7fc99d2242f8b58af6dbaf71220b2a372802faf7150c` for the STORE owner.

```sh
PYTHONPATH=. uv run python docs/research/d3-pointer-pair/witness.py --out "$scratch/control.json"
PYTHONPATH=. uv run python docs/research/d3-pointer-pair/witness.py --store-owner --out "$scratch/banked.json"
shasum -a 256 "$scratch/control.json" "$scratch/banked.json"
uv run pytest -q tests/test_fixed_store_owner.py
```
