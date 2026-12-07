# Parallel mux choices in the ordinary 883-cycle plan

The ordinary [native reserve plan](../../studies/stage1-graded-883-plan.json) already enables both parities for all 32 groups at R4, R6, R8 and R15. Its R8 child selection has 64 demanded parity selectors. The parallel-mux pass finds its new opportunities at R3, R5 and R14. The measurements use the ordinary plan's leased records, address forms and scheduling options. [Parent parallel-mux study](https://github.com/jmalicki/anthropic-perf-eval/pull/875)

## Displacement proof

A pair of inner muxes reads the same predicate and has a constant difference on each corresponding branch. The old pass matched both branches when their subtraction trees already had the same shape. In the 62 missed pairs, the corresponding branches are `X - 18` versus `X - 6`, and `X - 12` versus `X`, underneath their broadcasts. The shared scalar SSA word can be opaque. The added matcher peels authenticated scalar constant offsets from either operand and uses wrapping 32-bit arithmetic. A bounded walk reaches the same opaque word on both sides. The walk traverses total arithmetic with no independent ordering metadata. The transformation also checks that all original fault-capable operations survive.

The ordered SSA proof independently verifies both branch differences for every lane under both headers. R3 has 30 pairs at −12, R5 has eight at −6, and R14 has 32 at −12. The pass offers one shared literal and broadcast per distinct displacement. Every outer mux still uses its proved Boolean condition.

| Ordinary full build | Eligible sites | Cycles | Pooled arithmetic | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Baseline | – | 883 | 52,655 | 1,655 | 861 | 95 |
| Original matcher, forced FMA | 8 | 885 | 52,718 | 1,656 | 844 | 95 |
| Original matcher, offered | 8 | 883 | 52,655 | 1,656 | 861 | 95 |
| Extended matcher, forced FMA | 70 | 893 | 53,204 | 1,653 | 722 | 95 |
| Extended matcher, offered | 70 | 883 | 52,655 | 1,657 | 861 | 95 |

All four changed builds prove all 512 final memory words on each header, with zero SMT queries. Their physical tapes pass scratch dataflow, the graded frame check, and reference replay at seeds 123 and 9241 on both layouts. The offered greedy builds select the original VSELECT encoding at every offered site. All native CP-SAT choice variables remain Boolean. The forced model's projected floor rises from 881 to 889, while the offered model's projected floor is 880 in both versions. The original reserve model has a separate 882 lower bound. Its certificate covers the original model. [Original reserve bound](../native-reserve-startup-bound.md)

## Matched reduced controls

Each arm uses one worker, seed 0 and a budget of one deterministic unit. CP-SAT
proves each optimum and lowers it for whole-memory replay on both headers.

| Fixture | Original | Forced FMA | Offered | Offered with FMA required |
| --- | ---: | ---: | ---: | ---: |
| High mux is unshared | 10 | 9 | 9 | 9 |
| Independent high-mux output and VALU pressure | 14 | 15 | 14 | 15 |

The second fixture independently stores the high mux result, so the forced arm
retains that mux. The solver picks the faster encoding when both are available.
Refusal controls exercise unequal displacements, input dependence, an explicit
release time and a forged constant alternative.

## Fixed-tape retiming

The original eight-site forced tape has a matching 885-cycle floor at its emitted scratch placement. A fresh three-cycle scratch reuse guard relocates 8,270 components and verifies 146,121 reaching scratch reads. On that recolored tape, CP-SAT proves 880 infeasible in presolve at 0.00000009 deterministic units, even with synchronous scalarizations and exact ALU octet fusions available in the projected model. The 881 decision returns UNKNOWN. The separately regenerated offered tape with a four-cycle scratch reuse guard also returns UNKNOWN at 880. Both use their own generated source schedules as hints. These decisions cover the specific recolorings and encoding families.

## Reproduce

Build the native extension at `93e3d709b23a7aa7f423f392d7a322cd56096d5a` for the original matcher and at `11bf99a6bf3d2422c492b8eca10b341ed69b8f47` for the archived extended-matcher receipts. Use the same project environment for the controls and retain each arm in a fresh directory.

```sh
study=docs/research/ordinary-parallel-mux
run=$(mktemp -d)
for arm in baseline forced offered; do
  PYTHONPATH=. uv run --locked python "$study/measure.py" build "$arm" "$run/$arm"
done
for arm in forced offered; do
  PYTHONPATH=. uv run --locked python "$study/measure.py" build "$arm" "$run/$arm-export" --export-model
done
PYTHONPATH=.:packages/cpsat_lab uv run --locked python "$study/measure.py" check "$run"
```

Use `--original-matcher` with the checker for the parent result. For the original matcher recoloring, use the following commands. Repeat the retiming with
horizon 881 on the forced recolor and horizon 880 on the offered recolor, both with a
configured budget of 6 deterministic units. Record the solver's consumed work as
reported. [Receipts and tape digests](receipt.json)

```sh
uv run --locked python -m scripts.research.retiming_scratch "$run/forced/kernel.json" \
  --reuse-gap 3 --repack-one --out "$run/forced-gap3.json"
uv run --locked python -m scripts.research.retiming_scratch "$run/offered/kernel.json" \
  --reuse-gap 4 --repack-one --out "$run/offered-gap4.json"
uv run --locked python -m scripts.reschedule_kernel "$run/forced-gap3.json" \
  --both-headers --hint original --workers 1 --target-horizon 880 --cpsat-deterministic-time 8 \
  --valu-shift --revectorize-alu --cpsat-mandatory-window-floor --seeds 4 --json "$run/forced-880.json"
```
