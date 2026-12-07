# Discover equal-displacement packet placements in native SSA

The canonical 883-cycle compiler input has 32 D3→D5 and 32 D5→D7 pointer families of the form `Q = 4P − 3I + k`. Here `I` is the Indices pointer from lane five of the header VLOAD. The two intervening path bits select the scalar term. Translating both the predecessor and its coordinate origin by δ translates the successor by δ in every arm. Applying the physical two-immediate rewrite from [the restored D3/D5 exchange](https://github.com/jmalicki/anthropic-perf-eval/pull/790) directly to this input would miss the coefficient on the predecessor.

The opt-in `scripts.emission_record_choices.linked_placements(schedule, options, allow_values=...)` discovers these families in an ordinary compiler export. It checks the entire lane-wise gather, recovers typed scalar definitions under both headers, and enumerates each Boolean branch. The source packet descriptors must match every gather-address domain and the RAW edges must cover its three demanded fields with real setup VSTOREs. The scan checks 512 D3/D14, 256 D5 and 256 D7 VLOADs on the full source.

The discovery returns new packet descriptors suitable for `build_kernel_with_args`. It keeps a linked pair at a common displacement and permits the remaining tables to move together by an independent displacement. It checks disjoint stored records and the bounds of every full-width read. Enabling a consumed Values lease is explicit. The native compiler builds the setup, gather and later address users from each descriptor. The study compares all staged words symbolically by their original tree index and XOR mask and verifies the physical lowering against the candidate SSA. The supported grammar is linear three-field packets in Indices or consumed Values, with an optional uniform stride. This provider is available for explicit comparisons.

## Complete 883 input

The D3/D5 pair occupies Indices+[0,120), followed by the 384-word D7 table. There are ten legal displacements with the original per-table leases and twenty with consumed Values available to all three tables. Holding D7 fixed allows only the original pair placement. Moving all three by the same amount permits shifts 0, 1, 2 and 3. The remaining placements either put small gaps between tables or put D7 first.

| Complete ordinary emission | D3/D5 shift | D7 shift | Cycles | Arithmetic lanes |
| --- | ---: | ---: | ---: | ---: |
| Source | 0 | 0 | **883** | **52,655** |
| Fastest changed layout | 0 | 3 | 885 | 52,664 |
| Best changed layout moving the pair | 1 | 1 | 887 | 52,656 |
| Fastest D7-first layout | 384 | −120 | 892 | 53,185 |

All twenty candidates ran through the same ordinary frontend, transformations, allocator and greedy scheduler. They passed comparison of 504 staged payload words, native SSA-to-tape dataflow checking and full protected-frame/Values replay at seeds 123 and 9241 under both headers. The source uniquely minimizes both issued arithmetic lanes and greedy cycles within this finite domain. The D7-first layouts no longer match any of the 32 original affine-packet-address rewrites. These finite placement results leave other representations and scheduling policies open.

## Independent compiler input and scheduling control

The independent source uses height 6, batch 64, seven rounds, two tables, and different field permutations at each depth. Its program has eight inter-gather address families and no D7 table. The four legal joint placements are shifts 0 through 3. The negative controls reject an incorrect frontend offset and a real SSA gather with its producer edges removed.

For each emitted program the cut retains the native address computation for one eight-lane parent→child group, all 15 setup VSTOREs and both sets of eight VLOADs. Its inputs are the five Boolean path vectors and the prepared vector payloads of the stages. Address constants, header accesses, arithmetic and memory issue slots are charged. The model emits `const_choice` as a LOAD and grants a distinct scratch range per value, preserving scalar aliases of vector lanes. RAW edges from the SSA remain on each gather. The two unchanged Machines execute every optimal schedule with independent path values covering all 8 parent rows and 32 child rows under each ABI. The live fields agree across placements.

| Shift | Whole greedy program | Optimal cut cycles | Proved bound |
| ---: | ---: | ---: | ---: |
| 0 | 233 | **17** | 17 |
| 1 | 234 | 22 | 22 |
| 2 | 234 | 21 | 21 |
| 3 | **232** | 21 | 21 |

Each cut used one worker, seed zero and a budget of 1.0 deterministic unit. All finished within 0.552 units. The exact optimality claims apply only to the cut with these fixed source operations and bindings. The complete program also contains the hashes, payload production and other groups. Here, selecting by the local optimum would miss a one-cycle whole-program improvement.

## Reproduce

Use the repository's native Python extension and dependencies. The full input is the ordinary greedy export from the stage1 graded 883 plan. The unshifted build must reproduce the pinned 883 tape digest. Each output directory is for generated test artifacts.

```sh
d=docs/research/native-joint-affine-placement
PYTHONPATH=. python "$d/full.py" "$ORDINARY_883_SSA" "$NEW_FULL_OUTPUT"
PYTHONPATH=. python "$d/reduced.py" "$NEW_REDUCED_OUTPUT"
```

The [full receipt](full.json) records all placements and program digests. The [reduced receipt](reduced.json) records complete-program replays and the exact model's issue counts, bounds and consumed deterministic time.
