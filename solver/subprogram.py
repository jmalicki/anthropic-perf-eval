"""Schedule a cut of the compiler's SSA program with the production CP-SAT model.

The sub-program entry point (scheduler_rs `kernel_builder/subprogram.rs`): the program is
emitted exactly as `build_tick_tock_kernel_ssa` emits it (same options), run through
transforms, dependencies and DCE, then cut to the given op ids and scheduled alone with the
same passes and the same CP-SAT model as a whole kernel (segment mode for the cut's live-ins
and live-outs). No second model.

A cut is a dict (the binding's `subprogram_json`)::

    {
      "ops": [op ids, as the program's scheduler JSON lists them in ssa_ops],
      "live_ins": {"v12_v": {"ready": 3, "addr": 40}},   # optional, per live-in
      "live_outs": ["v99_v"],                             # optional, beyond those read outside
      "scratch_budget": 1536,                             # optional
      "issue_calendar": {"horizon": 40, "reserved": [      # optional, local clock
          {"engine": "Valu", "start": 4, "end": 10, "slots": 5}
      ]}
    }

Live-ins default to ready at cycle 0 with an address chosen by address assignment. The result's
stats carry `subprogram_live_ins` / `subprogram_live_outs` (name -> address) and `lb_cycles`; the
scheduler JSON (output_json) carries the same boundary under `subprogram`, which
`verification/kernel_dataflow.py` reads to seed live-ins and check live-outs.

The issue calendar holds the exterior's per-engine slot demand at fixed local cycles.
Intervals are half-open and disjoint per engine. Engine names are Alu, Valu, Load,
Store and Flow. The cut issues within the declared horizon, including every shifted
lane and select component. Caller-supplied live-in readiness and a separate boundary
check still govern cross-cut dependencies, memory order and physical scratch reuse.

Declared live-in addresses reserve their words for the whole cut. Scheduling uses the
benchmark machine and runs CP-SAT directly after preparing the greedy start, skipping
per-section repair. Ordinary cuts use the production tuning's greedy-derived horizon and
ALAP cap when available. The cap defaults to the greedy cycle plus 15 and can be disabled
with `cpsat_greedy_alap_slack="none"`. With an issue calendar, the greedy schedule only
supplies hints. The declared horizon limits the cut, and the exterior reservations reduce
the available slots.
"""

from __future__ import annotations

import json
from typing import Any, Optional


def subprogram_build_kwargs(
    cut: dict, args: Optional[Any] = None, *, output_json: Optional[str] = None, verbose: bool = False, **overrides: Any
) -> dict:
    """Keyword arguments for `scheduler_rs.build_tick_tock_kernel_ssa` that schedule `cut`.

    `args` / `overrides` are the build options, as for `kernel_build_args.build_kernel_with_args`.
    CP-SAT is forced on and the execution contract is `graded` (no pause bundles around a cut).
    """
    from kernel_build_args import args_to_build_kwargs

    overrides = {"use_greedy": False, "emit_pauses": False, **overrides}
    overrides.pop("execution_contract", None)
    kwargs = args_to_build_kwargs(args, output_json=output_json, use_git_sha=False, **overrides)
    kwargs.update(
        verbose=verbose, use_cpsat=True, execution_contract="graded", subprogram_json=json.dumps(cut, sort_keys=True)
    )
    return kwargs


def schedule_ssa_subprogram(
    cut: dict, args: Optional[Any] = None, *, output_json: Optional[str] = None, verbose: bool = False, **overrides: Any
):
    """Schedule `cut` of the program the options describe; returns `(instrs, stats)`."""
    import scheduler_rs

    return scheduler_rs.build_tick_tock_kernel_ssa(
        **subprogram_build_kwargs(cut, args, output_json=output_json, verbose=verbose, **overrides)
    )
