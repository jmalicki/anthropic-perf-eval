# Retiming the expanded compiler's 883-cycle instruction selection

The original instruction selection needs 5,273 VALU issues. The expanded source allows at most 5,272 VALU issues at 882 cycles with that selection. Reaching 882 therefore requires changing at least one of the incumbent's physical instruction modes. The open model remains at **[882, 883]** cycles. [Fixed-selection service certificate](h882-fixed-service.json) · [Expanded source and independent floor](https://github.com/jmalicki/anthropic-perf-eval/pull/648)

## Projected calendar and fallback

The ordinary 883 hint passes exact replay on source SHA-256 `befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0`. Its 4,432 physical issue-presence bits cover every source enforcement variable. Another 256 Boolean coordinates are source-defined latency copies. The calibration specializes timing rows and active intervals by those checked values in a private projection. It uses the [linear-size compulsory calendar builder](https://github.com/jmalicki/anthropic-perf-eval/pull/651) to retain 18,355 active issue clocks. Any successful calendar would be sent to exact completion with all original machine and scratch constraints.

| Stage | Result | Deterministic units |
| --- | --- | ---: |
| Fixed-mode projected calendar at H882 | UNKNOWN, no calendar | 5.000233 |
| Exact completion | Skipped | 0 |
| Open optimizer with certified 882 floor and ordinary hint | FEASIBLE, incumbent 883 and bound 882 | 2.999770 |
| Total | Replayed 883 incumbent | 8.000003 |

The projected model has 72,396 variables and 224,578 rows. After its budget expired, the fallback kept the original model, hint and free choices, with exactly one appended `makespan ≥ 882` constraint. One worker, seed zero and level-two linearization apply to both solves. The fallback received the difference between eight units and the projector's actual consumption. Its assignment passed source replay. [Calendar receipt](h882-calendar.json) · [Fallback receipt](h882-calendar-fallback.json)

## Source-bound fixed-mode obstruction

The separate diagnostic specializes the same physical mode selection and counts active issues in the original engine cumulatives. The source domains place all 5,273 active VALU starts at or after tick zero. The checker bounds the vector work in three disjoint regions.

| Region at H882 | VALU upper bound | Source argument |
| --- | ---: | --- |
| First four ticks | 14 | Short projection retains necessary source clock implications and capacity with the selected encodings |
| Middle 875 ticks | 5,250 | Six VALU slots per tick |
| Last three ticks | 8 | Source-relative timing and ownership by mandatory stores give at most 64 arithmetic lanes |
| Total | 5,272 | |

The independently solved startup projection returns OPTIMAL at 14 in 0.006562 deterministic units. The drain checker assigns all 544 potentially late arithmetic instances to mandatory stores. Its limits are 16 weighted lanes for owners on the penultimate tick and 48 for owners on the final tick. This accounting uses the expanded model and its fixed active setup intervals. The 64 weighted lanes permit at most eight VALU issues. The one-vector deficit rules out the pinned selection at H882. The staged timeout makes no contribution to this proof.

## A cut over the original physical mode bits

Let `D` be the sum of the physical mode bits that differ from their values in the 883-cycle hint. For each original zero bit the term is the bit itself, and for each original one bit the term is one minus the bit. This count uses all 4,432 physical mode bits. The latency copies are already determined by source equalities.

The unrestricted floor and the fixed-mode proof imply `makespan + D ≥ 883`. If `D = 0`, the vector-service proof requires at least 883 cycles. If `D ≥ 1`, the unrestricted floor of 882 supplies the inequality. In general, a global floor `L` and a floor `B > L` under a complete binary assignment imply `makespan + (B − L)D ≥ B` for its mismatch count.

At H882 the cut requires at least one changed bit. Removing terms from `D` strengthens the cut and requires certifying the obstruction under the remaining mode assumptions. The measured 5,272 ceiling here applies to the complete original selection. A smaller proof can examine which mode substitutions enter the four-tick threshold projection and whether the drain credit follows from a weaker condition on active old arms and common setup.

## Reproduce

Use the environment with OR-Tools 9.15.6755 and the package calendar constructor. Set `expanded` to the authenticated expanded model and `floor` to the single-row certified export. The receipts pin both inputs. Use fresh output paths.

```sh
export PYTHONPATH=packages/cpsat_lab:docs/research/native-proof-strength:.
study=docs/research/native-affine-expanded
python -m scripts.build_slot run --slot S --who expanded-h882-calendar --minutes 5 \
  --purpose 'Project fixed modes at H882' -- python "$study/h882_calendar.py" "$expanded" new-calendar
python -m scripts.build_slot run --slot S --who expanded-h882-calendar-fallback --minutes 4 \
  --purpose 'Run the remaining open budget' -- \
  python "$study/h882_calendar_fallback.py" "$expanded" "$floor" new-calendar/receipt.json new-fallback
python -m scripts.build_slot run --slot S --who expanded-h882-fixed-startup --minutes 2 \
  --purpose 'Check the fixed vector service ceiling' -- \
  python "$study/h882_fixed_service.py" "$expanded" new-calendar/receipt.json
```
