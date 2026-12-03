# Protected backing for a D5 half-anchor route

A borrowed tree bank can be restored on the pinned 881 tape. The screened two-anchor route needs changes to both startup and warm issue calendars to retire arithmetic. At most nine anchor-bank reloads fit their native consumer deadlines. Those sites retire at most 72 arithmetic lanes against 64 distinct anchor values and 17 setup additions for one bank.

## Fixed-port layout bound

Consider one affine R9 carry, three fixed D7 payload ports, and an R7 address using the old D5 address as its additive base with row-independent displacements. The R9 multiplier `m` must satisfy `m·Δ = 4` modulo 2³² for each adjacent D7 start difference. Its power-of-two divisor is at most four, so the small address differences are all equal. If their magnitude is `s`, D5 starts advance by `4s`.

The three D7 ports need distinct residues modulo `s`, so `s ≥ 3`. At stride three the common interior of the port sequences has no holes. At stride four a full eight-word window in the interior has at most two holes. At least one D5 window falls wholly in this interior for a backing span of at most 637 words. The D5 start interval at stride three spans 373 positions, and the fully internal starts span 368. Even allowing the five possible load starts just before the backing, their intersection is wider than the D5 spacing of 12. At stride four the intervals span 497 and 495 positions, with spacing 16. Each D5 window needs three free words.

Stride five needs at least `127·5 + 3 = 638` live positions. A witness uses D7 start `5r` with ports 0, 1 and 2, and D5 start `1 + 20q` with ports 2, 3 and 7. Full reads need 643 backing words. Any eight-word D5 window has at most four holes in this D7 table and so can hold only one half-anchor in addition to its three data words. The bound assumes fixed D7 ports and simultaneous static backing.

## Frame and ownership

The default frame permits exact restored tree borrows. The frozen layout ends after Values. Native `TreePacketLease` writes and restores a split table with a matching original VLOAD and checks every overlapping original observer. Its current configuration requires an incoming anchor for the split table.

The static address analysis includes all 32 rows for each native D5 VLOAD between ticks 71 and 736. It also reports possible original observers of every aligned block in the tree tail `[1967, 2047)` from tick 159 under both headers. Under these conservative alias sets and fixed clocks, the tail has no restore window. The shallow range `[7, 167)` instead has all 20 aligned saves already present at ticks 16–37 and no later original observer after tick 37. It can hold the entire 160-word D5 table. Keeping 160 saved words and 20 addresses increases the pinned live-word peak from 971 to at most 1,151 before transfer working state. There are 256 free STORE slots strictly after the last D5 use for 20 restores. A whole restored tree table would need a new native representation.

A stride-three D7 table at Input `[24, 408)` has full reads through Input 412, leaving four separate 24-word banks in Input `[416, 512)`. The timing bound below grants immediate reuse of that backing and ignores conflicts with final output stores.

## Issue and port bounds

The screened constructor initializes all 64 ABI-dependent half-anchors before the first D5 read at tick 71. With the other native issues fixed, after the header is available the prologue has 52 spare arithmetic lanes, three FLOW slots and one LOAD slot. Even crediting both candidate address matches identified in the dual-header sample, this gives at most 58 of the 64 required words. All twelve original D5 store-address definitions have other native users.

All 32 native D7 groups have two address FMAs and three VSELECTs on the R5 predicate. The direct stock emitter adds 512 scalar copies for the two anchor ports. Filling spare D6 select lanes cannot avoid all the transfer work. To retain both child and both anchor fields of two items after both VLOADs, their scratch starts must be at least four words apart. Whichever load writes last must avoid all four live words of the other. A width-eight VSELECT operand therefore sees at most two items per fixed role. At least four selects are necessary for 16 child and anchor results. Even granting the remainder of the lowering, the five spare FLOW issues at 861 buy at most 40 arithmetic lanes, below the 64 fixed anchors.

The existing half-anchor bank uses one select, twelve STOREs and a LOAD per group. The four default odd stores follow the first even wide store, which may overwrite their destinations. Thus all twelve follow the predicate through the select. With two STORE ports the reload can issue no earlier than `p + 8` for predicate issue tick `p`. Its deadline is two ticks before the earliest native user of the new R7 FMA. Maximum matching onto the available LOAD clocks admits nine reloads, even allowing the FMA to move later and ignoring STORE contention between banks. The first two windows `[94, 100]` and `[99, 105]` have only tick 98 and no free LOAD issue respectively.

```sh
study=docs/research/881-constant-issue
uv run python scripts/build_slot.py run --slot any-build --who d7-backing \
  --purpose 'Protected D5 half-anchor backing' --minutes 3 -- \
  uv run python -m scripts.research.packet_backing_screen "$study/kernel.json.gz"
```
