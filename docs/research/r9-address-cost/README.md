# The cost of retiring the native R9 correction

The existing native four-way bias option eliminates one R9 arithmetic
instruction per group. Applied to all 32 groups in the pinned ordinary 883
plan, it removes 244 pooled lanes after shared setup and adds 64 FLOW
issues. With forced LOAD constants, five groups fit the 860 FLOW limit.
They save 20 pooled lanes and still leave 1,035 lanes above the pooled limit.
The full option leaves 811 lanes above the limit even if its FLOW deficit
is paid elsewhere.

## Actual producers and consumers

For every eight-item group the ordinary compiler carries a D7 packet
address `P` into R9. Its stride three requires the word-arithmetic
multiplier `4/3` modulo 2³². A VSELECT controlled by the mirrored bit
`b7` supplies the runtime bias `B-2*b7`. The first FMA forms
`(4/3)*P+B-2*b7` and the second subtracts the normalized `b8`.
The two operations and their private select were matched in all 32 native
SSA groups. Each final address supplies eight R9 VLOADs and the base
operand of a later FMA supplying eight R10 VLOADs. The compared 512
loads all consume their last lane. The `b8` parity producer has only the
old R9 correction as its original reader. The minus-one broadcast has
exactly the 32 tail FMAs as readers.

The public 861 tape supplies its D7 coordinate through an earlier D5
packet field and a transpose through scratch and memory. R9 subtracts
that coordinate from the two-bit carry. Its 256 subtraction lanes use
23 VALU and 72 ALU issues on all three checked traces. The complete
carry reaches 96 VSELECT issues, including 32 outer selections, and
1,024 leaf occurrences split equally between reloads and earlier
VSELECTs. This is a different producer graph. The dynamic counts do not
grant 256 native lanes without charging how the carry reaches R9.

## Exact native paid option

The existing `packet_address_full_bias_sites` option precomputes four
palette values and selects the complete `B-2*b7-b8`, replacing the
tail FMA. Every variant below was emitted by the native compiler and
replayed on frozen7 and local8 with seeds 123 and 9241. The replays
compare final Values and the full original header and Tree.

| Literal policy | R9 groups | Cycles | ALU | VALU | LOAD | STORE | FLOW | Pooled lanes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Default | 0 | 883 | 10,471 | 5,273 | 1,655 | 95 | 861 | 52,655 |
| Default | 1 | 885 | 10,435 | 5,279 | 1,656 | 95 | 864 | 52,667 |
| Default | 8 | 893 | 10,019 | 5,324 | 1,657 | 95 | 877 | 52,611 |
| Default | 16 | 911 | 10,019 | 5,316 | 1,657 | 95 | 893 | 52,547 |
| Default | 32 | 937 | 9,019 | 5,424 | 1,656 | 95 | 925 | 52,411 |
| Forced LOAD | 0 | 885 | 10,463 | 5,274 | 1,667 | 95 | 849 | 52,655 |
| Forced LOAD | 5 | 886 | 10,395 | 5,280 | 1,669 | 95 | 859 | 52,635 |
| Forced LOAD | 6 | 887 | 10,331 | 5,287 | 1,669 | 95 | 861 | 52,627 |
| Forced LOAD | 32 | 935 | 8,931 | 5,435 | 1,668 | 95 | 913 | 52,411 |

The two extra bias values cost four scalar arithmetic operations and
two broadcasts, or 20 pooled lanes, shared by all chosen groups. With
all 32 groups selected the private minus-one broadcast retires for an
additional eight-lane credit. The arithmetic delta for any nonempty
tested prefix is `20 - 8*k`, with a further reduction of eight when
`k = 32`. The large ALU/VALU changes in the table reflect existing
scheduler shifts. Their combined arithmetic count prices the actual
elimination. The forced LOAD control separately prices the 12 literal
ports transferred out of FLOW and grants room for at most five groups
with the other FLOW work held.

## Deferring the bit to the raw windows

Use `j` for the D7 ordinal and `F` for the Tree base. The current
R9 and R10 starts are

```text
P9  = F + 507 + 4*j - 2*b7 - b8
P10 = F + 1023 + 8*j - 4*b7 - 2*b8 - b9
```

