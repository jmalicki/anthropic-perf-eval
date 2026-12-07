# Fixed-suffix native 883 startup neighborhood

This is a primal search for a complete assignment of the archived native 883-cycle model with more compulsory arithmetic work in ticks 0–13. A previous separate H=882 analysis requires at least 691 such lanes. The original 883 assignment has 638: 86 compulsory ALU issues and 69 compulsory VALU issues. The present search fixes the native makespan at 883; a higher count is only a prefix-progress witness and does not imply an 882-cycle schedule.

The search starts from the complete original assignment and verifies it against the source proto. It frees every member of operations whose hinted anchor is before tick 34, including their constant, select and shift decisions. It additionally releases operations 7132 and 7133: a separate verified 14-tick startup projection moves their clocks to ticks 2 and 6 and reaches 701 lanes, but this run does not fix them to those values or treat that projection as a source-feasible schedule. Original variables attached by small local linear, Boolean, interval or max constraints are also freed when they are not owned by a later operation. Other late operation variables and unconnected auxiliaries stay fixed to their original hint. The global shifted-operation count is free so it can reflect mode changes. Consequently, this is a restricted neighborhood, not the full set of 883 schedules.

The model keeps the original constraints and scratch resource. Fixed resource intervals are replaced by equivalent occupancy segments, using `fold_calendar` after fixing their clocks and guards. The objective counts exactly the original balanced compulsory arithmetic intervals that issue before tick 14. Its initial value is 638. Every reported candidate is checked against **all constraints of the original proto**, including its original, unfolded cumulatives and scratch, its makespan is checked as 883, and its prefix work is recounted independently, including separate compulsory and total ALU/VALU issue counts. A full assignment is saved only if this count exceeds 638. An unsuccessful search or an optimum in this restricted neighborhood does not prove that a wider neighborhood cannot improve the prefix.

The exact source proto has SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. The width-14, boundary-34 construction has 498 released operations and 13,900 free original variables out of 71,133. It replaces 48,759 fixed resource intervals with 906 calendar segments. It exposes 3,007 early clock events and 3,007 weighted issue terms.

Run from the repository root under solver slot S with OR-Tools 9.15.6755:

```sh
out=$(mktemp -d)
python scripts/build_slot.py run --slot S --who startup-primal-compact \
  --purpose 'maximize native 883 startup work' --minutes 8 -- \
  env PYTHONPATH=. python docs/research/native-startup-primal/study.py \
  docs/research/native-proof-strength/native-control.pb.gz \
  --boundary 34 --width 14 --budget 8 --output "$out/solution.json"
```

The search uses one worker, seed zero, a deterministic-time budget of eight, and a 900-second wall-clock backstop. A backstop stop is incomplete at the consumed deterministic time. The structural test checks that the source is unchanged, the model validates, the makespan is fixed at 883 and the hinted prefix count is 638.

## Recorded search

The boundary-34 search, including the explicit releases of operations 7132 and 7133, returned `FEASIBLE` after 8.000266 deterministic units, 148,722 branches and 1,237 conflicts. Its sole incumbent was the original 638-lane prefix: 86 compulsory ALU and 69 compulsory VALU issues. The returned complete assignment passed the independent verifier for every original source constraint and retained makespan 883. The solver's reported objective bound was 1,371; that loose bound applies only to this restricted neighborhood and does not prove its optimum. No improved assignment was saved. [Receipt](receipt.json)

An earlier run reached a feasible or optimal solver response but a Python vector-slicing error interrupted postprocessing before the result or its deterministic time was retained. The recorded corrected retry is the only measured outcome. Compared with the earlier high-threshold startup decision that froze late active clocks and asked for 691, this search maximizes early work from a valid 638 complete hint, also fixes other original variables outside the local dependency closure, folds fixed resource occupancy, and explicitly frees two otherwise late operations. The 701-lane input that motivated those two releases was verified in a 14-tick startup projection, not as a complete source-feasible assignment or a fixed assignment in this search. [Projection study](https://github.com/jmalicki/anthropic-perf-eval/pull/545) Failure to improve here is not a proof about larger neighborhoods.
