# Reuse an upper witness across capacity alternatives

`reuse_setup_schedule(source, target, schedule)` can turn a checked schedule into a constructive upper bound for the same count-model graph under changed issue budgets, scratch size, or background reservations. Source and target must retain the same engine names, horizon, site and operation IDs, alternative encodings, dependencies, releases, readers, and pinned memory obligations. Resource budgets, scratch capacity, and explicit background usage or scratch blocks supply the counterfactual. The procedure pins the selected encodings and all non-setup issue cycles. For each used shared setup with no external observers, it searches from the first reader minus one back to the source issue cycle. It places the setup at an available slot and then repacks scratch with the existing first-fit allocator. The target validator checks the entire result before any makespan is returned. If the new placement fails, the source placement and a repack remain available as candidates. Failure gives an unknown upper bound.

Moving the setup later preserves its declared release and its precedence to every fixed reader. Its live interval starts later and ends at the same last read. Exact resource and scratch checks cover the selected placements, and the corresponding lower-bound proof is verified against the new target instance. This constructor uses no endpoint solver. It retains the source timing outside setup and therefore cannot improve the fixed non-setup critical path.

The existing upper-bound pipeline accepts the pair through `upper_bound(target, setup_source=(source, schedule))` and `bounds.derive(target, setup_source=(source, schedule))`. For the offline CLI, pass the same flags when producing and reusing the certificate. The target instance binds its own certificate. A shifted witness transfers neither a source proof nor a source restriction.

```sh
python -m solver.count_bounds bounds target.json --offline \
  --setup-source source.json --setup-schedule source-schedule.json --out target-proof.json
```

## Evidence

- A two-encoding instance has an ask of three scratch words under eager setup. With two words the existing greedy constructor returns no schedule. The alternate placement moves setup from cycle 0 to 2 and gives a checked upper bound of 4. The independent oracle finds both encodings tied at 4. With no issue slot available for setup, the constructor returns unknown.
- The existing four-group compiler-derived `iso4` window has upper bound 43. Its recorded optimal encodings include one that uses a shared broadcast at cycle 0. Reserving all six VALU slots at that cycle invalidates the input witness. Moving its broadcast from cycle 0 to cycle 10 preserves a validated target upper bound of 43, and the ordinary offline proof consumer checks the matching lower bound of 43 and the two exclusions at site 1990. Both the early and late placements use 160 words under the original scratch allocation model. The measured benefit concerns the capacity reservation.

```sh
uv run -m pytest tests/count_bounds_cases.py -q -s \
  -k 'reuse_setup or setup_witness_reuses or shareable_setup'
```
