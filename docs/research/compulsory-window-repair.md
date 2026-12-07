# Proving a local calendar cannot improve

The one-tick contraction search uses CP-SAT to move instructions within overlapping windows. Each local model asks for a strict improvement in weighted issue overflow. The contraction search first checks whether it can prove that the current placement already minimizes that objective before building a model. A proof concerns that window, its current fixed neighbors, the allowed movement radius and the current objective. The next window is still eligible.

## Lower bound

Propagate the same precedence bounds used to build the CP-SAT model. For one resource, treat each unit of an instruction's demand as an independent job that can use any tick in its resulting interval. This relaxation allows parts of a vector to move independently and allows an instruction's different resources to move separately. Every original placement remains feasible in the relaxation.

A tick has a fixed number of free issue slots for the resource. Each additional unit incurs the tick's positive overflow penalty. Charge every unit the cheapest penalty anywhere in its interval. For each distinct penalty level, consider only units whose cheapest penalty reaches that level. Schedule as many of them as possible in free slots by choosing the ready unit with the earliest deadline. An exchange argument proves this maximizes the count. If a schedule uses a later-deadline unit where the greedy choice was available, exchange the two units when both are served, or replace the later-deadline unit if only it was served. The swapped placement respects both intervals.

Every unmatched unit in this relaxed matching forces at least one unit of overflow at that price level in the original problem. Summing the unmatched counts times the differences between consecutive levels gives a lower bound on weighted overflow. When each resource already attains its own lower bound, the sum with the solver's positive resource weights cannot decrease. The screen skips that strict-improvement solve. Overlapping resource counts such as scalar ALU and combined arithmetic lanes are intentional terms in the original objective.

The regression suite enumerates all tick assignments for 126 four-job interval multisets over three ticks at four different price patterns. It also exercises the search entry point on two mandatory FLOW operations and a single available tick.

## Deterministic work to recover the 881-cycle witness

The [prepared 882-cycle source](881-constant-issue/README.md) gives a positive control with a known one-tick improvement. Both arms searched the same 152 windows with a 75-unit deterministic budget. They returned byte-identical kernel files and the same ordered instruction hash, `b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e`. Both reached the same remaining LOAD overflow at tick 1 and used 0.00001629 deterministic units to encode it.

| Contraction search | CP-SAT windows | Windows proved unimprovable before CP-SAT | Total deterministic units to witness |
| --- | ---: | ---: | ---: |
| Original | 152 | 0 | 72.854602 |
| With interval matching | 109 | 43 | 70.414977 |

Matching saved 2.439625 deterministic solver units, or 3.35%, to the same verified schedule. The baseline calls for exactly those 43 windows accounted for the entire difference. The one-tick contraction search enables the screen by default and supports `--no-screen-windows` for comparison. These numbers measure CP-SAT work. The Python matching stage runs outside CP-SAT.

## Packed 881-cycle graph at horizon 880

The [literal-port compiler rewrite](https://github.com/jmalicki/anthropic-perf-eval/pull/491) gives an executable 881-cycle source with ordered instruction SHA-256 `490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb`. The original one-tick search used 75.000024 deterministic units across 164 windows and reached the literal encoder once. It found no 880-cycle schedule.

On matched 16-unit runs, the baseline attempted 48 windows in 16.000032 deterministic units. Rechecking their actual input calendars and domains classified 18 of the 48 as unimprovable. The original CP-SAT calls on those 18 consumed 1.149263 units, or 7.18% of that run, and every one returned its unchanged calendar. With the screen active, the search visited 50 windows, skipped 18 and gave 32 to CP-SAT in 16.000016 units. Both experiments ended at the deterministic limit. The screened run spent its remaining budget farther along the same search.

For comparison, an integer CP-SAT model fixing the first and last four ticks into separate buckets admits an assignment in 0.132561 deterministic units. It pools the entire middle into one bucket. With eight or twelve individually modeled ticks at each end, the bucket CP-SAT runs ended UNKNOWN at 6.000223 and 6.000164 units. The corresponding continuous relaxations all had zero minimum overload. None of these outcomes settles physical feasibility at 880.

## Reproduction

Use the packed kernel produced by the literal-port study. Run the same command twice, adding `--no-screen-windows` on the baseline invocation and selecting a fresh output path. For a positive control, use `docs/research/881-constant-issue/prepared-source.json.gz` and set the deterministic limit to 75.

```sh
python -m scripts.build_slot run --slot S --who local-window-proof --minutes 6 \
  --purpose 'Compare local repairs at a matched deterministic budget' -- \
  python -m scripts.research.constant_issue_search packed.kernel.json \
  --deterministic-time 16 --out /tmp/packed-window-result.json
```
