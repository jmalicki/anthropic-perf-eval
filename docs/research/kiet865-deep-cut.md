# Kiet865 at the native D5–D10 cut

Kiet865 removes a child-bank LOAD and eight scalar STOREs in each regular D6 group compared with public 861. The full D5–D9 replacement still exceeds the native arithmetic budget even with free setup and frame restoration. A physical group-0 replay verifies the smaller D5/D6 path with eight packet VLOADs, two VSELECTs and no stores. Its count is useful for a provider with the matching packet layout and hash ports.

The pinned frozen-ABI tape came from Kiet1308's builder at `2a13debc6420b43e65e2f9f16e79836321ffb537`. The SHA-256 over compact JSON instructions is `c7b31c595738d19b3e0e8ba1b91f7d226afcecd667f617615c807ab2c5401ea3`. The nine traced seeds are 1, 123, 9241, 0, 2, 7, 17, 42 and 2026. Each path completes in 865 cycles and matches the frozen reference output. [Public archive and capture recipe](public-kernels/README.md)

## Physical issue costs

The trace verifies all 1,280 exact D5–D9 prehash XOR words and all 256 actual D10 payload addresses. A group has eight items. The table gives the sampled warm issue increment as each set of output ports is added, for Kiet groups 0–30. It excludes earlier hash outputs and input-independent setup. Pooled arithmetic charges all eight lanes per VALU and one per ALU. Ranges in ALU and VALU reflect different bindings of the same pooled count.

| New exports | ALU | VALU | LOAD | STORE | FLOW | Pooled arithmetic |
|---|---:|---:|---:|---:|---:|---:|
| D5 prehash | 8 | 1 | 8 | 0 | 1 | 16 |
| D6 prehash | 8–16 | 0–1 | 0 | 0 | 2 | 16 |
| D7 prehash | 8–16 | 1–2 | 9 | 8 | 1–2 | 24 |
| D8 prehash | 8–16 | 0–1 | 0 | 0 | 2 | 16 |
| D9 prehash | 8–16 | 1–2 | 8 | 0 | 3 | 24 |
| D10 address | 0 | 2 | 0 | 0 | 0 | 16 |

Group 31 packs the D8 child choice and adds one LOAD and two STORE issues, with one fewer FLOW than the corresponding strided path at D8. The traced union over all groups charges shared issues once. The D10 data read and consumer XOR stay in the native exterior.

| Whole deep cone | ALU | VALU | LOAD | STORE | FLOW | Pooled arithmetic |
|---|---:|---:|---:|---:|---:|---:|
| Warm | 1,544 | 255 | 801 | 258–262 | 318–319 | 3,584 |
| With donor setup | 1,974–2,009 | 259 | 862 | 351–355 | 321–322 | 4,046–4,081 |

The 61 setup LOADs are 60 original-tree VLOADs over logical nodes [31, 511) and one reload of a written Indices version. In the fixed seven-word exterior, the same three exact raw spans identified in the 861 study can be supplied by existing loads. The portable and eight-word exteriors have zero whole-span matches. This gives a literal setup-accounted cost of 859 or 862 LOAD before any layout translation. It leaves 10 slots on woven seven and ten on woven eight. The sampled whole capture writes protected addresses [6, 518), containing one header word and 511 tree words, and uses 32 Indices words. The full capture leaves those protected words changed. A wrapper retaining those clobbers would need at least 64 covering memory write issues to restore 512 independent addresses, plus an original-word supply. The count screen gives frame restoration for free and therefore applies even if a composed layout avoids those clobbers. [Native load ownership and frame](d5-d9-slot-budget.md)

## State ports and joint screen

All 256 D8 and all 256 D9 states are true at the raw-node consumers. D4–D7 stay lazy. Every D9 node comes directly from original tree memory, and every D10 node is reached by a scalar LOAD at the frozen raw address. The native boundary accounting already admits the D10 address on either ABI without an additional issue. The fixed native arms need 512 C5 XOR lanes and the portable arm needs 256 because its D9 conversion is retained. With setup free, Kiet865 therefore costs 4,096 pooled lanes for either fixed arm (166–176 over) and 3,840 for portable (196 over). A whole-group switch from 861 to 865 saves at most one LOAD per regular group and increases warm arithmetic. At D6 alone, Kiet uses 16 lanes and two FLOW, versus 12–16 lanes, one FLOW, one LOAD and eight STOREs in 861. The D5 record and D7 anchor format still have to match a splice. [Exact state and terminal-port accounting](d5-d9-boundary.md)

Consider a generous mixed menu with 861 or 865 as the complete D5–D10 producer for each of the 32 groups, plus the 27-LOAD-credit native late provider. Grant each donor a compatible memory epoch and scratch allocation, and delete every issue shared among groups within either donor. Then choose the minimum of the two remaining exclusive charged arithmetic counts at each group, independently on each seed. This prices even less work than any common exact cover of the witnessed group providers. The result is 3,274–3,311 pooled lanes. Adding 512 for the two existing state adjustments and 174 for the late provider gives 3,960–3,997 against 3,920 on woven seven and 3,930 on woven eight. The worst sampled path is therefore over by 77 or 67 lanes, respectively, even with this setup relaxation. This screen covers the two complete-group encodings and that late option. It leaves cross-provider sub-group rewrites and changed hash-state representations open.

## Group-0 replay

The selector regenerates the original eight D5 VLOADs and their D5/D6 consumers at PCs 72–110, spanning nine occupied original ticks. It removes pointer production, gates the two external hash boundaries with values from the frozen path, and reconstructs each full-width memory read from its actual reaching store or original input. It checks both physical select arms, all retained pre-bundle scratch reaching versions and both eight-word mix exports against the independent traversal. The replay supplies 33 scratch live-in versions and a read-only packet frame. The two exported mixes are verified independently of the supplied round states by checking the canonical state XOR the canonical node. The region verifies the original calendar with warm inputs and does not price a compact schedule or native placement.

```sh
python -m scripts.research.public_d5_d9_cone "$PUBLIC/865.kernel.json" \
  --score 865 --setup-loads --group-costs --boundary --seeds 1 123 9241 0 2 7 17 42 2026
python -m scripts.research.public_d5_d9_cone "$PUBLIC/861.kernel.json" \
  --score 861 --setup-loads --group-costs --seeds 1 123 9241 0 2 7 17 42 2026
python -m scripts.research.kiet865_child_window "$PUBLIC/865.kernel.json" \
  --seeds 1 123 9241 0 2 7 17 42 2026
```

For each pair of reports on the same seed, the relaxed mixed arithmetic count is the sum of `min(row861.exclusive_charged.arith, row865.exclusive_charged.arith)` over matching group rows. Reports contain identifiers and counts. The recipe commits no tape.
