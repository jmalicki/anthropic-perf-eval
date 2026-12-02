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
cycle 52. The compiler kept the ordinary broadcasts in the unrestricted
case.

## Reproduce

With the native release extension built, use the repository build slot
workflow to run each mode. Omit `--plan` for the small fixture, or pass the
archived [native 884 plan](stage1-graded-884-plan.json) for the full controls.

```sh
uv run python -m scripts.research.native_broadcast_reload --mode off --out /tmp/reload-off
uv run python -m scripts.research.native_broadcast_reload --mode choose --out /tmp/reload-choose
uv run python -m scripts.research.native_broadcast_reload --mode force --out /tmp/reload-force
```
