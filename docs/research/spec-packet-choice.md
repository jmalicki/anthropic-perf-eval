# Packet lowering inferred from scalar SSA

The input is a scalar `Fragment`, its physical scratch port map, and the
`FragmentMemory` contract. The warm benchmark supplies the same `warm-word`
specification in both runs. The comparison changes only whether the compiler
can discover packet alternatives.

```sh
uv run python -m scripts.research.spec_packet_choice --cases 4096
```

| Capacity | Scalar loads only, cycles (LB/UB) | Inferred alternatives, cycles (LB/UB) | Chosen inferred forms |
| --- | ---: | ---: | --- |
| Full | 6 / 6 | 4 / 4 | 2 direct, 2 packet + FLOW select |
| Half | 9 / 9 | 5 / 5 | 1 direct, 2 packet + FLOW select, 1 packet + ALU select |

Each of the four programs passed 4,096 frozen-machine replays against the
original scalar spec. These cover all 16 predicate assignments, aliased and
overlapping windows, and a packet beginning at the last legal address. Replay
checks observed reads, scratch outputs, exit memory, and cycles. All programs
use the same fixed input/output addresses in the 39-word compact scratch
budget. The inferred witnesses touched 35 words at full capacity and 34 at
half capacity. Their peak live counts were 16 and 15 words, respectively.

The recognizer follows live SSA definitions to pair `load(base + bit)` with
`load(offset(base, k))`, for `0 <= k < VLEN`. Both address producers must
refer to the same physical entry pointer. The caller declares that `bit`
contains 0 or 1 at entry. A memory case axis alone grants no assumption about
the value of a scratch word. For every combination of relevant finite arms,
the symbolic read and overread regions for this entry pointer must cover all
`VLEN` offsets. Full coverage of each arm makes the proof independent of other
entry pointers and of how memory axes are bound. Read-only execution permits
overlap and aliasing. Fragments with stores use the literal compiler. When
coverage or the Boolean declaration is missing, scalar loads remain available.

A Z3 test checks the compact witnesses against arbitrary entry scratch and one
shared symbolic memory, including aliased pointers, under the same ABI.


Each inferred site offers CP-SAT the original two loads or a wide load with
either a scalar FLOW select or ALU computation
`left + bit * (right - left)` in machine-word arithmetic. The latter requires
the same bound on `bit`. Each packet choice charges a scalar ALU copy of the
fixed lane, preserving the original scalar SSA interface. The scheduler can
remove address arithmetic when no selected form uses it. Logical pair results
are independently addressed in scratch because all native writes to those
results are scalar. The vector load itself still requires contiguous scratch.

The solver proves cycle bounds for the inferred local operation choices before
placing scratch. A feasible placement of an optimal calendar closes the
reported bounds. An unsuccessful placement reports its status and yields no
program, since another calendar of the same length might still fit. This
prototype searches a single conservative pairing per live load. The scalar
specification and its entry contract determine the candidate sites. The independent hand-constructed
warm program also measured 4 and 5 cycles under this ABI, so these cases
demonstrate recognition and local choice from a scalar spec at that timing.
