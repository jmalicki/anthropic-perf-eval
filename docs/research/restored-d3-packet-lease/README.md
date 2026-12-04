# Restored D3 packet lease

The cold 883 reserve recipe uses 24 input words for D3, 96 for D5, and 384 for D7. A fourth D5 field needs 32 additional words. Moving D3 into its original tree band, heap words `[7,31)`, frees the missing 24 input words. Setup saves the original three vectors from the loads it already issues to build the packet. The final restore writes those vectors back after the last D3 packet observer.

The lease requires a borrowable tree region and a plain three-word record at its own source band. The emitter audits the actual full-width memory observers between the covering write and restore. The staging must wait for the original source loads. The restore must wait for every D3 packet read, including the second visit at R14. Full VLOADs include padding beyond the payload, so any adjacent lease must also account for the last D3 window, which reads through heap word 35.

The reordered input layout keeps D7 contiguous at `[0,384)`. D5 occupies `[384,512)` in the four-word cases. Its lookbehind window starts four words before each row and ends at word 512 on the final read. D5's children are at load lanes six and seven, so R6 keeps its strided readout. R8 also keeps the ordinary D7 strided readout. There is no split D7 table or raw-tree fallback on D7. A linear R7 user can carry the even D5 stride because the required scaling is exactly `4 × 3 / 4 = 3`.

## Cold reserve replay

| Variant | Cycles | ALU | VALU | LOAD | FLOW | STORE | Peak live scratch |
|---|---:|---:|---:|---:|---:|---:|---:|
| Original | 883 | 10,471 | 5,273 | 1,655 | 861 | 95 | 1,224 |
| Restored D3, original D5 and D7 offsets | 884 | 10,479 | 5,275 | 1,662 | 860 | 98 | 1,278 |
| Restored D3, reordered three-word D5 | 884 | 10,454 | 5,278 | 1,674 | 860 | 98 | 1,283 |
| Four-word D5, ordinary D7 carry | 887 | 10,451 | 5,285 | 1,710 | 862 | 102 | 1,371 |
| Four-word D5, 16 staged D7 anchors | 888 | 10,483 | 5,297 | 1,710 | 846 | 102 | 1,334 |
| Four-word D5, 32 staged D7 anchors | 889 | 10,527 | 5,304 | 1,706 | 830 | 102 | 1,445 |

Every variant retains all 32 configured R3 address sites and passes strict dataflow verification. Each also passes the protected-frame comparison for both seven- and eight-word headers on four seeds. In the full-anchor arm, 256 logical scalar copies move the D5 anchors into vectors, while the R7 lookups remove 32 selects. The arithmetic floor is 883 cycles for this arm. This experiment makes room for the staged anchors and measures their cost.

From the repository root, build and install the release extension before replaying.

```sh
python scripts/build_slot.py run --slot any-build --who restored-d3-replay --purpose "Build and replay restored D3 packet lease" --minutes 5 -- \
  sh -c './scripts/build_scheduler_rs.sh --release && PYTHONPATH=. uv run python docs/research/restored-d3-packet-lease/replay.py scratch/restored-d3'
```

Use a fresh output path whose parent already exists. The recipe writes native instruction tapes, scheduler JSON, and a replay receipt.

## Why the existing 880 tape cannot release an input D3 row early

The [packed 880 tape](../packed-pooled-880/README.md) issues its R3 D3 loads over ticks 37–693 and its R14 D3 loads over ticks 253–857. The R5 loads already issue over ticks 71–734 and R7 loads over ticks 102–765. On both headers, the finite address sets for each D3 load contain every one of the eight D3 row starts. The overlap rules out an unconditional release of an input D3 row for D5 or D7 on that fixed tape. The restored-tree recipe changes the physical backing for both D3 visits and therefore does not depend on a release interval between them.

Run `PYTHONPATH=. uv run python docs/research/restored-d3-packet-lease/audit_880.py` to reproduce the timing observations on seeds 123 and 9241 and the finite address-set check for all 512 D3 loads under both headers.

### Sharing setup offsets for stored pointers

With `chain_setup_offsets` enabled on a packet anchor, each later pointer field can reuse the same field from a previously emitted row in the same backing region. Clearing the lowest set bit of the row number chooses a power-of-two row distance. For an arithmetic progression of addresses this reduces the number of distinct literal increments to logarithmic in the number of rows. If the earlier field is unavailable or the region differs, the emitter uses the original base address. Packet addresses, fields, memory footprints and runtime consumers retain their original meanings.

The 32-row staged D5 pointer case takes 888 cycles. Against the ordinary 889-cycle setup, LOAD falls from 1,706 to 1,681 and FLOW from 830 to 828. Arithmetic remains 52,959 lanes and both tapes issue 102 STOREs. Machine-to-SSA checking and all eight full reference/frame replays pass. The source variant is `anchor-chain` and its ordered instruction SHA-256 is `05a578471dc381fffb01c89aa38e93e5e1b845440c70b29e55b76bb5526f8b80`.
