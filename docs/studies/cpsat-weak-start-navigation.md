# Ranked calendar repair from the native 922-cycle start

The solver received only the complete 922-cycle hint from the unchanged
native model. Greedy justification count zero produced this hint. The
protobuf SHA-256 is
`1d2d4d144f22870ff72d3530891bf20a9658d7f04bcc8d36965acf9c1f0eb4f6`.
The test uses #375's ranked cuts and seeks a 921-cycle witness. It measures
movement from a genuine weak start on a graph with independently known
shorter schedules. [Solver implementation and initial study](cpsat-incumbent-calendar.md)

## Matched comparison

Each arm received the same exported model, one worker, seed one and a
configured budget of 0.8 deterministic units. The repair arms spent at most
0.2 configured units per attempt. They rank cuts by resource slack and keep
model constraints for dependency, scratch and allocation legality. The
unrestricted arm keeps the original makespan objective.

| Arm | Result | Deterministic time to first 921 | Consumed dtime |
| --- | --- | ---: | ---: |
| Unrestricted hinted search | UNKNOWN, zero branches | — | 0.802804153 |
| Ranked repair | 921 | 0.008093520 | 0.092676497 |
| Ranked repair with fixed-calendar folding | 921 | 0.008096520 | 0.092677565 |

Both repair arms first proved the 32-cycle neighborhood at cut 906 infeasible.
The next cut at 890 freed 386 operations over a 64-cycle window. Both solves
returned 921 there after 3,470 branches and four conflicts. Folding replaced
41,313 constant or inactive interval references with 183 calendar segments.
The original-model checker accepted both assignments. They have identical
operation cycles and differ in 16 solver values.

The unrestricted result stopped on deterministic time. Both successful arms
finished on a proof scoped to their temporary neighborhood. The times to
first 921 include all consumed time in the prior repair attempt. These are
search results from the weak input, with the stronger starts held out.

## Native replay

The 922 control and the unfolded 921 witness passed exact compiler
reconstruction, scheduled dataflow, sampled replay on both layouts, strict
vendored upstream tests and the frozen memory-frame check. Scratch peaked
at 1,104 words for both. The 921 instruction SHA-256 is
`2d6e446f3ad0c3d996c967f6cced5538910d57bedfb1220d18f6f2103eb53991`.
[Decision record](cpsat-weak-start-navigation-results.json)

## Continuation from the solver's own witness

The continuation replaced the original hint with the complete unfolded
921 assignment. Clearing the hint from both protobufs yielded identical
bytes. This retained the same graph and excluded independently available
stronger schedules. The driver recomputed resource-slack rankings and
sought 920. It used a 3.2-unit deterministic budget and a slice of at most
0.5 configured units per repair.

The run tried eleven neighborhoods and consumed 3.332267 deterministic
units. Five neighborhoods were infeasible and six returned UNKNOWN.
OR-Tools overshot the configured deterministic budget. Every stop was
either a local proof or a deterministic limit. The terminal best was
the already replayed 921 witness. Cumulative time from the original 922
input was 0.008093520 deterministic units to the first witness and
3.424943500 to the end of the restart. The continuation supplies no full
infeasibility proof for 920.

## Reproduce

Use the raw `justify-0.pb` native export from #382 under solver slot S.
The source model uses native compiler revision
`188b1f3e3a61e2a34cbcc75e4e3d7890cde085ea`.
[Export instructions](https://github.com/jmalicki/anthropic-perf-eval/pull/382)

```sh
uv run python scripts/build_slot.py run --slot S --who weak-calendar \
  --purpose "ranked repair from native 922" --minutes 6 -- \
  uv run python -m scripts.research.cpsat_incumbent_neighborhood "$model" \
    --strategy compress --deterministic-time .8 --span 32 --slice-time .2 \
    --full-fraction 0 --target 921 --wall-backstop 300 --out artifacts/weak-921
```

Use `--fold-calendar` for the folded arm and `--strategy hinted` for the
unrestricted control. Use a fresh output directory per arm. Place the
original PB and the witness solution array in `CPSAT_REPLAY_DIR` as
`model.pb` and `solution.json` before reconstructing with the exact
native build options and justification count zero.

For the continuation, replace the PB's hint with the unfolded
`solution.json` using `with_hint` from the same module. Run the ranked
command on that PB without `--target` and use
`--deterministic-time 3.2 --slice-time .5`. The driver sets the next
target from the current complete solution and recomputes its ranked cuts.
