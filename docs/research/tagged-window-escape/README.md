# A cross-engine lower bound for the tagged 886-cycle tape

The exact tagged parent-cursor tape has a feasible 886 and a certified fixed-graph lower bound of **885**. The proof uses the physical scratch bindings, exact scratch RAW/WAR/WAW edges, and the audited two-ABI finite memory frontier of the fixed-retiming study. At 884 cycles a nearly full ALU window forces one of two ALUs earlier. Either early ALU demands the same 13 prefix LOADs, and that prefix has only 12 LOAD slots. [Tagged producer and commands](https://github.com/jmalicki/anthropic-perf-eval/pull/809) · [Fixed-graph conventions](https://github.com/jmalicki/anthropic-perf-eval/pull/803)

Consider a schedule of horizon 884. Ticks 88–880 have 9,516 ALU slots and must contain 9,515 ALU issues. The two ALUs at ordered operation IDs 1771 and 1773 may issue before that window and must issue by its end. Both are outside the 9,515 mandatory issues, so at least one must issue by tick 87. The 13 LOADs in the receipt precede each of those ALUs by at least 82 ticks, with individual exact lags of 82–87. Every one must issue by tick 5. Two LOAD slots per tick allow 12 issues over ticks 0–5. This contradiction is specific to the fixed graph. The 885-cycle horizon remains open.

The checker reconstructs both ABI traces and audits the memory frontier before deriving the earliest and latest issue dates and all supporting precedence paths. The receipt names the two operations and the 13 common predecessors. It supplies neither a solver result nor trusted path lengths. The positive and negative tests exercise the proof on a separate graph, remove a common dependency or reduce the ALU demand, and reject aliased operation IDs.

Freeing the physical scratch bindings removes scratch WAR and WAW. The same ALU-to-LOAD proof does not carry over. The remaining value-dependency graph has a separately verified **879** lower bound. At horizon 878, 10,507 ALUs must issue in ticks 2–876, which have 10,500 slots. Its upper bound remains the feasible fixed tape, and it does not assume a physical scratch allocation for every possible retiming.

## Reproduction

Build the 886-cycle tape using the producer and first-use retiming commands at `5a3d3d68`. The checker expects a plain bundle-list JSON with ordered instruction SHA-256 `940c4e25bd1067d309db05dbae9609d7e787277df8cbec1542c85863c75fe3b6`. Run from the repository root. Verification uses no solver call.

```sh
uv run pytest -q tests/test_window_escape.py
study=docs/research/tagged-window-escape
PYTHONPATH=. uv run python "$study/verify.py" "$TAGGED_886" "$study/receipt.json"
```

## Let CP-SAT discover the deadline

Use `--cpsat-window-escape` to enable the inference in fixed-physical retiming. It scans mandatory-engine windows with one free slot. From each pair of operations that can only escape to the left, it propagates the implied deadline to their common predecessors. If a propagated deadline makes a resource window infeasible, the makespan floor increases. A deadline proved at the model's upper horizon restricts the start domain directly. A deadline proved only at the lower horizon applies when the makespan equals that horizon. Issues with an optional engine never contribute to the window count for that engine.

The benchmark runs used one worker, seed zero, the source tape as the hint, and two configured deterministic units. Each returned tape was checked symbolically under both ABIs.

| Fixed physical graph | Baseline objective / bound | Inferred objective / bound | Baseline deterministic time | Inferred deterministic time |
| --- | ---: | ---: | ---: | ---: |
| Tagged parent cursor | 886 / 884 | 886 / 885 | 3.066940 | 3.073570 |
| Independent reallocated table | 884 / 884 | 884 / 884 | 0.014165 | 0.014165 |

On the tagged graph the H884 probe finds the overloaded LOAD prefix automatically. The H885 and H886 probes produce no deadlines. The solver starts at 885 with the original row and variable counts, while the best found schedule stays at 886. The independent graph already has a tight single-resource lower bound. The same discovery on the tagged value-dependency graph with scratch reuse edges removed finds no extra deadlines and leaves the floor at 879. The comparison does not install a bound in the freely allocated Rust SSA scheduler.

Reconstruct the independent input with the reallocation commands in the cross-tick study. The driver's output includes the complete source digest, first incumbent and inferred windows. [Independent fixed tape](https://github.com/jmalicki/anthropic-perf-eval/pull/803) · [Comparison receipts](cpsat-receipt.json)

```sh
PYTHONPATH=. uv run python -m scripts.build_slot run --slot S --who window-escape --minutes 5 \
  --purpose 'Compare inferred ALU and LOAD deadlines' -- \
  python "$study/compare.py" "$TAGGED_886" "$OUT/tagged" --budget 2
PYTHONPATH=. uv run python -m scripts.build_slot run --slot S --who window-escape --minutes 5 \
  --purpose 'Verify an independent fixed calendar' -- \
  python "$study/compare.py" "$INDEPENDENT_884" "$OUT/independent" --budget 2
```
