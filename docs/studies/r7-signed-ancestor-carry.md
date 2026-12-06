# Carrying the D3 coordinate through a signed R5 lookup

The compact signed packet plan can keep its one-FMA R5 addresses and recover a linear carry at R7. The compiler saves the already computed D3 address at the R5 bilinear lookup. R7 receives it as a separate SSA value, while the physical D5 pointer still feeds the D5 packet loads. The best measured arm takes **892 cycles** with the ordinary R3 forms restored, compared with 897 for signed R5 followed by a direct R7 index. The ordinary 883-cycle configuration still wins. [Signed R5 layout and matched controls](r5-signed-digit-selection.md)

## Which value can carry

For an ancestor ordinal n, the D3 address is `P = B + O + s·n`. At R7, the target is `Q = B' + O' + t·(16n + 15 − q)`, where `q = 8h + 4l + 2u + v` and the four digits are the mirrored R3 through R6 path bits. The native carry chooses a 32-bit multiplier M with `M·s = 16t` and puts the base adjustment and high-bit term into its existing bias palette. It adds the last three weighted bits with FMAs. For the measured tables s and t are both three, so M is 16. The calculation uses bases loaded from the current input header on both ABIs.

The signed D5 address instead varies as `P + S[h]·(l − 2)`. The R5 low-bit increment depends on h, but the ordinary R7 coordinate has a low-bit increment of −4t in both halves. Using a single affine multiplier on the physical D5 address cannot recover the ordinary target for `[24,−24]`. The compiler's source check now accepts a four-level carry when every carried group reads the intervening bilinear record, that record names the same linear ancestor, and the group has an ordinary linear R7 packet consumer. Enabling the existing carry prefix requests this path. It retains the ordinary checks on mirrored traversal and scale divisibility. [Earlier affine exclusion for the D5 pointer](signed-d5-handoff.md)

All 32 groups retain one physical R5 address FMA and two FLOW selections. The direct fallback used 128 mirrored index-update FMAs across R3 through R6 plus 32 R7 address FMAs. The ancestor arm emits 128 R7 address FMAs and uses the carried D3 address as a source in every group. The 32 original R4 Boolean bits remain live because both the signed-digit selection and the R7 carry read them. The two new carry ports do not add an anchor field or a bank. The full counts below include the shared bias constants, R3 form choices, all setup, and later consumers.

## Full native controls

| Native arm | Cycles | Arithmetic lanes | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Pinned ordinary | 883 | 52,655 | 1,655 | 95 | 861 |
| Signed R5, direct R7 index | 897 | 53,491 | 1,655 | 95 | 811 |
| Signed R5, ancestor carry, default R3 forms | 893 | 53,261 | 1,659 | 95 | 843 |
| Signed R5, ancestor carry, pinned R3 forms | 892 | 53,005 | 1,660 | 95 | 876 |
| Pinned ancestor, first 3 R7 groups with early-bit palette | 899 | 52,999 | 1,661 | 95 | 883 |
| Pinned ancestor, first 8 R7 groups with early-bit palette | 908 | 52,959 | 1,661 | 95 | 893 |
| Pinned ancestor, first 16 R7 groups with early-bit palette | 930 | 52,895 | 1,661 | 95 | 909 |
| Default-form ancestor, first 16 R7 groups with early-bit palette | 896 | 53,151 | 1,661 | 95 | 875 |

The optional early-bit palette folds l into three FLOW selections and leaves the two late bits on the FMA tail. Each selected group replaces one FMA with two extra FLOW issues before setup. With pinned R3 forms the three-group arm consumes all 883 FLOW slots and still exceeds 883-cycle arithmetic capacity by 19 lanes. The eight- and sixteen-group arms fit the pooled arithmetic budget but require at least 893 and 909 FLOW slots. The unmodified pinned ancestor arm exceeds 883-cycle arithmetic capacity by 25 lanes and remains the quickest measured signed carry.

Each tape passed symbolic dataflow and reference/frame replay on seeds 123 and 9241 under both header layouts. The ordinary pinned instructions retain SHA-256 `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. The pinned ancestor instructions hash to `483ac2cf7a2e61843fcf9ab8ed5be942aac29d40627d98072141e844aba42733`. Both hashes cover compact JSON instructions in the original order.

```sh
python -m scripts.research.r5_signed_address propose > r5-layout.json
python -m scripts.research.r5_signed_address measure r5-layout.json r7-ancestor-controls
python -m scripts.research.r5_signed_address measure r5-layout.json r7-palette-controls --palette
```

Use the solver lease for `propose` and the normal build lease for `measure`.
