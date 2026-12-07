# Child and continuation routing on the fast banked sources

The 887-cycle banked compiler source and its fixed 886-cycle descendant have the
same obstacle to offering a shared R6 child and R7 continuation route. Their
seven-word D5 packets hold four encoded **R7 node values**. The existing paired
route reads four **addresses** there. Its source-view lowering can avoid
reloading shifted operands for wide stores, but the fed values must already be
addresses. The fast R7 banks cannot forward an address by reinterpreting their
full-width node payloads.

The audit checks the scheduled SSA against the corresponding physical kernel.
On both header layouts it resolves all 224 staged D5 words and checks the 128
R7 providers. The fast controls use 128 scalar encodes of raw Tree values
supplied by 16 static VLOADs, and 28 VSTOREs for the seven-word records. The
32-group paired-view control instead stages 128 raw addresses formed by scalar
adds. Its 83 displacement literal LOADs are a cost of that particular control.
A new layout can share or replace those producers. The paired-view control was
compiled on a different input plan. These artifacts do not constitute a
matched 886/887 compiler comparison.

See [#875](https://github.com/jmalicki/anthropic-perf-eval/pull/875) for the 887
source, [#890](https://github.com/jmalicki/anthropic-perf-eval/pull/890) for the
physically replayed 886 assignment, and
[#889](https://github.com/jmalicki/anthropic-perf-eval/pull/889) for the
source-view control. The fast source digests are in [receipt.json](receipt.json).

## Retaining raw D8 fails the LOAD budget

The fast tapes each contain six distinct streams of 256 directed VLOADs
(R3, R5, R8, R9, R10 and R14), 12 R6 bank reloads and 32 R7 bank reloads.
The paired route adds eight scalar R7 reads in each converted group and keeps
one reload at each of R6 and R7. It saves 64 R6/R7 STORE issues across 32 groups
(1,216 → 1,152), including vector writes and scalar repairs. From the R6 path
bit, the audited fast bank needs at least four ticks to the R7 node reload
on its current dependency graph. The view control needs 24 ticks to the
pointer reload and 25 to its earliest raw R7 read on its graph. These are
longest dependency paths, independent of the placed clocks. They apply to
the audited graphs' strict memory and scratch order.

| Raw D8 retained, setup and other LOADs free | LOAD issues | Capacity floor |
| --- | ---: | ---: |
| 32 converted groups | 1,856 | 928 |
| Same, with the retained terminal value chain | 1,856 | 947 |
| Same, with the retained terminal selector chain | 1,856 | 949 |

The script traces all 256 dependency paths on each source for two seeds on each
header. It checks 19 ticks from the R14 supplying LOAD to the output STORE
through the retained value path, and 21 through the retained selector path.
These floors preserve those suffix paths and the listed LOAD streams. They
allow all other engines, allocation, literals, setup and issue release dates for
free. They make no claim about changing the hash, terminal selector or gather
representation.

At 860 with the 21-tick selector path, there are 1,678 LOAD slots before the
tail. For `g` converted groups, the same fallback banks consume at least
`1580 + 9g − min(g, 12)` LOAD issues, so at most 12 groups fit even without
setup. Giving the other groups free register fallbacks removes `32 − g`
reloads and raises the limit to 14. The full 32-group raw transfer exceeds the
window by 178 LOAD issues even without charging setup.

## D7 records that replace the raw D8 fetch

A D7 record can supply its encoded root and both encoded D8 children in one
VLOAD. The eight record reads per group replace the eight earlier-accounted
raw R8 reads. This keeps the six-stream total at 1,536 instead of adding the
256 new raw R7 reads. Keeping one bank reload at both R6 and R7 leaves 1,600
runtime LOADs. The exact issue delta is zero for each of the 12 previously
R6-banked groups and one for each of the 20 register R6 groups. At the retained
21-tick tail this gives 821 cycles with setup granted free.

Complete setup of the 128 D7 records requires 384 distinct original source
words at Tree offsets 127 through 510, hence at least 48 width-eight LOAD
issues. This **includes** the sixteen existing R7 input VLOADs whose payloads
move out of the D5 records. The setup delta is 32 issues, or 52 including the
runtime bank delta. The 32 initial Values VLOADs are distinct. R14 packet
reads are in Indices, and the retained R9 VLOADs can overlap at most the
seven raw Tree words at offsets 504 through 510 in unused lookbehind lanes.
The latter loads depend on the D8 selection. Even granting those seven words
at setup for free would leave 377 words and still require 48 issues.

Under **complete setup before any D7 record use**, 1,600 runtime issues,
48 setup issues and 32 Values issues require 1,680 early LOAD slots. That is
two beyond the 1,678 available at 860 with the original 21-tick suffix.
The scoped floor is 861. With only the 19-tick value suffix the 1,680 issues
fit at 860. With lazy or demand-selective staging, this full setup bound
does not apply. The audit gives no new bound on such staging. It charges no
other Tree setup, address literals or restores in either case.

### Layout and arithmetic to keep R9 raw

The retained fast SSA supplies raw R8 from
`P8 = T + 503 − 8*q5 − 4*b5 − 2*b6 − b7`, where
`P5 = I + 217 − 7*q5` and the original branch bits are one for left.
The original raw R9 VLOAD starts at `P9 = 2*P8 − T + 9 − b8`.
Only its final lane is used. Both sources have three VALU and one FLOW
issue per group to form P8, followed by one VALU and one FLOW to form P9.
Removing the raw R8 read leaves this address work live if R9 still uses P8.

For a stride-four D7 layout choose `A7 = T + 4*r7` with
`r7 = 127 − (4*q5 + 2*b5 + b6)`. The same raw R9 start then equals
`A7 + select(b8, 506, 507) − 2*b7`, checked over all 512 combinations.
One select, one FMA and one add can preserve the R9 address while retiring
the original two address slices. This saves two VALU and one FLOW per group
before shared constant setup and extending the lifetime of A7. The D8
selection itself remains: two parity selects if those fields can be made
available on the correct scratch lanes, or eight scalar selects with a
different FLOW cost. The existing R8 normalization of the lazy mixed values
is used only by the raw R8 node mixers and can be retired if the staged D8 values
are pre-encoded. The existing 128 R7 encodes move to the new stage, and
encoding both D8 children adds 256 scalar XORs with that setup recipe.
Storing 128 actual pointers costs another 128 scalar adds if built in
the audited paired-view style.

With two parity selects and a paid one-VALU translation for separated bank
backing, the per-group warm ledger is the following. Negative counts denote
removed issues. This ledger gives parity field assembly, added pointer
liveness, and shared constants for free. It does not assert that the
existing scratch allocation fits the layout.

| Warm change | VALU-equivalent arithmetic | FLOW |
| --- | ---: | ---: |
| R9 rebase | −2 | −1 |
| Retire raw R8 normalization and add D8 selection | −1 | +2 |
| Align the bank backing | +1 | 0 |
| Paired R6/R7 route, typical old group | 0 | −1 |
| Retire duplicate R6 XOR in packed groups only | −1 | 0 |

This is a conditional saving of 672 arithmetic lanes on 887 (20 packed
groups) or 664 on 886 (19 packed groups). The 886 group's scalar fallback
has seven extra old FLOW issues, so the FLOW delta is zero on 887 and −7
on 886. Add the recipe's 384 scalar setup issues and at least 48 new
VSTORE-equivalent stage writes for the 384 useful D7 fields, before
padding, restore and address setup. None of the warm savings are new
measured kernel counts.

The 384 useful fields occupy offsets 0–510 using fields 0–2 of each
stride-four row. P9 ranges from 504 to 1015 before its seven-word
lookbehind, and its demanded word begins at offset 511. Wide stage writes
must protect offset 511 and later raw data. The D7 VLOAD for the final row
begins at 508 and may read beyond row 127 only into undemanded lanes.
The layout leaves an unresolved storage lease. Writes must preserve any
still-live original Tree reads and satisfy the kernel's declared frame
contract. A zero-padded wide write extending past offset 510 is invalid if
it overwrites a demanded raw node. No new physical tape was emitted here.

Earlier compiler experiments cover the adjacent design space.
[#493](https://github.com/jmalicki/anthropic-perf-eval/pull/493) prices
expanding the D5 layout and borrowing tail space when all packet families
remain live. [#500](https://github.com/jmalicki/anthropic-perf-eval/pull/500)
has a raw-address alternative that gives up the D8 record exit and reaches
1,860 LOAD issues. The [native two-hop study](../full-two-hop-native.md)
retains D7/D8 in a 504-word product-pitch layout. Its reported address
reconstruction still pays 160 rank FMAs. The
[public D7 record description](../deep-record-spec.md) explains the
prefix layout and its restoration requirements. The proposed stride-four
rebasing above establishes an address equality and issue accounting,
leaving actual staging, scratch allocation and matching to the compiler.

## Reproduction

Use the `kernel.json` and `ssa.json` exports of the corresponding fixed
controls. Export the 32-group source-view configuration of #889 using
its study recipe. The audit accepts the compressed source-view SSA as well
as plain JSON and checks every input digest before using it.

```sh
PYTHONPATH=. python docs/research/fast-bank-route/audit.py \
  --banked-887 /path/to/887-export \
  --banked-886 /path/to/886-export \
  --paired-view-ssa /path/to/32-group-source-view/ssa.json.gz
```
