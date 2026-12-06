# Scratch alignment at a pinned provider boundary

A direct packed VSTORE and an immutable native scratch live-out can
give incompatible contents to the same physical word. On the 75-cycle
five-field D5 provider from commit `957bd439`, all 16 anchored blocks have such a conflict on the measured
calendar. Even with every issue date free inside the 75-cycle cut,
**at least eight blocks must detach** under the same packed operand
and immutable live-out contract. This is a lower bound for the scoped
provider, with resource and address interactions relaxed.

The complete paid prefix also has a second physical implementation.
It keeps the 16 original anchors as direct STORE inputs and copies
each original anchor value into its native boundary location through a
separate SSA definition. This handoff uses the same **75 cycles and
16 paid ALU issues** as the independent early anchor rematerializations.
It preserves all **1,136 original native scratch live-outs**.

## Extracting the obstruction

The input is the 888-cycle straight-line reversible D7 tape with
normalized SHA-256
`9e9a9cf624a2b853faaef3a02c798a3e96b5a91aa52d8514600cb9859a4aaa55`.
The extractor reconstructs the actual five-field STORE operands
using the pinned provider recipe. Each VSTORE consumes eight reaching
scratch versions, including blocks extending across record boundaries.
Every selected pinned anchor forces its eight-wide operand's base.
For each neighboring lane, the checker identifies a separately pinned
native value at that forced address. It retains blockers only where
the symbolic source evaluation shows a distinct address value or an
independent Tree input on **both** headers.

Native reads precede writes within a bundle. If an incompatible
live-out is born at tick `B` and stays live through the cut, the
anchored VSTORE can read its lane at tick `T` only when `B >= T`.
Allowing equality grants same-bundle reuse before the blocker is written.
The fixture projects every strict RAW lag between 62 relevant clocks and
retains all 238 projected lags. A handoff is priced as one scalar
repair per live-out in the alternative placement relaxation.

Two examples identify hard timing conflicts independently of issue
dates.

- Block 2 forces its base to scratch 864. The different native live-out
  at word 865 precedes that block by at least six strict RAW steps. A
  direct STORE requires the reversed order.
- Blocks 0 and 7 have anchors at words 931 and 932. Each would need the
  other anchor's native word for a different payload while reading its
  own block. The two forced anti-lags plus their source RAW paths imply
  both `T0 < T7` and `T7 < T0`.

The independent graph certificate puts an edge from block X to block Y
whenever a conflicting live-out from X precedes Y through a strict RAW
path. Keeping both X and Y direct activates the edge, so a positive
cycle requires a detach. The checker enumerates all 65,536 block
subsets and finds a largest acyclic subset of eight. Separately, it
finds 16 disjoint fixed-date blocker/anchor pairs. Each pair needs its
own edit even if one edit can relocate a chosen live-out at the cut.
[Source geometry and results](provider-fixture.json.gz) ·
[Matched CP-SAT receipts](matched-receipt.jsonl)

## Matched scheduling and placement controls

| Clocks and admissible edits | Exact optimum in the reduced model | Deterministic units |
| --- | ---: | ---: |
| Measured dates, detach only | 16 | 0.000000010 |
| Measured dates, detach or boundary handoff | 16 | 0.000032144 |
| Free RAW clocks, detach only | 8 | 0.000344096 |
| Free RAW clocks, detach or boundary handoff | 8 | 0.001023166 |

Each comparison uses one worker, seed zero and a two-unit allotment.
The attaining relaxed assignments extend to every source RAW operation.
The reduced model leaves memory order, the rest of scratch placement and
issue capacities free. Its detaches grant free delivery of the copied
value in the original RAW graph. The full-port control adds all five
source engine capacities and all 1,455 original RAW operations. It
reports a 16-detach feasible assignment with bound eight after
4.023104 deterministic units on a four-unit allotment. A physical
eight-detach provider remains open. [Full-port receipt](ports-receipt.jsonl)

The toy machine control has two overlapping eight-word STORE operands,
two distinct anchors and one shared live-out in the overlap. Detaching
both operands costs two ALU copies. Parking the shared live-out and
copying it to its original address costs one. The latter copy can share
the second STORE's bundle because the read happens first. Both paid
cases pass both header layouts and two input seeds. The unpaid tape
writes both intended memory records but changes the live-out. This
isolates the boundary guarantee from the STORE's memory result.
[Toy receipt](toy-receipt.jsonl)

## Real boundary handoff

The alternative pins only the copies' final versions and lets the source
versions keep their weighted STORE affinities. The placer verifies every
reaching operand, then the boundary verifier checks the exact versions
left at all 1,136 native pins. The two-header symbolic check covers the
five-field memory output and the surrounding frame. Four physical runs
also compare all original native scratch live-out values.

| Complete measured 75-cycle provider | ALU | VALU | LOAD | FLOW | STORE | Peak live words |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Independent early anchor rematerializations | 799 | 413 | 142 | 75 | 42 | 1,150 |
| Separate copies pinned at the native boundary | 799 | 413 | 142 | 75 | 42 | 1,151 |

The handoff uses the same early setup formulas as the measured paid
producer. In the original formula calendar, ten literal anchor copies
become ready at tick 23 or later, and only five ALU slots remain
through tick 74. The early substitution exposes enough slots to emit all
16 copies. These controls verify only the producer and egress interface.
The new packed table still needs a compatible consumer.
[Physical handoff receipt](handoff-receipt.jsonl)

## Reproduction

The archived fixture can be used without executing producer code.
For extraction or full physical replay, use the pinned source files
from commit `957bd439` and the exact 888-cycle input from the referenced
provider setup.

```sh
study=docs/research/joint-scratch-liveout
PYTHONPATH=. python -m scripts.build_slot run --slot S --who liveout-bounds --minutes 5 \
  --purpose 'Match scratch live-out repair controls' -- \
  python "$study/bound.py" "$study/provider-fixture.json.gz" --budget 2

snapshot=$(mktemp -d)
for file in overlay retain study; do
  git show "957bd439:docs/research/in-place-d7-permutation/$file.py" > "$snapshot/$file.py"
done
git show 957bd439:docs/research/reference-stage-gap/compare.py > "$snapshot/compare.py"
git show 957bd439:docs/research/five-field-d5-staging/pack.py > "$snapshot/pack.py"
PYTHONPATH="$snapshot":. python "$study/extract.py" "$AFFINE_888"
PYTHONPATH="$snapshot":. python "$study/handoff.py" "$AFFINE_888"
```

Run `physical_control.py` under slot S for the isolated machine control.
Use `bound.py --ports --budget 4` for the full issue-port relaxation.
