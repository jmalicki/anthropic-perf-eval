# Unrestricted parity, shifted FLOW and launch residual

This is a full native makespan optimization with all original instruction choices and clock domains open, not a root-only probe or an H882 cutoff. It starts from the [measured parity-only optimizer](parity-optimization.md), then adds the free-mode [shifted FLOW window](flow-shifted-window.md) and the [three-launch-shift vector residual](launch-vector-loss.md). The FLOW row uses an exact maximum of 34 original clock offsets and the source-certified 693 paths. The launch row uses `R = S − B10 − B11 − B12` and the existing parity coordinate `K`, after checking that its original literals match the certified vector-work set. Both are all-horizon rows; no clock, frame or mode is fixed.

The parity-only control is reused, not rerun. Its complete proto digest, OR-Tools version and parameter bytes match the prior 64-unit receipt. The composed model retains the original objective, all original variable domains and the complete 883 hint. The source and augmented models both replay that hint. The [manifest](composed-parity-flow-launch-manifest.json) records the model digests and source bindings, including the offset and residual variable indices.

| Arm | Incumbent | Bound | Deterministic units | Branches | Conflicts | LP iterations |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Parity control | 883 | 882 | 64.001886 | 23,509 | 0 | 72,474 |
| Parity + FLOW + launch | 883 | 882 | 64.000726 | 24,932 | 1 | 70,610 |

Both arms returned `FEASIBLE` with OR-Tools 9.15.6755, one worker, seed zero, linearization level two and a 64-unit deterministic limit. The composed arm overshot by 0.000726 deterministic units. Its chronological [callback log](composed-parity-flow-launch-events.jsonl) records an independent best-bound callback at 882 followed by the 883 incumbent callback at 1.263430 solver-reported deterministic units; there were no further callback events. No sub-883 assignment or optimality proof was found. Branch and LP counts characterize these two runs, not a general speed claim. [Composed receipt](composed-parity-flow-launch-result.json) · [Control receipt](parity-optimization-lifted.json)

Reconstruct the two models and validate the source digests, 693-path proof, original and augmented 883 hints, exact variable mapping and recorded callback/result consistency without solving:

```sh
python docs/research/native-proof-strength/composed_parity_flow_launch.py --check
```

This checks provenance and model identity, not the historical solver outcome. To rerun the composed arm only, use the shared solver slot and a new output directory:

```sh
python scripts/build_slot.py run --slot S --who composed-parity-flow-launch --purpose 'unrestricted composed optimizer' --minutes 35 -- \
  python docs/research/native-proof-strength/composed_parity_flow_launch.py --run-dir /tmp/composed-parity-flow-launch-new
```

The rerun saves callback events as they happen. A newly found sub-883 assignment is checked against the composed and original native models and saved for subsequent full compiler replay. If an external wall-clock backstop interrupts a run, it is incomplete; report consumed deterministic time when available.
