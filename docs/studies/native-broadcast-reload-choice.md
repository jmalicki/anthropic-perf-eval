# Optional native broadcast reload

`--broadcast-reload-limit COUNT` offers up to COUNT scalar broadcasts to the
whole-kernel solver. The greedy hint keeps the ordinary `vbroadcast`. The other
option is eight scalar stores and a vector reload. Every selected use has the
usual memory rows. The stores precede their reload, the reload precedes reuse,
and the original covering store follows the temporary writes and reads.

All staged sites use one slice. The physical analysis discovers the slice
either from a covering store or from an untouched vector in already disposable
indices. It checks complete access widths on both header layouts. The restored
case also checks the covering store's exact annotation and rejects an observer
inside the source interval. Scratch address operations use ordinary optional
producers and are paid once if any staged site needs them. A zero offer limit
preserves the baseline. The prototype inherits the alternative-group scheduler's
restrictions, including the existing incompatibility with shared SUB CSE
groups.

## Small native control

Three rounds, 16 items and height 5. One worker and a two-deterministic-time
budget in every solver case. The native tapes passed simulation and
machine-to-SSA dataflow proof under the frame-preserving memory contract.

| Whole-kernel choice | Cycles | Staged sites | Deterministic time used |
|---|---:|---:|---:|
| Disabled | 50 | 0 | 1.59722 |
| Solver chooses | 50 | 0 of 2 | 0.68900 |
| Both staged | 57 | 2 of 2 | 1.66299 |

The forced tape wrote one shared Values window. Its two vector reloads took
place at cycles 8 and 12. The original store restored the final output at
cycle 52. Compared with the disabled SSA, the forced choice removed two
broadcasts and added seven scalar address adds, one constant load, sixteen
scalar stores and two vector reloads. The unrestricted choice kept the
original operation set.

## Full native control

With the offer disabled, the #357 recipe reproduced 884 cycles and the
archived instruction digest `03078db45b7f5412c0a939a90b565c7569274ed76017c6640ab56b09c34c875c`.
Simulator replay and the kernel-to-SSA proof passed.

The full graph had 32 live broadcasts eligible for matching. The memory
proof offered none. The first rejected footprint is the round-9, group-0
tree `vload` (SSA op 7186). It reads lane 0 of FMA op 7181. The standalone
address analysis could not bound that carried address. The emitter's
annotation gives a tree range of `[504, 1016)` and width eight. Treating that
annotation as its own proof would let an incorrect footprint hide an alias.

The disabled and enabled CP-SAT controls each returned a proved 904-cycle
incumbent in 2.00237 deterministic time on a budget of two. Both schedules
came from the complete greedy hint. Their native model exports were
byte-identical at SHA-256
`868d00902c79a15d42800a14e6c3d7976d6f6a0aaa6bbc74ceceba33433b2850`.
This is a comparison of the same model after the optional proof declined
the new forms. A forced full-kernel run refused before solving.

## Reproduce

With the native release extension built, use the repository build slot
workflow to run each mode. Omit `--plan` for the small fixture, or pass the
archived plan for the full controls. [Native 884 plan](stage1-graded-884-plan.json)

```sh
uv run python -m scripts.research.native_broadcast_reload --mode off --out /tmp/reload-off
uv run python -m scripts.research.native_broadcast_reload --mode choose --out /tmp/reload-choose
uv run python -m scripts.research.native_broadcast_reload --mode force --out /tmp/reload-force
```
