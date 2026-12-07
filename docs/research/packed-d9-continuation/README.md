# Paid D9 continuation for two signed packet hops

A tagged word can carry the physical packet address through both signed FMAs and preserve the D9 rank in its upper half. The lowering moves work to the packet reads and leaves just one shift before the ordinary two-bit D9 suffix. It ties ordinary rank reconstruction when it must form the normalized R6 branch bit. It saves one VALU per group when that bit is independently live.

## Address and rank equations

Let `F` be the tree base, `I=F+2047` the index base, and `g` the D3 tile. The pitch-63 control uses `P3=I+30+63*g`; pitch 64 uses `P3=I+25+64*g` for the five-word-offset load windows. With mirrored bits, one for left, define

```text
A = 24 - 15*b3       S = 1 - 2*b4
B = 3 - 6*b5         T = b6 - 2
P5 = P3 + A*S        P7 = P5 + B*T
prefix = F + 574 + 64*g - 32*b3 - 16*b4 - 8*b5 - 4*b6
raw9 = prefix - 2*b7 - b8
```

At pitch 63, a uniform affine rebase of P7 that preserves the tile contribution must have multiplier `64/63` modulo 2³². That multiplier is divisible by 64, so it cannot recover the low rank bits. At pitch 64, the multiplier must be odd. The mixed difference of `B*T` in `b5,b6` is −6, which survives an odd multiplier. The desired prefix has zero mixed difference. Flipping either bit or exchanging the pair changes the sign of that difference at most.

The ordinary control carries the P3 address and the necessary branch words. It forms `q3=2*b3+b4` and `q5=2*b5+T`, then applies `−16*q3` and `−4*q5` to `F+566+64*g` with two FMAs. The early FMA can overlap the later branch generation. The origin comes from `P3−1506` at pitch 64 on either header. At pitch 63 it uses a `64/63` FMA from P3 with a separately prepared header-dependent bias. Both cases leave the same two-bit suffix.

## Packed lowering

Use `U=2^16`, `sigma=32/15 mod U`, and `tau=4/3 mod U`. Let `beta5=8+24*sigma` and `beta7=12`. Division here means multiplication by the odd modular inverse. Form a packed P3 with the original physical address in its low half and `F+574+64*g−beta5−beta7` in its high half. This is still one affine FMA in `g`; the runtime header-dependent base setup is emitted and charged.

Replace the existing literal choices and signed digit with

```text
A' = A + 8*U          S' = S + sigma*U
B' = B - 4*U          T' = T + tau*U
packed5 = packed3 + A'*S'
packed7 = packed5 + B'*T'
```

In 32-bit arithmetic, the product of the two high tags vanishes. The first product adds the tag `8*S+sigma*A = beta5−32*b3−16*b4`. The second adds `−4*T+tau*B = beta7−8*b5−4*b6`. The physical sums fit in their low halves. Each packet load gets its physical pointer via `packed & 0xffff`; the D9 prefix is `packed7 >> 16`.

The native signed lookup can form `T` directly from the full lazy hash as `lazy | −2`. That operation leaves all high bits one. The packed route therefore emits `lazy & 1` followed by addition of the tagged constant. The extra instruction disappears when normalized `b6` is already live for another consumer. Leaving `T` unchanged and only tagging `B` cannot recover both bits: the fixed coefficient of `b6` would require the same tag for both values of `B`, eliminating information about `b5`.

A VLOAD consumes the full pointer word. LOAD_OFFSET selects a scratch lane before dereferencing that lane's full pointer. Neither operation truncates it. The physical masks and D9 shift are counted, and no existing packet selection operation is credited with doing them.

## Measured issue counts

Every dynamic row includes all three signed packet pointers and the final D9 address, including `−2*b7−b8`. Each uses three FLOW and 24 packet LOAD issues per eight lanes, and a diagnostic raw-node consumer adds eight LOAD issues to every arm. The setup column is the once-per-kernel cost emitted by the probe.

| Pitch | Lowering | VALU per group | Setup |
|---:|---|---:|---|
| 63 | Ordinary P3 rebase | 11 | 16 LOAD, 2 ALU, 1 FLOW, 14 VALU |
| 63 | Packed, direct signed-bit control | 11 | 15 LOAD, 3 ALU, 13 VALU |
| 63 | Packed, independently live normalized bit | 10 | 14 LOAD, 3 ALU, 12 VALU |
| 64 | Ordinary P3 rebase | 11 | 14 LOAD, 1 FLOW, 13 VALU |
| 64 | Packed, direct signed-bit control | 11 | 15 LOAD, 3 ALU, 13 VALU |
| 64 | Packed, independently live normalized bit | 10 | 14 LOAD, 3 ALU, 12 VALU |

The matched ordinary control has the same counts whether supplied a normalized bit or fed the raw hash. The microprobe pays for all newly formed constants; sharing with a larger program may change startup counts. A native use needs evidence that the normalized bit survives independently and that earlier pointer masks fit the calendar. This fragment assigns no full-kernel cycle credit.

Both machine interpreters checked all 512 paths per arm. The probe tests every projected and packed field, issues real width-eight VLOADs, and checks the final raw D9 address through a load of the expected tree node. [Emitted issue receipt](receipt.json)

```sh
uv run python scripts/build_slot.py run --slot any-build --who packed-d9 \
  --purpose 'Verify paid signed D9 continuation' --minutes 3 -- \
  uv run python -m scripts.research.packed_d9_continuation
```
