# Vector issue capacity on the expanded graph

## Eight VALU issues in the drain with modes free


The source pricing inequality `60M − 8 × priced ≥ 52,850` limits the 447 priced optional vectors to eight at makespan at most 882. Each of the two old broadcast setups is required by 62 old arms, each paired with a distinct priced new arm. For each setup and for the two previously unowned arithmetic clocks, the checker finds nine distinct old-arm paths of at least four ticks to makespan. At least one of each set of nine old arms must be active under the eight-issue budget. These paths place the issues before the final three ticks.

The common new setup can only be active if a new arm uses it. Each of its 124 possible consumers has a checked path of at least four ticks from the setup vector to makespan. The source releases the common setup vector at tick 2 or later and the two old setup vectors at tick 3 or later. The 447 directly priced vector issues start at tick 4 or later and at least 28 ticks before makespan. These groups cover every vector issue outside the balanced and unconditional core. All possible drain VALU issues therefore share the 64-lane owner envelope, giving at most eight under free modes at H882. The four-tick startup bound of 14 proved above uses the pinned selection. [Source-path receipt](h882-open-drain.json)

Counting one unit for every active VALU interval gives `V = 6,175 − S + K + P`. Here `S` is the sum of the 3,816 shift bits, `K` is the sum of the 447 priced bits, and `P` is the sum of the three setup-vector presences. The checker evaluates this exact count at the ordinary hint as 5,273 and records the coefficient digest. At H882 the two old setup bits in `P` are one.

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
python "$study/h882_open_drain.py" "$expanded" "$study/proof.json" "$study/combined-proof.json"
```
