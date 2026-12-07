# Matched schedules for packed gather ADDs

Eight scalar loads gather Tree words from noncontiguous addresses. Each
loaded word is added to its corresponding RHS lane, and a VSTORE writes the
eight sums. The packing rewrite changes eight scalar ADDs to one vector ADD.
The two arms use the same addresses, RHS words, memory effects, and scratch
locations. The private load destinations already form a contiguous vector, so
this fixture needs no copies.

CP-SAT reschedules every instruction, including the loads, the final store,
and the competing ADDs. The competing ADDs use separate ingress and output
words. Their outputs are observed in the replay. Each fixed solve chooses one
implementation, and the open solve can choose either implementation in the
same optional-interval model.

| Workload | Fixed original | Fixed packed | Open |
| --- | ---: | ---: | --- |
| Gather alone | 6 | 6 | 6, packed ties |
| 72 independent scalar ADDs | 7 | 6 | 6, packed |
| 36 independent vector ADDs | 6 | 7 | 6, original |

At two LOAD slots per tick, the last of eight loads cannot issue before tick
3. Its ADD issues at least one tick later, and the store follows by at least
one tick, so both arms require six ticks. Under scalar pressure, the original
arm issues 80 ALU instructions and exceeds the 72 slots available in six
ticks. Under vector pressure, the packed arm issues 37 VALU instructions and
exceeds the 36 slots available in six ticks. These bounds match every fixed
witness and prove the open minima by taking the better fixed bound.

Each selected calendar is checked against issue capacities and the source
scratch versions under bundle read-before-write rules. All nine emitted tapes
replay at their stated cycle counts on both ABIs and two seeds. Each replay
checks the whole final memory image and all pressure output words against
unsigned 32-bit reference additions. The receipt records the issued clocks,
bounds, tape and payload hashes, and consumed deterministic time.

The pressure ADDs model independent work in this fixture. The study uses a
fixed scratch layout and makes no full-kernel scheduling or allocation claim.

```sh
PYTHONPATH=. python docs/research/ssa-gather-fields/pack_controls.py
```

[Recorded result](pack-controls.json)
