# Mixed packet address from an existing bias

An ordinary (h=10, b=256, r=16) Values-only compiler build with the
selected mirrored, child-first packet band reaches 936 cycles. The typed-plan
886 build uses the same broad Tree storage and shallow packet families. It
also supplies more explicit emitter and selector choices. Its 30 form-B
addresses are absent from the ordinary portfolio. Their first common
opportunity is visible after address reuse in SSA, before dependencies or
scratch placement.

For a three-bit address with predicate vectors (b_0,b_1,b_2), scalar stride
(s) and base (A), the mixed cover computes

```text
bias = select(b0, A+4s, A)
rank = multiply_add(b1, 2, b2)
addr = multiply_add(rank, s, bias)
```

All arithmetic wraps at 32 bits. The original address vector stays the same
for every leaf load and every later affine carry. The 32 matched addresses
have three Boolean leaves and an exclusive rank computation. All 32 can
reuse the same existing high-bit bias, produced from the same base scalar
and offset −12 already used by the original computation. The checked source
record gives the number of materialized offsets as zero.

| Native arm | Cycles | ALU | VALU | FLOW | LOAD | STORE | Arithmetic lanes | Fixed binds floor |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary layout | 936 | 9,705 | 5,440 | 814 | 1,659 | 1,087 | 53,225 | 907 |
| Mixed cover C | 932 | 9,617 | 5,420 | 845 | 1,660 | 1,087 | 52,977 | 904 |
| Rank-carry control E | 937 | 9,672 | 5,444 | 814 | 1,658 | 1,087 | 53,224 | 908 |
| Mixed cover C and physical retiming | 929 | 10,345 | 5,329 | 845 | 1,660 | 1,087 | 52,977 | 889 |
| Rank-carry E and physical retiming | 932 | 10,432 | 5,349 | 814 | 1,658 | 1,087 | 53,224 | 892 |
| Typed-plan comparison | 886 | 10,531 | 5,291 | 844 | 1,671 | 1,279 | 52,859 | 882 |

The fixed binding floor is the maximum issue count divided upward by its
engine capacity for the given physical tape. The sum of arithmetic lanes
gives a separate 883-cycle throughput floor for the mixed program under
ALU/VALU rebinding that preserves those lane operations. These statements
apply to the shown program and accounting assumptions. The retiming driver
tests a finite calendar family. The table gives executable schedules.

The full address inputs and all resulting bundles were validated on the
frozen seven-word and local eight-word ABIs with seeds 123 and 9241. The
mixed retimed program has an additional symbolic replay with the same
ordered native SSA values for arbitrary input words. Every reached load and
store value matches the corresponding mathematical read and write in the
original physical calendar. The touched memory locations and all 504 final
written words match for each header. The retiming checker separately checks
148,174 scratch-word readers and 8,241 chronological memory edges.

The trade of one FLOW for one VALU per site uses much less FLOW
than form B, which exchanges two VALU for three FLOW. The net whole-tape
mixed result retires 248 arithmetic lanes and pays 31 FLOW and one LOAD.
The stage-2 typed layout still differs in readout choices and admits 12 R6
groups with additional child-bank storage. Its peak and cycles cannot be
inferred from the small arithmetic difference. The rank-carry control loses
even after the same retiming stage, so this comparison retains the ordinary
arm and ranks the executable outcomes.

The automatic portfolio screens the mixed cover after selecting the packet
layout. It compares two executable schedules for the same layout and
keeps the original on a tie or a failed scratch allocation. The native
rule authenticates the stored memory contract and checks for a live bias.
It discovers sites by expression and producer relationships before
computing dependencies, after checking existing memory bounds and
constant materializations. A ten-round independent control has no qualifying
live bias, so the rule retains the exact 673-cycle tape.

## Reproduction

Run the ordinary layout command from the parent study with
`--auto-packet-band`. The native cover trials and selected option appear
under `run_options.auto_packet_address_cover` in the emitted SSA JSON.
With the physical scratch retiming change at
`1743e7ad613b3f9c11c642a6ccdc772d1eb4a91a`, add
`--physical-scratch-retime`. The public entry selects the 936-cycle packet
layout, selects the mixed witness at 932 over the original cover, then
emits the 929-cycle instruction tape reported here.
[Physical scratch retiming #912](https://github.com/jmalicki/anthropic-perf-eval/pull/912)

For a direct original-versus-mixed comparison, the build driver fixes the layout selected by the original automatic band
portfolio, so the alternatives compare the same storage. The discovery
step reads the freshly compiled SSA and uses its producer graph. It needs
no schedule coordinates or manually specified address sites.

```sh
export PYTHONPATH=".:${PYTHONPATH:-}"
test -n "$OUT"
study=docs/research/ordinary-mixed-packet-address
sh "$study/build.sh" "$OUT/original"
python "$study/discover.py" "$OUT/original/ssa.json" \
  --forms "$OUT/mixed.json" --sites "$OUT/sites.json"
sh "$study/build.sh" "$OUT/mixed" --address-forms "$OUT/mixed.json"
sh "$study/build.sh" "$OUT/native-mixed" --transform packet-address-mixed
```

Use the pinned physical retiming implementation at commit
`04870b46c4076713f0af763228df6fd7df4d0207`. Its replay result hashes are
recorded in the receipt. Execute the retimer in its own checkout, then
replay the result here against this newly built SSA.

```sh
python "$study/replay.py" "$OUT/mixed/ssa.json" "$OUT/mixed/kernel.json" \
  "$OUT/mixed-retimed.json"
```

The discovered SSA destination keys reproduced the exact form-C tape that
was first measured through the existing explicit native form interface.

The independent refusal is reproducible with the same build driver and a
shorter canonical traversal.

```sh
set -- --rounds 10 --shallow-packet-groups 32 \
  --packet-address-reuse-prefix 0 0 0 0 0 32 0 0 32 0
sh "$study/build.sh" "$OUT/short-original" "$@"
sh "$study/build.sh" "$OUT/short-mixed" "$@" --transform packet-address-mixed
cmp "$OUT/short-original/kernel.json" "$OUT/short-mixed/kernel.json"
```
