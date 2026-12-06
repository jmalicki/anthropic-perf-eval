# Late scratch-lane materialization

A packed broadcast can have one observed word after physical allocation. A vstore may read that word alongside seven words written by other operations. The late pass indexes each physical read by its strictly earlier reaching definition, including each lane of a mixed operand. If the broadcast has one observed word and an exclusive scalar producer, the allocator binds that value directly to the observed lane and removes the broadcast. The original and scalar-copy encodings remain available.

| Tape | Execution cycles | Removed VALU issues | Pooled arithmetic lanes removed | ALU, LOAD, STORE and FLOW change |
|---|---:|---:|---:|---:|
| dual16, fixed scratch placement | 887 | 1 | 8 | 0 |
| dual16, reallocated | 887 | 2 | 16 | 0 |
| Guarded dual16, fixed scratch placement | 894 | 0 | 0 | 0 |
| Guarded dual16, reallocated, each path | 894 | 3 | 24 | 0 |

On dual16 the retained lanes are word 297 read by the vstore at cycle 49 and word 969 read by vstores at cycles 90 and 109. In the guarded common prefix they are word 134 read at cycle 50, word 1244 read at cycles 94, 100 and 111, and word 1228 read at cycles 90 and 109. The guarded vstore users and producer clocks match across the two paths. A VALU instruction at cycle 83 reads the old word 1228 before writeback, so moving the original scalar producer earlier at that physical address would change the read. Reallocation preserves both reaching definitions. The pass keeps the entire branch bundle fixed and pins the 1,189 words it or either continuation reads before their next overwrite. The branch reads its predicate before any co-issued write commits.

Both reallocated tapes preserve the source issue clocks and the order of every memory operation. An independent reconstruction checks the reaching word at every retained operand, the opcode and immediate, physical issue capacity, and fixed region live-outs. Each executable tape matches the benchmark values and protected memory frame across nine seeds on each of the 7- and 8-word ABIs.

The reduced CP-SAT solver freezes all unrelated issues. With the original forced, it selects the source tape. Forcing all narrowings at the old placements is infeasible in both tapes. Letting it choose at those placements selects one direct scalar producer in dual16 and three original broadcasts in the guarded prefix. With reallocation, forced and open both select every exclusive scalar forward. These solves finished within 0.000002 deterministic seconds each. A separate capacity control has one cycle for original and open and two cycles for forced. The original broadcast can coissue with a bundle that fills ALU and FLOW, so forced scalar materialization needs a second cycle. The control checks execution and the observed scratch word for four 32-bit inputs.

Canonical SHA-256 of the emitted instructions

| Tape | SHA-256 |
|---|---|
| dual16 887 | `90cdbf9999a04fb7e30c4a789394280695d654c1b6b3882aa3c2e5eec0a5f707` |
| Guarded dual16 894 | `2ef6ab6d14461366d8a2090d836b62fcc829af860d21e304d2385dd16e785b11` |

## Reproduce

Use the project Python environment. The second tape comes from the [guarded dual16 revision](https://github.com/jmalicki/anthropic-perf-eval/tree/975b8a45). Use fresh output directories.

```sh
python -m scripts.research.scratch_lane_study \
  docs/research/interleaved-pooled-retiming/dual16-887.json.gz "$SOURCE_OUT"
git show 975b8a45:docs/research/dual16-terminal-coordinate/guarded-894.json.gz > "$GUARDED_TAPE"
python -m scripts.research.scratch_lane_study "$GUARDED_TAPE" "$GUARDED_OUT" --guarded
python -m pytest -q tests/test_scratch_lane_materialization.py tests/test_scratch_version_layout.py
```

The study emits the checked tape, reaching-reader coordinates, deterministic search effort, and per-case replay receipts. The saved issue reductions are inputs for subsequent scheduling over the transformed machine SSA. The original calendars in this study still execute in 887 and 894 cycles.