Dropping the R9 correction shifts the R9 VLOAD forward by `b8` and
the R10 VLOAD forward by `2*b8`. Reading lane `7-b8` and
`7-2*b8` supplies the same two nodes. All 2,048 ABI, row, and path-bit
combinations keep the full windows inside Tree. Four whole native
replays checked all 2,048 original window addresses against these
equations. The need to handle both rounds follows from the actual R10
use of the original R9 carry.

None of the 64 original raw LOAD groups has a contiguous lane-7 row at
its current placement. More generally, if both demanded columns of
eight raw windows were directly available in item order to one
full-width VSELECT, their bases would differ by one in R9 or two in
R10. Their length-eight source ranges would overlap, giving different
logical words the same scratch address. An ordinary full-width VSELECT
therefore needs transfers even after scratch allocation, unless a
separate equality proof supplies the overlapping words.

A reduced native-group fixture instead issues the eight packet loads
in descending destination order. It leaves lane 7 contiguous and
saves the endangered alternate lane to a bank with a scalar STORE in
the same bundle as the following VLOAD. Bundle reads happen before
writes. One packed bank VLOAD and one VSELECT expose the correct row
to each round. The fragment passes 128 group replays across both
ABIs and both seeds, with exact memory restoration. Its additional
per-group cost is two LOAD, sixteen STORE, and two FLOW issues.
The shared setup is seven ALU and eight LOAD issues, with one final
STORE. This includes a snapshot and restore of the bank and constructs
seven lane addresses from an available bank base. These counts grant
the original upper address terms at the fragment ingress.

The borrowed Values block is Input `[504,512)`. In every sampled
original replay its input VLOAD is at clock 103 and its final output
VSTORE is at clock 882. It also has five physical D7 overhang reads
between those effects. All 256 D7 source VLOADs have live columns
0, 1 and 2. Column 2 feeds the scalar node mix and columns 0 and 1
feed the head demanded-packet select. The 128 stride-three rows start
at Input 120 through 501. Their last live word is 503, while a full
VLOAD can read through 508. The five sampled overlaps therefore read
only undemanded columns. The normal scheduler still uses full
physical memory footprints. A full-tape candidate must prove a separate
observed footprint for this lease or schedule after all possibly
aliasing D7 reads, retain the input and final output ordering, and
find the new scratch layout and store calendar.

## Compare against the 860 cut

On the ordinary input, the paid full-bias result stays 811 pooled lanes
above capacity. The separate optimistic screen granting all 64 R3/R14
lookups and their root mixes leaves 51,887 lanes. Its hypothetical
805-lane R9 credit includes the whole 32-group address/next-pointer
cohort and 37 shared lanes. Neither paid route removes that cohort.
Both retain the upper R9 combine, R10 pointer FMA, raw loads, and node
mixes. The measured full-bias credit leaves 51,643 lanes in that
optimistic slice, still 43 over. Even granting the bank route all 256
tail lanes and eight lanes for the now-unused broadcast, with free
bank setup and perfect placement, leaves 51,623 lanes, or 23 over.
Paying the seven ALU setup raises the gap to 30. Both scenarios grant
unpriced extra FLOW and memory capacity for this pooled comparison.

The optimistic 12-group credit of 288 lanes also includes whole
address cohorts. Twelve full-bias groups remove 76 net lanes after
setup. The deferred fragment removes at most 89 after its charged
shared scalar arithmetic. These counts scope the benefit of
decomposing the low-bit correction. The full-tape bank lease,
allocation and calendar remain outstanding.

## Reproduce

Use the [ordinary 883 plan](../../studies/stage1-graded-883-plan.json)
and the matched native extension. The source tape digest was
`4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`.
The [paid cost receipt](native-costs.json) records the extension
digest and replays. The [native port receipt](native-ports.json)
records the physical slot joins and bank touches. The public port
driver checks the pinned public 861 tape.

```sh
d=docs/research/r9-address-cost
PYTHONPATH=. python "$d/build_controls.py" /tmp/r9-paid-controls
PYTHONPATH=. python "$d/native_ports.py" "$NATIVE_SSA" "$NATIVE_KERNEL"
PYTHONPATH=. python docs/research/ordinary-packet-coordinates/public_ports.py \
  artifacts/public-kernels/861.kernel.json
```
