# Compositional checking of a shared memory epoch

`verify_composed(route, layouts, case_limit=...)` and the provider option `compositional=True` can prove an ordered memory epoch without enumerating its entire joint guard domain. Each interior member must return its specified observations from arbitrary incoming memory and remain within the owner's footprint. For every shared guard assignment, the frame proof saves the actual incoming values, allows **every word any member may write** to become an arbitrary distinct value, then checks restoration and any boundary observations. An epoch that cannot meet these stronger assumptions falls back to the full finite oracle within the remaining budget, or returns UNKNOWN.

Any guard used in two or more members or in a member and the frame is fixed consistently before components are split. After fixing shared guards, the remaining guard axes of the components are disjoint. Therefore their per-component mandatory footprint unions are exact for that assignment. Across shared assignments, the checker intersects mandatory footprints and unions possible footprints. This matters when two complementary writes always touch a word together even though neither write is individually mandatory there. The small tests compare the complete footprint and provenance report with full enumeration and independently replay actual cell updates.

An interior read cannot inherit a value from a previous member unless the whole-epoch fallback verifies that dependency. Direct dependencies on the original image within an interior observation also use the fallback. The stronger frame proof may reject a program that restores its own live data within a member; the check reports UNSOLVED through UNKNOWN when it lacks budget for whole-epoch enumeration. The verifier accepts no unproved cover and preserves the original pinned ownership and unmodeled-observer obligations.

## Measurement

Run `python -m scripts.research.measure_memory_composition`. The harness registers the actual typed shifted-packet providers, counts the CP-SAT variables and constraints in the first solve and separately times proof and planning. The supplied FLOW background of 100 slots makes the alternative attractive; each run selected the checked routed cover. The numbers below are local measurements. The first planning time includes OR-Tools initialization.

| Eight-lane members | Full assignments | Component valuations | Effect check (ms) | CP variables | CP constraints | Planning (ms) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 256 | 257 | 11 | 10 | 26 | 20.1 |
| 2 | 65,536 | 513 | 24 | 13 | 41 | 1.0 |
| 4 | 4,294,967,296 | 1,025 | 54 | 19 | 77 | 1.5 |
| 8 | 18,446,744,073,709,551,616 | 2,049 | 144 | 31 | 173 | 2.3 |

For these independent eight-lane members, the exact number of component valuations is `256*N + 1` for one layout. Shared guards can increase this count. `Check.cases` records component or whole-epoch valuations actually tested; `Check.domain_cases` records the full domain cardinality.

## Captured native boundary

The optional command `python -m scripts.research.measure_memory_composition --capture tx.kernel.json --select 96` uses caller-supplied decoded data. On the 864-cycle capture it reads the physical boundary of PCs 96–97 on frozen seed 1. Child packets begin at scratch 802, 685, 804, 687, 806, 689, 808 and 691, with eight predicates at 592. Several packet windows alias other inputs. They share the same typed backing port and the same word identity at every overlapping offset. The provider verifies 256 predicate assignments plus one frame case. Its independently lowered native micro returned the eight selected words and preserved the entire captured memory image. This is an isolated boundary check with prepared address operands. It does not reschedule the public program or establish a new whole-kernel score. [Pinned 864 source](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/perf_takehome_864.py)

```sh
python -m pytest -q tests/test_composed_memory.py tests/test_checked_memory_provider.py tests/test_memory_effects.py
```
