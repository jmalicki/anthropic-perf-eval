# Share the D6 ancestor in a D7 packet

The 887-cycle dual16 tape needs another 520 arithmetic lanes to fit
the 860-cycle pooled capacity. Relative to the 861 comparison tape, it
spends 384 extra lanes on R7 addresses and 162–176 extra on shared
helpers. It has five LOAD slots and zero FLOW slots of headroom at
860. A representation must save both arithmetic tranches with little
replacement work. [Matched tape accounting](../reference-stage-gap/README.md)

## Two fields have to move

Four observed D5 rows at tree-relative starts 15, 20, 25 and 30 fetch
eight words each. Six independent fields per row already require 24
words in 23 positions. The seven disjoint runs of starts across all
32 observed rows have lengths 6, 2, 6, 2, 6, 8 and 2. A run of length
*m* has *5m + 3* positions. If each row keeps at least five fields, a
run can accommodate at most min(*m*, 3) sixth fields. At most 18 of
32 rows can retain six fields, so at least 14 must omit at least two
of the seven. This counts distinct retained words, with arbitrary
tree payloads and separate pointer identities. An independent two-row
control with starts separated by six has all 14 positions. Moving
starts, sharing actual values or adding a read changes the premise.
[Five-field producer](https://github.com/jmalicki/anthropic-perf-eval/pull/695)
[Prior seven-field witness](https://github.com/jmalicki/anthropic-perf-eval/pull/753)

A joint producer and consumer can keep only `[root,P00,P10]` in D5
and source the two possible D6 children from D7. Let `H` be the high
anchor selected by the R5 hash bit. The original R7 read starts at
`P7 = H - 4*b6`, with its live triple at `P7+5..P7+7`. One aligned
read at `H` includes both triples in lanes 1–3 and 5–7. Store the
masked D6 ancestor of those two nodes in lane 0 and issue the read
before hashing R6. Its lane 0 supplies the R6 operand and the resulting
bit picks the R7 triple. Issuing the original read early would make
its address depend on its own loaded ancestor. The aligned read
depends only on the prior high bit.

The native provenance tracer checks both ABIs on seeds 1, 67, 123 and
9241. It follows each original tree word identity, constant XOR mask
and exact intervening memory writer. In all eight runs, all 64 masked
ancestors had a proved scratch definition before their corresponding
aligned D7 VSTORE. At each store, 51–54 ancestors were still resident,
leaving 10–13 to retain or rematerialize. Each trace had 256 original
physical reads of staged lane 0. Backwards scratch demand marks all
of those particular lanes dead. These are source trace results. A
whole-program pass would still need a write/read lease proof on the
staged slab, a scratch rebinding certificate and an early-load issue
placement. The reduced transformation pays separate copy issues to
assemble the modified store payloads.

R9 still observes the displacement. Compute
`P9 = fma(b6,-4,H+bias9)` and pass it to the exact R9 read and
the existing terminal R10 address calculation. The early packet
read removes the old R7 address FMA but the exact observer adds it
back at R9. The reduced replay checks the R5 hash input, lazy R6/R7 and true
R8/R9 states, both R9/R10 addresses, raw loads and the final mixed
word.
This retains the context missing from an address-only replacement.
[Loaded-pointer consumers](https://github.com/jmalicki/anthropic-perf-eval/pull/723)
[Arithmetic credit scope](https://github.com/jmalicki/anthropic-perf-eval/pull/735)
[Other ways to sink the late observer](late-observer.md)

## Paid physical result

Both forced modes use the same eight-lane input cut from the
native two-parent D5 and four-pack D7 producer. The original R5
entry value is an independent live-in per lane, chosen to cover all
eight parent/high/low combinations. Other declared live-ins are the
D5 row addresses, actual D7 producer payloads and masked ancestor
sources, scalar constants 0, 1, −4 and 2, the slab header address
and six output addresses. Hash literals, broadcasts, aligned store
addresses, setup stores and arithmetic in the closed cut are issued
by the machine. Each alternative writes only its specified D7
staging fields and output words. The fixture checks every memory word
against that alternative's specification and verifies exact observer
registers. It reaches a scratch extent of 1,424. That extent applies
to the reduced cut.

| Choice | CP-SAT status | Cycles / bound | Deterministic work | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original address | OPTIMAL | 97 / 97 | 0.161625 | 66 | 87 | 51 | 10 | 24 | 762 |
| Shared ancestor | OPTIMAL | 99 / 99 | 0.320581 | 122 | 87 | 51 | 10 | 24 | 818 |
| Open with original hint | FEASIBLE | 97 / 72 | 0.400016 | 66 | 87 | 51 | 10 | 24 | 762 |

The shared ancestor pays 32 staging copies and 24 scalar predicate
copies. Even with those copies free it cannot retire arithmetic
while retaining the exact late observer. Equal FLOW in this cut
comes from the control's eight scalar R6 child choices. In the
native arrangement those children can be chosen with two vector
issues per group. A direct paired readout has to keep both triples
live until `b6`. Two such scratch packets must start at least
seven words apart, since the later overlapping VLOAD can only
overwrite dead lanes. Even granting lane 0 dead and all predicates
available in the desired positions, one width-eight VSELECT can
pick at most four useful fields from the corresponding triplets.
Selecting all 24 fields therefore needs at least six FLOW issues per
group. This scoped lower bound applies to direct readout of both
triples. It leaves open a consumer that avoids assembling all three
selected fields, reuses another late predicate, changes packet shape
or changes which field counts as a live output.

The builder is `ancestor_packet.program()`. It uses
`study.solve`, with one exactly-one mode choice. The two forced
models add only the equality fixing that choice. Their feasible sets
partition the open model, so the two proven optima establish an
open optimum of 97 even though the open run itself reports only
72 as its lower bound. Both forced proofs requested 0.8 deterministic
time in total and consumed about 0.482206. The open run requested
0.4 and additionally used a complete incumbent from the original
forced run. These results describe a formulation gap and the cost
of this representation. They give no equal-budget performance
comparison against a solver that probes both arms. The [cold comparison](proof-gap.md) measures that strategy and closes the gap with conditional resource bounds.

## Reproduce

OR-Tools 9.15.6755, one worker, seed 0 and a limit of 0.4 deterministic
time per solve. Every emitted arm was replayed four times on each of
the two Machine ABIs. The script verifies the ordered native tape
digest before tracing or constructing the reduced cut.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who r7-ancestor-packet \
  --purpose 'Matched D6 ancestor carrier' --minutes 2 -- \
  python -O docs/research/r7-sibling-carrier/ancestor_packet.py \
  docs/research/interleaved-pooled-retiming/dual16-887.json.gz
```

[Receipt](ancestor-receipt.json)
