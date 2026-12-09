# Proving the two native store-layout choices

The child-staging transformation can keep three words per selected row or store just the two children after their root has been consumed. When row addresses are private, compaction wins. When the original addresses also feed the program outputs, the original wins. The joint solver found the better physical calendar on both workloads, but its native lower bounds stopped at 34 and 44. The portable CP-SAT companion can prove the two optima directly from the joint models. [Compiler transformation, physical replays and independent workloads](https://github.com/jmalicki/anthropic-perf-eval/pull/869)

| Workload | Selected layout | Mandatory FLOW issues in window | Earliest issue tick | Minimum lag from issue to makespan | Proved cycles |
| --- | --- | ---: | ---: | ---: | ---: |
| Private addresses | Original | 34 | 2 | 3 | 38 |
| Private addresses | Compact | 32 | 2 | 3 | **36** |
| Addresses retained | Original | 42 | 2 | 2 | **45** |
| Addresses retained | Compact | 47 | 2 | 2 | 50 |

Only one FLOW operation can issue per tick. For example, the 32 compulsory operations of the private compact layout have clocks in the inclusive window from 2 through `makespan - 3`. The window needs at least 32 slots, proving `makespan ≥ 36`. The companion derives the obligations by selecting each arm in turn, propagating its Boolean clauses, and following clock differences through intermediate model variables. Both selector values stay available in the strengthened model. For the private arm it derives `makespan ≥ 36 + 2 × original`. For the retained arm it derives `makespan ≥ 45 + 5 × compact`. The [receipt](results.json) lists every charged interval from the input protobufs.

## What CP-SAT gains from the bound

Each solve has one worker and a one-unit deterministic budget. All arms within each comparison share their original hint and objective. The native objective gives makespan priority over the sum of the issue clocks. The second comparison uses makespan alone. Cells show incumbent / lower bound, followed by consumed deterministic units.

| Workload and objective | Original model | Unconditional minimum | Selector-dependent bound |
| --- | --- | --- | --- |
| Private, native | 36/34 · 1.000047 | 36/36 · 0.778965 | 36/36 · 0.825026 |
| Retained, native | 45/44 · 1.004428 | 45/45 · 0.007991 | 45/45 · 0.008174 |
| Private, makespan | 36/36 · 0.254321 | 36/36 · 0.085673 | 36/36 · 0.045735 |
| Retained, makespan | 45/45 · 0.018960 | 45/45 · 0.007989 | 45/45 · 0.008172 |

The plain minimum closed both native gaps in less deterministic work than the selector-dependent row. The selector-dependent row showed its clearest benefit on the private makespan-only case. The source CP-SAT search also proved both optima within the same budget when asked to optimize makespan alone. These observations distinguish the cost of delivering a makespan proof from the cost of optimizing secondary issue times. The native runs used the compiler's absolute objective gap tolerance; the reported cycle proof is exact. The deterministic figures cover solver work. Certificate generation uses graph and interval calculations without calling an optimizer.

## Reproduction

Build the child-staging Rust test at [the pinned source](https://github.com/jmalicki/anthropic-perf-eval/commit/11d8cfd99ac6f781d191b3964fa35b6eea5f9905) with native CP-SAT enabled. Set `CPSAT_EXPORT_MODEL_DIR` to a new directory and run `native_joint_schedule_keeps_both_layouts_and_replays` alone. That test exports six source protobufs in order and physically checks the fixed and joint tapes on both supported headers. The two joint inputs are model_002.pb and model_005.pb. Using the Python project environment from this checkout:

```sh
PYTHONPATH=.:packages/cpsat_lab uv run --locked python docs/research/native-choice-service/compare.py \
  "$CPSAT_EXPORT_MODEL_DIR" "$output"
PYTHONPATH=packages/cpsat_lab uv run --locked python -m pytest -q packages/cpsat_lab/tests/case_floor_cases.py
```

The [general API](../../../packages/cpsat_lab/docs/resource-lags.md#a-bound-for-every-alternative) accepts clock indices, a complete choice and resource rows from any supported CP-SAT model. A negative selector, nonconstant origin and capacity of two are covered by an independently enumerated scheduling test. The [native Rust implementation](https://github.com/jmalicki/anthropic-perf-eval/pull/872) can add the corresponding inequalities while compiling.
