# Constructing a 127-cycle native calendar

Reapplying the [resource-work priority portfolio](../resource-aware-calendars/README.md) to the verified 128-cycle incumbent constructs a **127-cycle** calendar on the same open compiler model. The original constraints complete that calendar at 127 with no alternate implementation selected. Native lowering uses 497 peak live scratch words. Both ABIs replay in 127 cycles at seeds 123 and 9241, and symbolic stored-word checks against the native SSA pass on both headers. [Physical receipt](physical.json) · [Complete assignment](assignments.json.gz)

The successful policy uses the verified incumbent for priority, weights the maximum transitive work per engine by four, and applies two backward/forward placement passes. It proposes dates that respect the selected engines. A private full-model completion fixes those proposed dates and the known resource membership, keeps every original constraint, and consumes 0.00000368 deterministic units. Neither the construction nor the original optimizer imposes a benchmark-specific priority by default.

## Projected LOAD order controls

The projected LOAD calendars are diagnostic preferences only. The importer transfers their ordering onto the incumbent's existing multiset of LOAD ticks, without fixing any clock in the full model. The four-date swap relative to the compact earlier witness is already reflected in the 128 incumbent's relative order. Applying just that swap leaves the priority input unchanged and produces the identical 127 assignment. [Four-date comparison](four-swap.jsonl)

Transferring the entire initial projected ordering changes 62 hint dates but yields no strict constructive improvement over 128. At hard makespan limits 127 and 123, both complete soft-hint arms returned `UNKNOWN` with no incumbent under a configured one-deterministic-unit budget each. The successful 127 came from the generated calendar followed by full-model completion. [Whole-order comparison](full-order.jsonl)

A later projection checked multiple early VALU windows. Substituting its ordering into the new incumbent changes 70 soft hint dates. Neither that guide nor the incumbent-only control generates a proposal below 127 in the same portfolio. These outcomes leave feasibility at lower horizons open. [Separated-order comparison](separated.jsonl)

## Reproduce

Run from the project root in the project Python environment. Use the solver lease for exact completion and cutoff tests. The assignment directory must exist with fresh output paths.

```sh
export PYTHONPATH=packages/cpsat_lab:.:docs/research/resource-aware-calendars
study=docs/research/native-load-order-repair
source_model=docs/research/late-bit-affine-join/open.pb.gz
incumbent=docs/research/resource-aware-calendars/assignments.json.gz
python "$study/repair.py" "$source_model" "$incumbent" "$study/four-swap-input.json" \
  --project-delta --constructive --target 127 --target 123 --budget 1 --out "$OUT"
python "$study/repair.py" "$source_model" "$incumbent" "$study/four-swap-input.json" \
  --target 127 --target 123 --budget 1
python "$study/repair.py" "$source_model" "$study/assignments.json.gz" "$study/separated-input.json"
```

For native replay, use the [offered-model replay procedure](../native-calendar-hints/README.md#reproduce) with the original model bytes and the `positive_work` assignment as `solution.json`.
