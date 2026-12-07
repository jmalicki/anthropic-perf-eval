# Reuse a loaded record field as an address

The full affine-offer solver returned the 883-cycle native tape with its original encodings. The same frozen inputs take 861 cycles on the pinned public reference. Their 45,824 hash, terminal-correction and node-XOR lanes agree. On seeds 123 and 9241, the native tape spends 1,008 more lanes on index and address arithmetic and 192 more on broadcasts. The 861 tape uses 29 additional LOAD and 1,339 additional STORE slots. Its public frame permits writes to the header and tree. The separate 912-cycle repair preserves the stronger frozen frame for that specific tape. [Native model and tape](native-boolean-select-fma.md) · [Public reference](public-kernels/README.md) · [Frame repair](public-861-frozen-frame.md)

| Address phase | Native 883 | Public 861 | Difference |
| --- | ---: | ---: | ---: |
| R3 | 272 | 256 | 16 |
| R5 | 448 | 256 | 192 |
| R7 | 512 | 0 | 512 |
| R9 | 512 | 256 | 256 |
| R10 | 256 | 256 | 0 |
| R14 | 256 | 224 | 32 |
| Total | 2,256 | 1,248 | 1,008 |

## Which work is compulsory

The native R7 producer forms `p7 = FMA(b6, -3, FMA(p5, 4, bias(b5)))`. R9 similarly forms `p9 = FMA(b8, -1, FMA(p7, 4/3, bias(b7)))`, with the coefficient and biases in 32-bit word arithmetic. The archived `c0...` issue dates agree with the hint for all 12,027 ordered SSA operations. Each of the two address FMAs at each of the 32 groups in R7 and R9 maps to a distinct unconditional unit interval in the original capacity-six VALU cumulative. Those 128 issued FMAs charge 1,024 lanes to the 52,637-lane certificate. The public D5 packet instead carries four D7 pointer fields through stores and a bank reload into the D7 gathers. The public R9 then uses one subtraction per item. [Public address provenance](d5-d9-reload-frontier.md) · [Native fixed-calendar bank comparison](store-routing-calendar/README.md)

At 860 cycles the pooled capacity is 51,600 lanes. At least 1,037 of the currently charged lanes must disappear or move to a different engine. Matching the R7 and R9 donor counts would release 768 gross lanes and leave 269 to find under perfect packing, or 482 if the existing 213-lane endpoint loss survives. Matching the entire observed address difference leaves 29 lanes to find even under perfect packing. These subtractions are a screen for the replacement budget. Constructor work, new address handling and engine readiness all count against it.

## First SSA transformation

When an existing packet load returns a field that provably equals a later computed address, feed the live field directly to the later memory instruction. The initial match requires the computed vector address to have only scalar lane readers at LOADs and requires every field to have a unique reaching store. Use the same two proved Boolean lane values for the record choice and address expression. Enumerate their four combinations and require equality of header-relative address expressions for each reachable row, including modular offsets and the full original memory footprint. Reject unknown intervening writes, unresolved lane aliases, and observed or independently live address intermediates. Keep the existing packet load and the memory annotations of every rewired consumer.

Run a matcher in `TransformPass` before `ComputeDependencies`. Use `SsaGraph` to identify the vector-to-scalar lane uses, `ValueFacts` and `TemporaryMemory` for address and word-version certificates, and `Surgery::replace_uses` plus DCE for the rewrite. This complements the existing store-to-load forwarder, which substitutes an entire same-address load with its stored SSA value. The candidate retains the packet read and substitutes an arithmetic producer with one of its fields. [Memory forwarder](../../scheduler_rs/src/kernel_builder/transform/memory_forward.rs) · [Word version analysis](../../scheduler_rs/src/kernel_builder/transform/temporary_memory.rs) · [Pass entry point](../../scheduler_rs/src/kernel_builder/pipeline/passes/transform.rs)

The native D5 records currently spend three words per row on data. Four pointer fields per row would add 128 words to the 504-word D3/D5/D7 data layout, exceeding the 512-word input lease by 120 before padding or a bank. A producer follow-up needs to prove late reuse of an expired version or price a differently packed representation, including any restoration. The generic initial rewrite takes fields already present. An upstream pass could later propose compatible pointer fields and jointly price that producer change. The prior R7 bank experiments already expose the LOAD deadline and capacity risks of a new reload. [Native packet geometry and calendar](store-routing-calendar/README.md)

## Paired fixture

Use a height-six tree with at least 80 tree words, 32 index words and eight active outputs. Initialize four eight-word records in the index lease. Record `2h+l` contains a data payload and a pointer field `T+48+16h+8l`. Each active lane derives `h` and `l` from a black-box input value and reads one record using an existing VLOAD. Use both fields in an independently live term of the output, so their setup stays live in both arms. In the control, compute the raw-tree VLOAD address using `FMA(h,16,T+48)` followed by `FMA(l,8,mid)`. In the transformed arm, use that record's pointer field as the same raw-tree VLOAD address for that lane. Each output also consumes the loaded tree word. Keep the two address FMAs exclusively on the control address path so DCE can retire both.

