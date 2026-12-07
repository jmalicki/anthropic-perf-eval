# Removing unit multipliers from packet-address FMAs

The compiler supports eager lowering via `--transform unit-scale-fma` and an
[open CP-SAT choice](native-unit-fma-choice/README.md). Both use the same
coefficient proof. Eager lowering keeps the destination, runs after deferred
packet addresses and explicit address forms, and lets normal dependency
construction, dead-code removal and scalar shifting process the new operations.
Both options are opt-in. Use one mode at a time. Eager lowering declines
pre-existing conditional operation IDs and rejects graph-specific forced shifts,
choice restrictions and makespan certificates.

## Current native reproduction

The checked-in [883 reserve plan](../studies/stage1-graded-883-plan.json)
produces the same full control tape. The shortened input is its first 11 rounds.
It retains all groups and address forms, trims the three round-prefix arrays
and drops strided readouts after round 10.

| Rounds | Cycles original → eager | Arithmetic lanes | LOAD | FLOW | STORE | Peak scratch |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 11 | 710 → 709 | 37,286 → 37,278 | 1,399 → 1,398 | 573 | 95 | 1,162 → 1,156 |
| 16 | 883 → 884 | 52,655 → 52,647 | 1,655 → 1,654 | 861 | 95 | 1,224 → 1,254 |

Both eager arms lower 32 round-9 FMAs. The full arm moves eight of those
subtraction lanes to ALU. The complete paired kernels passed symbolic
machine-to-SSA checking and full protected-frame replay on both header layouts
with seeds 123 and 9241. These are deterministic greedy executions without a
solver.

The ordered instruction-list digests for the 11-round pair are
`ff8910a2014be2ac8d4ac9b88df39d3b4184e1474e29d35b62bfcc26dbc9d26b` and
`f1c870baf1879f227d8e54304dbd602e826087b2a9bcfcfec5aa939786ef6cf6`.
The 16-round digests are
`4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b` and
`d6aa5f17930275c151362dbff44a8abe58819b0e4e9b913aae2eef2d5170a0d5`.

```sh
uv run python scripts/build_slot.py run --slot any-build --who unit-fma \
    --purpose 'reproduce the reserve pair' --minutes 4 -- \
    uv run python -m scripts.research.greedy_neighbourhood \
    --plan docs/studies/stage1-graded-883-plan.json --only plan/justify10 \
    --variant-append unit-scale-fma --out artifacts/unit-fma-reserve
```

## Archived evidence

On the [late-CSE native 884 tape](late-packet-setup-sharing.md), `unit-scale-fma` rewrites 32 round-9 address FMAs from `(-1) * digit + pointer` to `pointer - digit`. All 256 rewritten lanes become eligible for scalar ALU issue. Dead-code elimination removes the shared `-1` broadcast and its scalar constant load. The full compiler build saves eight arithmetic lanes and one LOAD. The best matched treatment takes 884 cycles, while the control takes 883 with the existing `reserve` shift policy.

## Same-source comparison with physical lowering

