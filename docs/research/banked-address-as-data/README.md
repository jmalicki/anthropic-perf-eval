# Reusing the D5 row beyond address generation

Source: native final-physical/ssa.json, SHA-256 223cdc2f2ba31b22ae06508f7117579a18b08062ff258d45afabf5d746bb4e10.

Run parity_packet.py with the source path. Its 20 R6 groups use fields 0 and 1 of the same R5 packet as the two XOR operands, and the selector is the LSB of the same incoming register x. The other 12 use child banks. No two-arm vector selection can take both unmodified adjacent field vectors in lane order: two consecutive payload-start positions one word apart alias field 1 of the first item and field 0 of the second. The actual physical mapping requires moving at least 280 field words to pack all forty arms independently; lifetimes and joint feasibility can only increase that count. The existing PACK-XOR and banked alternatives already cover conventional factoring.

Allow a free pair of row-specific coefficients, and try to replace both XORs and the selector by one affine evaluation. Actual low-bit behavior f(x)=x XOR n[x&1] defeats this even before coefficient construction. On an all-zero tree up to D5, input Values 119,84,19 reach heap index 34 at D5 with lazy hash residues 0,1,2 mod 8. Choose its two child payloads to have residues 0 and 2 in selector order (a fixed XOR encoding just changes which two low-three-bit raw tree values to use). Then the output residues are 0,3,2. An affine result matching the first two gives 6 at the third. Odd multiplication by the following 4097 preserves the modular contradiction. The finite classifier exhausts all node pairs through eight bits.

The separate fourway_route.py checks reuse of a *store address*, without asserting the leases exist. R6 child select is I+i+8 or I+i+40. For banked groups 6,10,14 the existing R7 home is I+i+24. Add a discard window at I−8 and invert the second bit's store priority. The last R7 store address then becomes I+i−8+32p+16q. Across all 65,536 mask pairs per ABI this both routes the selected node and recovers 4p+2q via right shift and subtraction of the per-lane base. R8's four actual bias immediates are 255,253,251,249. With the original D5 product unchanged, combining a precomputed lane bias, the extracted digit and that product needs a shift, FMA and subtraction versus one original FMA and three VSELECTs. This adds 16 arithmetic lanes while removing three FLOW per group, before shared constants, extra address construction and the extra discard-window lease. Current I−8 would borrow protected Tree; this fragment grants it. The last store may also hit the R6 home, so overlapping R6 reads must finish or use a separate home. Because all routing address differences here are multiples of 16, multiplication/addition alone with arbitrary constants cannot synthesize the two-word spacing in the original R8 bias. This form has no arithmetic savings on the existing native continuation geometry.

## Reproduce

Use the placed SSA export from the [banked fixed-graph schedule](https://github.com/jmalicki/anthropic-perf-eval/pull/865). Compare its SHA-256 to the pinned digest above. Run from the repository root.

```sh
python docs/research/banked-address-as-data/parity_packet.py "$SSA"
python docs/research/banked-address-as-data/fourway_route.py
```

The first command reports 20 groups, 160 lanes, zero contiguous arms and a lower bound of 280 words to move for the existing placement. The exhaustive affine classifier returns eight accepted pairs at each width from three through eight. The second command checks 65,536 cases at each index base, 2054 and 2055. This finite fragment excludes concurrent clients of the four windows.
