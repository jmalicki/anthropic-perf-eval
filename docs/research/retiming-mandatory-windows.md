# Mandatory issue windows in the fixed-operation retimer

For a candidate makespan `H`, each operation with precedence head `a` and
precedence height `t` can issue at integer ticks in `[a, H - t]`. If more
mandatory operations of one engine are confined to a window than that engine
can issue in those ticks, the graph requires at least `H + 1` cycles.

Enable this check with `--cpsat-mandatory-window-floor`. It uses
earliest-deadline scheduling to screen each physical engine independently and
recovers a window with all the mandatory members needed to prove overload.
The scan relaxes precedence and co-issue constraints after deriving each
operation's bounds. Each physical issue in a co-issue group still consumes a
slot. Operations with an optional scalar or vector encoding are excluded from
the engine-specific check. The existing one-sided capacity bound remains
enabled.

Use `--cpsat-propagate-mandatory-windows` to additionally find saturated
windows. A saturated window uses all of its engine's slots, so another
mandatory issue on that engine must stay outside. If the window covers an
endpoint of the other issue's domain, move that endpoint past the window.
Propagating those cuts through precedence can create an overload on a
different engine. This check leaves disjoint domains unrepresented and does
not constrain operation starts at the untested makespans. An overload cuts
the CP-SAT makespan domain or returns an infeasibility certificate for an
explicitly bounded solve.

The result contains the rejected makespan, inclusive tick window, engine,
and member operation IDs. A propagated certificate also includes saturated
members and the resulting cutoffs, in application order. Use
`scripts.research.retiming_windows.verify_mandatory_window_proof` to recompute
domains from the same dependency graph and verify those steps. Pass the same
shiftable vector and flexible scalar IDs that the solved model uses.

On the [two-ABI fixed banked graph](https://github.com/jmalicki/anthropic-perf-eval/pull/673),
the one-sided floor is 897. At makespan 899, sixteen FLOW issues need the
fifteen slots at ticks 3 through 17. At makespan 900 those same issues saturate
ticks 3 through 18. Propagating the resulting eight FLOW cutoffs forces 471
LOAD issues into ticks 175 through 409, which have 470 slots. Both
contradictions depend only on the graph and physical engine capacities.

| Fixed banked graph | Replayed cycles | CP-SAT bound | Deterministic time consumed |
| --- | ---: | ---: | ---: |
| One-sided floor | 931 | 897 | 5.371222 |
| Mandatory-window floor | 931 | 900 | 5.371222 |
| With saturated-window propagation | 931 | 901 | 5.371278 |

All three runs used the same 931-cycle hint, one worker, seed zero, and a
four-unit deterministic limit. OR-Tools finished the internal batch after
the configured limit. Each incumbent replayed against the banked source
and the reference for two seeds under both headers. The 931-cycle
schedule remains an incumbent for this fixed physical graph.