The archived reserve control has instruction-list SHA-256 `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. That exact tape is the input to the current [cold 881 route](881-constant-issue/native-cold-route.md) and the reserve arm of the [fixed-calendar unit-FMA pass](calendar-unit-fma.md).

| Reserve-plan arm | Executed cycles | Lowered FMAs | Arithmetic lanes | LOADs |
|---|---:|---:|---:|---:|
| Native control | 883 | 0 | 52,655 | 1,655 |
| Native SSA lowering before greedy scheduling | 884 | 32 | 52,647 | 1,654 |
| Physical lowering on the existing calendar | 883 | 32 | 52,647 | 1,654 |

Both lowerings save the same work on this source. The native rewrite lets the scheduler choose issue engines and allocate scratch against the changed dependency graph. Its matched reserve result costs one cycle and raises peak scratch from 1,224 to 1,254 words. The physical rewrite preserves the 883 calendar and exposes 32 synchronous shifts for downstream retiming. The cold 881 route uses that physical pass together with store-pointer sharing, guarded scratch allocation, and retiming. These three reserve arms use no solver.

Replaying the archived reserve pair reproduced 883 and 884, and temporal SSA equivalence proved equal final values and memory outside disposable indices on both headers with zero SMT queries. Applying the current physical pass to the archived reserve control reproduced the published digest `3e7d81a797533fdf71152960d156f77750eed54c9bbf23ed4f28a7c4fd54c729`, proved ordered physical memory equivalence, and replayed at 883.

These rows use the earlier eager implementation. The open scheduling choice keeps the FMA available.

## Whole-kernel arithmetic attribution

Dynamic dataflow on both frozen seeds 123 and 9241 assigns 40,960 lanes to hash arithmetic, 768 to repairs and 4,096 to node XOR in both the late-CSE native tape and the archived public 861. Native child selection before XOR already covers all 128 groups at rounds 4, 6, 8 and 15. The public tape spends 12 additional round-15 arithmetic lanes on routing. The native tape spends 240 lanes on 30 broadcasts and the public tape spends 48. All 30 native broadcasts have a real vector or FLOW consumer, so splitting scalar-only users cannot retire those producers by itself.

| Round | Native 884 address arithmetic | Public 861 address arithmetic | Native excess |
|---|---|---|---:|
| 3 | 272 VALU FMA lanes | 256 VALU FMA lanes | 16 |
| 5 | 448 VALU FMA lanes | 256 VALU FMA lanes | 192 |
| 7 | 512 VALU FMA lanes | 0 | 512 |
| 9 | 512 VALU FMA lanes | 72 ALU and 184 VALU subtraction lanes | 256 |
| 10 | 256 VALU FMA lanes | 256 VALU FMA lanes | 0 |
| 14 | 256 VALU FMA lanes | 224 VALU FMA lanes | 32 |
| Total | 2,256 | 1,248 | 1,008 |

The round-9 public mechanism suggests a lowering that is independent of packet placement. The native round still needs the other 256 FMA lanes to produce its pointer base. The unit-multiplier rule enables ALU placement for the subsequent digit update and saves its shared setup. The raw 861-cycle arithmetic deficit falls from 995 to 987 lanes on this graph.

## Lowering and measurement

The late SSA pass runs after packet address activation, late CSE and address-form selection. It recognizes typed VALU FMA operands proven to be uniform `1` or `-1` via a literal broadcast, or `1` via a self-equality. The identities hold modulo `2^32`. It keeps the FMA's destination and replaces the three inputs with the addend and the unscaled operand. The dependency pass rebuilds the edges and eliminates any unused setup. The rule applies only to live vector instructions in straight-line SSA.

| Greedy setting | Control cycles | Unit-scale cycles |
|---|---:|---:|
| Pinned | 884 | 885 |
| Stagger 8 | 885 | 884 |
| Stagger 10 | 885 | 884 |
| Justify 6 | 886 | 885 |
| Justify 16 | 884 | 885 |
| FLOW priority `feeds-load-first` | 884 | 885 |
| Shift policy `reserve` | 883 | 884 |

At the pinned setting, the rewritten round-9 digit update issues 16 subtraction lanes on ALU and 240 on VALU. The other 256 round-9 address lanes still issue as VALU FMAs. Across the tape, ALU issues change from 10,431 to 10,463, VALU issues from 5,278 to 5,273, LOADs from 1,656 to 1,655, and peak scratch from 1,216 to 1,240 words. Both arms issue 95 STORE and 860 FLOW instructions. Their instruction-list digests are `ad4e2161b2a8d5bcfb9ec754ea5dae370cd82422ab3fcef24265abd02b44aebc` and `5a252eb8b946e7a46493f4f43f5afa13e30184f02c0663ba5a1d28c22ebd974f`. All matched builds passed machine dataflow, both-layout sampled replay and strict frozen grading with the protected frame. Independent temporal SSA equivalence proved the pinned pair equal on both headers for final values and memory outside disposable indices with zero SMT queries.

With the archived branch and its release native extension, create a scratch copy of the 884 plan with `late-pure-cse` appended to `build_options.transform` for the control. The saved plan supplies graded execution and the recorded address forms. Run the pinned pair in a build slot.

```sh
uv run python scripts/build_slot.py run --slot any-build --who unit-fma \
    --purpose 'reproduce the full-kernel control and treatment' --minutes 4 -- \
    uv run python -m scripts.research.greedy_neighbourhood \
    --plan /path/to/copied-884-plan.json --only plan/justify10 \
    --variant-append unit-scale-fma --out artifacts/unit-scale-fma
```

Set `build_options.greedy_shift_policy` to `reserve` in that copy for the matched reserve run. `scripts.lane_role_attribution` takes the emitted control and the archived public 861 tape and reproduces the round and opcode counts above. The archive file SHA-256 is `e9ccbed1a065fc6c676ea813300a6be9782de2447024b0bd678e574d61db2905`.
