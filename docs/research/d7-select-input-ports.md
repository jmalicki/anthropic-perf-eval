# Physical input ports of the R8 child selects

The native source lowers each R8 group's children through two VSELECTs.
One has observed output lanes 0, 2, 4, and 6, and the other lanes 1, 3,
5, and 7. Each pattern occurs 32 times on the original 883-bundle tape,
the 1222-bundle slim tape, and the 1288-bundle R9-palette tape. The lane
trace roots all memory addresses and store operands and propagates select
demand to both arms. It follows reaching versions through overlapping
scratch windows and bundle reads before writes.

| Tape | Verified read lanes | Peak distinct scratch versions | Physical scratch span |
| --- | ---: | ---: | ---: |
| Native 883 | 146,316 | 1,021 | 1,302 |
| Slim 1222 | 145,994 | 1,217 | 1,536 |
| R9 palette 1288 | 147,020 | 1,236 | 1,536 |

The peaks count separately retained versions at read/write half ticks,
including initial zero words at addresses where they are read. At R8 issue
reads, the corresponding live-version ranges are 721–989, 750–1187, and
774–1203. These counts describe the fixed tape and its existing versions.

The two R8 halves and both R9 high selects share the exact eight h7
reaching versions within each group. The 32 groups have distinct predicate
tuples. All eight lanes of every R9 high rail, R9 joint low, and R9 branch
VSELECT reach an observation. The original R7 address VSELECTs also use
all eight lanes. The two newer tapes replace R7's selectors with affine
corrections.

## Why the output holes cannot hold a second selection

Both R8 arms have adjacent physical bases on all 64 child VSELECTs. On
the slim tape, the first group uses true/false bases 926 and 927 for the
even half. Its demanded lanes occupy the full run 926–933: left inputs
at 926, 928, 930, and 932 and right inputs at 927, 929, 931, and 933.
An unused odd output reads one or two of those live child words. Every
half has four blocked output holes and seven occupied arm words among
the eight arm words that a second selection would need. Mixing in a
palette constant directly would overwrite a demanded child input.

For a pair of child fields separated by 2, 4, or 6 words, their active
alternating input positions overlap. Separations 1 and 3 have zero
unused output lanes with both inputs free. These cover every nonzero
separation available inside one four-word row. Separations 5 and 7 in
a wider row would expose one and three fully free lanes per half. More
output holes require a change to the machine input views.

A complete child merge would need two disjoint eight-word child arrays.
An existing width-eight gather cannot directly supply each item's two
independent words at scratch distance eight or greater. Keeping the
same gathers therefore requires forwarding at least one child word per
item to a separate home, or 256 additional word transfers across the
32 groups. A gather from each of two memory planes instead would cost
256 additional load issues if each item's two planes are fetched
separately. Packing a palette rail into the child halves would also
need to preserve the alternating palette outputs until the joint low
selection. At the current issue times, 8 of 32 groups still read a
useful lane of the earlier half after the later half writes its result.

Even if a new representation made all eight child output holes per
group usable, they could cover one eight-lane high rail per group.
Merging the two R8 children spends those same holes. The current
909-FLOW R9 palette tape would still need at least 877 FLOW issues
from this single improvement, before paying input preparation.

## Reproduction

Run `scripts/research/select_port_audit.py` with the native archive
directory and the slim and palette gzip tapes. Place the scatter-bank
builder directory (including `joint_d9.py`), the gather-field, native
lease, and edge-readout study directories, and `scripts/research` on
`PYTHONPATH` along with the repository root. The audit transports
original SSA roles through the actual builders and independently
checks reaching versions against the supplied physical archives.

The exact canonical output digests are
`cfb6c2e08b918c64122935d0be3497cf0120ec9c7c4595d99d5c83ffa3a8dac5`,
`11449722b95a3adafcc4859745df6101d564436f675fa3b15c870a3240cb64e4`,
and `6a00c180ff0753a749225c6f51809e5aa917d8c0354d49f8712478709e6c44d1`.
