# Scheduling two-predicate lookup records

Eight queries each load a record, compute a branch from its first word, select a child, then compute a second branch from that child. The pair selects one of four pointers. The physical result includes a full eight-word load through each selected pointer. One workload has an affine relationship between row and target. An independent seven-row table permutes the 28 targets. The compiler control consumes the four pointers from the input image. A second image interchanges their two field axes while preserving the logical mapping.

The 861 reference uses two shifted views of a record and ordered writes to gather a vector of selected pointers. In this experiment an early store places two adjacent candidate fields across a lane's home. Its address shifts by zero or one word. A second store uses another pair of fields. It overwrites that home only when its predicate holds. Other lanes use scalar stores to repair their homes. A single vector load returns the eight pointers. Among lanes with a following initialized record to supply the padded width-eight views, there are 33 nonempty sets of wide homes separated by at least two words. The study derives each address vector from the selected homes. It uses no reference instruction dates. [Reference trace and reversal test](https://github.com/jmalicki/anthropic-perf-eval/pull/821)

## Physical result

The paid case materializes all bank and sink address vectors using ordinary literal loads. The ready case supplies them as explicitly counted input scratch. The images provide already staged records and disposable, disjoint routing memory. Each arm checks its entire final memory, all selected pointers and every loaded target word on the frozen and local ABIs. A separate checker enumerates each lane's possible final producer under independent predicates and replays a serialized physical witness for every offered wide-home placement, both field layouts and both setup modes. CP-SAT can issue overlapping stores together only in their specified slot order, and reloads follow their writers.

| Paid input | Best original | Four paired wide homes forced | Best scalar-store bank | All choices |
| --- | ---: | ---: | ---: | ---: |
| Affine targets | 22 | 36 | 32 | 22, arithmetic |
| Permuted targets | 22 | 36 | 32 | 22, register transpose |
| Same permuted targets, field axes exchanged | 22 | 35 | 32 | 22, register transpose |

These are exact makespans for the supplied instruction choices and physical scratch operands. Register transpose copies 32 scalar fields into four columns, then uses three vector selects. The forced paired route uses eight wide stores and sixteen scalar stores. The scalar bank uses 32 scalar stores. It can write the fields in predicate-availability order with either record layout. Transposing the record is necessary only for a wide scratch view to shift on the other predicate. The complete open set also offers scalar selects, hybrid scalar/vector selection and the previous four-way wide-store option.

The single-group cut has spare scalar arithmetic capacity. Applying these routes inside the full benchmark also requires pricing the existing child selector, setup records, shared scratch and memory lifetimes, and any saved or restored backing. The full native implementation currently loses cycles on its two checked inputs. [Native provider](https://github.com/jmalicki/anthropic-perf-eval/pull/823)

With four independent groups sharing one issue calendar, a paid paired-bank schedule finishes in 71 cycles and the scalar bank needs at least 72. The open portfolio still proves 55 cycles with direct register transpose. [Multi-group study and receipts](multi.md)

## Why the solver could prove 22

Each alternative has an instruction DAG with minimum edge lags and a capacity for each issue engine. Counting the ancestors that compete for one engine gives a lower bound on the release of an instruction. Applying the same argument to descendants bounds the ticks that must remain after issue. Both quantities can be added at the same instruction. For example, the earlier branch-bit operation in the paid transposed scalar bank needs at least six ticks before issue and 25 after. This certifies at least 32 ticks including its own issue. A forward bound on the final node alone gives 31. [Per-alternative calculation](route_bounds.py)

Every open solution must select exactly one implementation. The minimum of these per-implementation lower bounds is therefore an unconditional lower bound on the objective. In the following runs all three models had the same verified 22-cycle hint, 22-cycle upper horizon from that hint, issue capacities, precedences and alternatives. Each received one deterministic time unit, one worker and seed zero. The second model appends just the unconditional bound to the first model. The third uses the stronger release and trailing times at each clock, without the extra global row.

| Paid input | Path and port counts, result / bound | Add one global constraint, result / bound (deterministic units) | Per-clock resource windows, result / bound (deterministic units) |
| --- | --- | --- | --- |
| Affine | 22 / 11 | 22 / 22 (0.008731) | 22 / 22 (0.005482) |
| Permuted | 22 / 21 | 22 / 22 (0.008595) | 22 / 22 (0.000147) |
| Permuted, exchanged axes | 22 / 19 | 22 / 22 (0.008922) | 22 / 22 (0.000147) |

The path-and-port models consumed 1.000000–1.000003 deterministic units on the paid inputs. The paid permuted solve made 1,016,887 branches. Both strengthened formulations closed every open instance at zero branches. All comparisons use OR-Tools 9.15.6755 with solver symmetry set to zero. On the paid forced transposed paired fixture, default symmetry produced an internal `absl::btree_map::at` exception during presolve after validating the model and accepting the complete hint. The switch is identical for every measured arm. No search time is assigned to the independent deterministic DAG calculation. [Solver receipts](paired-results.json)

## Reproduce

Use the project Python on PATH and run the CP commands under the repository S slot. All paths below are relative to the repository root.

```sh
s=docs/research/record-continuation-choice
PYTHONPATH=. python "$s/paired.py" --verify-placements-only
PYTHONPATH=. python "$s/route_bounds.py"
PYTHONPATH=. python "$s/paired.py" --all-placements
PYTHONPATH=. python "$s/paired.py" --all-placements --only-open --path-windows --model-dir "$out/path"
PYTHONPATH=. python "$s/paired.py" --all-placements --only-open --path-windows --choice-floor --model-dir "$out/floor"
```
