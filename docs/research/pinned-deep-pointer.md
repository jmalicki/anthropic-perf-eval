# Removing deep pointer selects on the graded 895 calendar

This diagnostic applies one local rewrite at a time to the emitted graded 895
SSA and calendar. It preserves the existing grandchild bank operations and
all original issue ticks. The script's command-line entry checks the exact
kernel and SSA digests from the archived address execution contract. It does
not install a normal compiler choice.

## Matched and blocked site

The first experiment compares round 8 groups 9 and 0. In group 9 the VALU
true-state restore is issued at tick 303. The old AND at tick 305 can read all
eight restored words; the old parity bank is reused by other work before
tick 308, so it cannot feed the FMA directly. The repair finds a contiguous
eight-word bank with no interfering readers or writers in the required
interval and assigns the existing AND there. The FMA reads those bits
directly. The FLOW select at tick 306 disappears, with no additional issued
ALU, VALU or LOAD operations in this window. Group 0 declines because its
old parity AND issues at 138 and the true-state producer is later, at 143.

Using the same physical checks across both rounds accepts nine sites. The
other 55 fail per-lane true-state readiness at the old AND. Round 8 frees
ticks 306, 389, 419 and 474 for groups 9, 12, 13 and 15. Round 9 frees ticks
250, 432, 459, 485 and 538 for groups 5, 12, 13, 14 and 16. The remaining
readiness constraints might change with a larger retiming window. One
round-8 site illustrates why SSA-level summary ticks understate the issue.
Group 8 has scalar ANDs at tick 281, the same tick its restore writes the
vector, so those lanes still see the preceding state.

The logical candidate names a restored-state SSA value feeding the AND and
the parity SSA value feeding the FMA. Neither edge prescribes a scratch
address. The placement pass consumes each lane's production tick and the
FMA use tick, moves the parity home when that interval overlaps an original
write, and verifies that the previous and next scratch owners remain
undisturbed. The test exercises the extended parity and the next owner
at the same subsequent bundle. Restore-before-AND is a semantic dependency
of this candidate. Observed restore lateness is a refusal only for the
pinned placement, where the ticks cannot move.

## Pointer and actual node

Let `B` denote the header length, `i` the logical tree index and `b` the
low bit of the lazy hash. The baseline pointer is `P = B+i-7` and its
advance is `2P + 9-B-b`. The restoring XOR's low bit is set, so true
parity is `1-b`. For `B=8`, lane 7 already gives `P=i+1`.
For `B=7`, raise each of the four private, shared initial packet-offset
literals by one, and consume lane 6 in all 768 affected load users in
rounds 8–10. In the rebased arm, the remaining native selects use the
same shared broadcasts with their scalar bias recomputed as `B xor 6`.
That expression yields 1 under the dispatched seven-word ABI, so
unswitched advances produce `2P + 1-b` as well.

The script proves the pointer and consumed-word equalities with bit vectors
and arbitrary symbolic memory. The proof applies to each of the eight lanes
and both transitions. For both layout arms, a matched update, including the
eight downstream VLOADs and their eight scalar node XORs, uses the same
loads and arithmetic as the local baseline and one fewer FLOW issue.
The new frozen window can reach the first index word at the tree tail.
That final word is valid memory and occupies lane 7, which has no observer
in the rebased arm. All window consumers and reaching scratch writes of
the new lane are checked before rewriting. No extra stores are made.

Sakauma's frozen 880 source uses the same `P=i+1`, lane-6 representation
at depths 8–10 and directly adds true parity to the doubled pointer. This
experiment isolates that recurrence on our physical schedule while retaining
our own packet setup and surrounding hash computation. [Pinned 880 traversal
source](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1140-L1150)

## Dual-layout replay

The two arms branch after four common startup bundles. Spare scalar ALU
slots compute `4<6`, identify `B=7` using `B&6`, and synthesize the
existing constant 9 as `19>>1`. Moving the existing literal 33 from FLOW
to the freed LOAD slot gives the branch an issue slot at tick 3. The
eight-word arm's terminal jump coissues with its final stores. The resulting
image has 1,786 static bundles and executes 895 per layout. The startup
adds three ALU operations per path, zero extra LOAD issues, and zero net
FLOW issues on the frozen path. The local rejoin adds one FLOW issue.

The recipe is a fixed-calendar experiment. The arithmetic and consumed-word
identity is symbolic; strict correctness and speed tests and dual-layout frame
checks validate the emitted image on their inputs. It makes no claim about
unrecognized header layouts or a measured runtime decrease.

```sh
python -m scripts.verify_address_execution_contracts --out /tmp/graded895
python -m scripts.research.pinned_deep_pointer \
  /tmp/graded895/graded.kernel.json /tmp/graded895/graded.ssa.json \
  --site 8:9 --site 8:0 --out /tmp/pinned-deep.json
sh scripts/check_upstream.sh --strict --kernel /tmp/pinned-deep.json
```

The input pin refers to the archived pre-vselect-footprint SSA serialization.
A current rebuild can emit different debug metadata with identical machine
instructions. To regenerate the pinned files, run the first command in a separate worktree at archived-verifier commit
`4d41fe79`. Omit the `--site` filter for the
nine-site version.

## Schedule-free provider handoff

The normal count-bound planner also discovers the choice in the virtual SSA
and emits a source-bound typed provider plan. The layout adapter must establish
`P=i+1` and the native one-minus-lazy-parity addend for that arm. The virtual production explicitly chooses restored-state AND
forwarding versus retaining the original select. A plan can select a site
even when its restored value is scheduled too late in the source. Neither
the source issue order nor the register-to-scratch map participates in
matching or binding the plan. The native unplaced SSA export reports hidden
keep-live uses, precomputed deltas and observations. The matcher also checks
explicit RAW and memory-edge users of the retired operations. Missing
auxiliary-use metadata is accepted only for the exact archived source.
Any constant restoring XOR with an odd low bit admits the parity identity.
The typed producer counts are a count relaxation, and the source plan still identifies the native cover when the
optimizer cannot provide a cover.

```sh
python -m solver.count_bounds plan-parity /tmp/graded895/graded.ssa.json \
  --parity-site 8:9 --parity-site 8:0 --out /tmp/parity.plan.json
python -m scripts.research.pinned_deep_pointer \
  /tmp/graded895/graded.kernel.json /tmp/graded895/graded.ssa.json \
  --plan /tmp/parity.plan.json --out /tmp/pinned-deep.json
```

A native `emit_only` graph can be used as the planning source before
allocation. In that case pass it as `--plan-source` to the realization
command; the consumer revalidates every selected virtual binding against
the placed source before trying to allocate it.

The fixed-calendar consumer realizes group 9 and records group 0's refusal
while keeping its native implementation. Omitting both `--parity-site`
flags proposes all 64 forwarding sites at the count optimum on this source.
The fixed-calendar consumer realizes nine, retains the other 55 native
sites, and replays both layouts at 895. A normal native rebuild consuming
these provider identities is a separate realization path.