Interpret and lower each arm through the ordinary SSA pipeline. Require complete memory equality on both header shapes, 16 fewer weighted arithmetic lanes, and identical LOAD, STORE and FLOW issue counts after DCE and allocation. Require refusal if one reachable pointer field differs, an intervening write can change its version, or the computed address has an independent reader. Count the first fixture from existing initialized fields. Price all field creation, packing and restoration separately in a follow-up using the same canonical input and the unchanged compiler arm.

## Reproduce the census

```sh
python -m scripts.lane_role_attribution "$NATIVE_AFFINE_883" "$PUBLIC_861" \
  --seeds 123 9241 --target-cycles 860
```

The canonical native and public instruction-list digests are `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b` and `e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4`. To check source membership, select native `tree_access` `multiply_add` SSA operations in rounds 7 and 9. Join their ordered positions to the corresponding `c{i}` clocks by archived hint date, then count only those with an unguarded unit-size, unit-demand interval in `cumul_valu`. Each of the two rounds yields 64 intervals. [Lane tracer](../../scripts/lane_role_attribution.py)

## Relative-field and lease screen

The archived records occupy relative offsets `[0,24)`, `[24,120)`, and `[120,504)` for D3, D5, and D7. Their three payload words per row fill every position in those ranges. Including all eight words of each possible read extends the footprint through offset 508. The last D5 read ends at offset 125, so its existing VLOADs cannot deliver a tail sidecar. A new machine word per D5 row needs 32 words, 24 beyond the eight positions outside the payload. The 32 possible five-bit row ordinals can be packed into five words. Five words fit only if some read padding is reused, and this still requires a new delivery and decode. A separate LOAD on each of the 256 paths exceeds the fixed 860-cycle LOAD budget by 191 issues, even granting one LOAD per decoded ordinal.

The archive completes its packet stores by tick 103. The first and last D3, D5 and D7 read ticks are 38–697, 71–738 and 104–769, and the second D3 visit continues through tick 859. Moving whole fields between the three table regions would require a more precise version or range proof than retiring one entire table before loading the next. The capacity result holds while the original table contents and visible readouts are retained. It leaves row-specific retirement or a different regional calendar to a separate experiment.

The native D7 address can use the earlier address `p5 = I + 24 + 3r` and a shared branch correction `3(2h+l)` in `p7 = 4*p5 - 3I + 33 - 3(2h+l)`, where `I` is the indices pointer on the current header. The four branch corrections fit in one word as four nibbles. The checker exercises all 256 combinations of row, two branch bits and two headers against the source expression and checks the complete original VLOAD window. No row-specific address word is needed for this representation.

### Fixed-calendar storage diagnostic

A hand-placed scalar descriptor store and reload fit in the unused tail at Values offset 253, which is input-slab offset 509. The lease begins after the initial-input phase and ends before the first final value store. The additional operations are two literal LOADs at ticks 103 and 108, a scalar ADD at 150, a STORE at 151 and a scalar reload at 411. The final output overwrites the borrowed word. The probe checks the original scratch binding and uses four previously unused scratch words. Both the seven- and eight-word headers, each with seeds 123 and 9241, replay the complete final memory unchanged at 883 cycles.

This is a storage and cost diagnostic. It carries an otherwise unused scalar descriptor, with one ALU, three LOAD and one STORE issue charged. Only 15 of the 32 source R7 bias selectors issue after the reload. Every VALU slot between the reload and the lease end is occupied. A late FLOW address setup would start at tick 747, after the last available in-lease LOAD slot at 617. A compiler provider needs a proved lease and must cost its address, delivery and register lifetime before claiming savings from any dependent rewrite.

### Fixed-body resource screen

The shared full-bias form uses one VALU and three FLOW issues per R7 group. Relative to the source's two VALUs and one FLOW, it saves eight arithmetic lanes and adds two FLOW issues. Its two extra scalar biases each charge a SUB and a broadcast, 18 arithmetic lanes in total. An alternative builds the two-bit rank and bias with VALU and then forms the address. It uses three VALUs and no FLOW per group. The source contains no matching ready rank FMA for these R7 predicate pairs.

Holding every other issue fixed, enumerating the two relative forms across the 32 groups gives the cheapest 860-cycle FLOW-feasible mix at **eight more arithmetic lanes**. At 883, the minimum is **70 fewer arithmetic lanes** from 11 full-bias sites including shared setup. Applying full bias to all 32 groups would require 925 FLOW issues. These are aggregate counts with issue dates and scratch placement granted. The borrowed-word calendar above has the opposite scope of a fixed placement, before any dependent address rewrite.

Run the exact finite and replay screen on the archived full affine native run.

```sh
python -m scripts.research.packet_relative_field_screen "$NATIVE_AFFINE_ARCHIVE"
```
