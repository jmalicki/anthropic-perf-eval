# Restoring the hash before the deep pointer update

The graded 895 program has 64 depth-8/9 index updates. Five more can use the
true hash bit on the existing calendar when the scheduler can move the shift,
two XORs and bit extraction together. Combined with the nine already-ready
sites, this saves 14 FLOW issues in each linear layout arm. The resulting
dual-layout program still executes in 895 cycles.

An adjusted hash word `L = E ^ (E >> 16)` has exactly two users at every
matched site. An AND supplies the old pointer-select predicate and an XOR with
the odd constant `C = 0xb55a4f09` restores the state needed by the next raw
node. The checker verifies SSA users, scalar aliases and the reaching physical
scratch definition of each operand. It can replace both users with the true
state `T = (E ^ C) ^ (E >> 16)` and `T & 1`. The true bit equals
`(L & 1) ^ 1`. The earlier pointer proof validates the bias and node lane
under each header, so the pointer FMA can consume this bit directly.
[Pointer recurrence and header guards](pinned-deep-pointer.md)

## What the schedule admits

CP-SAT keeps the source FMA, the downstream pointer FMA, every raw-node
consumer and all exterior slots at their original ticks. It assigns one
VALU issue or eight independent scalar ALU issues per operation, checking
source readiness per lane, engine capacity and next-cycle result availability.
For each site it minimizes scalar issues. A placement pass then reserves
contiguous scratch for each intermediate across its required lane lifetimes.
The combined witness uses disjoint overlapping reservations across the five new
sites. Individual placements can collide when combined.

| Round | Additional groups | Freed FLOW ticks in group order |
| --- | --- | --- |
| 8 | 7, 10 | 259, 330 |
| 9 | 6, 8, 9 | 273, 322, 344 |

With both XORs on the same serial chain and freedom to move the same four
operations, the issue-only control admits exactly the same 14 sites. The
change from nine to 14 demonstrates the value of opening local issue times.
This experiment establishes no additional site attributable solely to XOR
reassociation. The remaining 50 sites are individually infeasible for both
tested topologies under the stated exterior, source and issue-mode controls.
Their joint rescheduling, other circuits, and moving the downstream FMA
remain open. The cutoff applies to this 895 calendar. A different native
lowering can change all 64 sites.

## Verification

A relational checker compares each complete linear arm to its nine-site
reference. It initializes scratch as the machine does, executes all lanes
with pre-bundle reads, checks issue limits and scratch write conflicts, and
requires matching address/value store events and load addresses at each tick.
A matched load may return any shared word, except for the known initial
forest pointer in header word 4 before any store. Thus equality holds for
every allowed memory input by induction over bundles, including all stores
outside the result range. Full-width Z3 obligations cover the XOR and bit
normalizations. For each header the checker matches 13,059 word reads and
1,087 store slots. The shared prefix and dispatch use the earlier guarded
constructor. Strict frozen correctness and speed tests pass at 895.

To regenerate the input files, use the archived-verifier worktree described
in the pointer study. From the current checkout run

```sh
python -m scripts.research.verify_hash_tail_calendar \
  /tmp/graded895/graded.kernel.json /tmp/graded895/graded.ssa.json \
  --report /tmp/hash-tail-report.json --out /tmp/hash-tail.kernel.json
sh scripts/check_upstream.sh --strict --kernel /tmp/hash-tail.kernel.json
python -m pytest -q tests/test_hash_tail_calendar.py
```

The report retains CP status per site and topology. A timeout cannot exclude
a site. The certificate here is the checked pair of physical arms; a CP
status alone supplies no equivalence proof or new measured bound.
