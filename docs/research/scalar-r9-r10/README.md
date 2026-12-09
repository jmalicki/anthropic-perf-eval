# Scalar loads for the R9 and R10 node reads

Every raw-tree VLOAD at R9 and R10 on the balanced [#779 tape](../shared-d7-staging/sparse-splats.md) demands only lane seven. Moving seven words into the address lets a scalar LOAD write the same original lane directly. The joint transformation converts all 512 reads with no change to the 902-cycle schedule or any engine count.

Each original R9 pointer also feeds its R10 FMA with multiplier two. Raising the four private R9 bias leaves by seven and lowering the R10 addend by seven raises both node addresses by seven. The native R10 bias setup uses one subtraction to compute `9−Tree`. The joint form changes the minuend to the available scalar 2. The R10-only control uses the available 16 to raise only R10. Three other physical readers of the shared R10 bias use it in lane zero of D7 staging VSTOREs. Those lanes are outside the demanded D7 payloads. The Values-only contract leaves final Indices disposable.

| Form | Cycles | ALU | VALU | LOAD | FLOW | STORE | Scalar node reads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Balanced #779 | 902 | 10,512 | 5,185 | 1,720 | 860 | 621 | 0 |
| R10 only | 902 | 10,512 | 5,185 | 1,720 | 860 | 621 | 256 |
| R9 and R10 | 902 | 10,512 | 5,185 | 1,720 | 860 | 621 | 512 |

For every replaced load the verifier checks affine address equality, the possible concrete addresses and unchanged initial Tree provenance under both headers. It also checks exact final symbolic Values and protected memory, static frame, and the physical reference on four seeds per ABI. Each scalarized load writes one scratch word instead of eight. The fixed tape retains the original allocation and clocks. This study measures a physical rewrite rather than an SSA or allocator change.

```sh
PYTHONPATH=. python docs/research/scalar-r9-r10/replay.py
PYTHONPATH=. python docs/research/scalar-r9-r10/replay.py --r9-too
```
