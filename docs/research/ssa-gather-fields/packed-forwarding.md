# Forwarding a packed table across stages of the ordinary program

The ordinary compiler already computes every word of the lookup table in
scratch, then stores it in memory. The four dispatch sites placed in this
study can share those exact producer values. Three eight-word scratch
leases eliminate 16 counted setup cycles on the full tape. The remaining
dispatch work still exceeds the cost of the ordinary program.

| Full native tape | Cycles | ALU | VALU | LOAD | FLOW | STORE |
|---|---:|---:|---:|---:|---:|---:|
| Ordinary compiler output | 883 | 10,471 | 5,273 | 1,655 | 861 | 95 |
| Four dispatch sites with reloads | 963 | 10,679 | 5,284 | 1,671 | 882 | 95 |
| Four sites with stored payloads retained | 947 | 10,679 | 5,284 | 1,651 | 874 | 95 |
| Open storage choice | 947 | 10,679 | 5,284 | 1,651 | 874 | 95 |

Each arm uses the same four consumers and ordering of the surrounding
instructions. The CP-SAT storage stage minimizes additional serialized
setup bundles relative to retention. It solved the reload-only, retained-only,
and open problems at 16, 0 and 0, with a two-unit deterministic budget in
each arm. The 883-cycle ordinary program is a separate semantic baseline.
The cycle counts above measure the physical calendars. The storage objective
does not optimize global instruction timing.
[Preceding placement](packed-placement.md) · [Receipts](packed-forwarding.json)

## How the transformation recovers the producer

The discovery pass follows memory versions on each supported ABI. Each of
the 24 observed words has one dominating source VSTORE. Its eight payload
lanes are defined by scalar arithmetic instructions whose only physical
reader is that VSTORE. The transformation moves these destination words and
the original store's payload operand together. It keeps all three stores and
preserves the original final memory, including the Indices region.

The allocator packs the three payloads at scratch bases 1318, 1310 and
1302. It checks the full interval from the first definition of each bank
through its last retained read, including simultaneous writes and other
newly placed lookup regions. Issue times and scratch addresses come from
the source and the allocation model. The successful register assignment is
a witness for this source. The four cuts belong to the first-fit placement
that precedes the storage decision.

An independent version replay checks 146,316 source operand reads after
renaming, plus the 96 retained table-word reads at the four dispatch sites.
Each returned full tape passes both physical ABIs on five seeds with complete
memory equality, reference Values and protected frame checks. An additional
one-site control makes the same producer renaming in the ordinary 883 tape
and replays the retained dispatch at 899, using the original group's local
scratch placement. Both tapes can be exported for matched regional scheduling.

## The arithmetic budget requires a change outside these lookups

The 883 tape executes 52,655 scalar-equivalent arithmetic lanes. At 860
cycles the machine can supply 51,600. The following relaxation applies to
all 64 eligible eight-lane groups in rounds three and fourteen. It grants
their demanded lookup and selected-child outputs for free, retains the real
input key bits, hash state and child predicate, and follows every remaining
scratch operand backwards from all 95 original stores. Surviving issues keep
their source instruction and full-width operands. Shared computations are
charged only once; unused original instructions can disappear.

| Source work that remains | Lanes | Pooled cycle floor |
|---|---:|---:|
| Ordinary program | 52,655 | 878 |
| All 64 lookups and selected children free | 52,399 | 874 |
| Also grant all 512 root XOR outputs for free | 51,887 | **865** |

Even under the last grant the program is **287 lanes over**. Thirty-four
VALU instructions in the identified address computations remain live. Simply
subtracting every address producer would also credit work needed elsewhere.
The receipt reports that more permissive subtraction separately.

How many additional address groups would have to change? In three independent
experiments, grant the whole physical address producer of selected vector
loads in one other round, including each producer's other uses. A CP-SAT
model counts each shared ancestor if any of its original groups still needs
it. The checker verifies that candidate producers form an antichain and
reconstructs the winning source slice directly.

| Additional grants, on top of free lookups and root XORs | Fewest free groups to fit 51,600 | Work at the returned threshold | Work with all 32 groups free |
|---|---:|---:|---:|
| Round five only | 9 | 51,599 | 50,857 |
| Round seven only | 12 | 51,599 | 51,119 |
| Round nine only | 12 | 51,599 | 51,082 |

Each threshold leaves one lane of slack under the stated grants. These
are upper limits on affordable replacement work and conditional lower
bounds on the number of groups. A paid producer must account for every
introduced operation and any downstream consumers that still need the
original address. Other compiler transformations change these figures.

## Reproduction

Use the pinned ordinary SSA export and its corresponding kernel, listed by
digest in the receipt. The optional export directory must be new.

```sh
PYTHONPATH=. python scripts/build_slot.py run --slot S --who packed-forward --minutes 5 \
  --purpose 'Check shared store payloads and live work' -- \
  python -O docs/research/ssa-gather-fields/packed_forwarding.py \
  "$SSA" "$KERNEL" --export-matched "$OUT/matched" > "$OUT/result.json"
cmp "$OUT/result.json" docs/research/ssa-gather-fields/packed-forwarding.json
```
