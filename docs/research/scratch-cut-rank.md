# Scratch-lifetime ranks from nested minimum cuts

`python -m scripts.research.scratch_cut_rank` generates an operation priority for a strict SSA dependence DAG. It chooses predecessor-closed prefixes that minimize live words at selected anchor checkpoints. Supply any complete topological rank for tie-breaking, plus explicit anchor IDs or a stride to sample the rank. The output is a JSON array of every operation ID exactly once. It carries no issue cycles or scratch addresses.

## Model

The modeled state at a prefix boundary charges a value's width once when a definition is in the prefix and a definition or use is in the suffix. A live-in also counts as defined at entry. A live-out has a use after the program. A group of eight lanes is charged as one eight-word value from its first definition until its last definition or use. A single definition with no later use occupies no boundary under this model.

Each operation is a node. Every precedence edge from producer to consumer becomes an infinite-capacity edge from consumer to producer, so the source-side operations are a legal prefix. Pinning anchors to each side selects a checkpoint. A two-node gate per value connects all of its definitions to the gate's input and its definitions and uses to the gate's output. A live-in connects the source to the input. A live-out connects the output to the sink. Cutting the arc between the gate nodes costs the width. All infinite arcs use a finite capacity greater than the sum of all widths, so any feasible cut avoids violating them.

At each checkpoint, residual reachability selects the inclusion-minimal minimum-cut source side. These canonical sides are nested as source pins increase and sink pins decrease. For an earlier cut and a later cut, their intersection satisfies the earlier pins and their union satisfies the later pins. Cut submodularity and optimality imply the intersection is also an earlier optimum. Inclusion minimality then places the earlier side inside the later side. Emit the operations added by each cut in their original ranked order, then append the remaining operations in that order. This preserves every strict precedence edge and all anchor ordering. The tool verifies closure, nesting and the final rank.

Each checkpoint is exact for its live-word objective. The report also scans all prefixes in the original and returned ranks to measure peak modeled words, including between checkpoints. The chosen cuts do not minimize that peak globally. Physical allocation additionally depends on issue overlap, allocation constraints, scratch reuse, encoding-specific operands and temporary values.

## Inputs and outputs

```sh
uv run python -m scripts.research.scratch_cut_rank graph.json \
  --initial-rank initial.json --anchors anchors.json --anchor-step 8 \
  --output priority.json --report cuts.json
```

An explicit input graph has integer operation IDs as keys in `predecessors`, and one `values` row per weighted value. The graph's caller supplies all precedence edges, including RAW and memory order.

```json
{
  "predecessors": {"20": [], "5": [20], "30": [20]},
  "values": [{"width": 8, "defs": [20], "uses": [5, 30]}]
}
```

`initial.json` could contain `[20, 30, 5]`. Without it, operation ID orders simultaneously ready nodes. The tool sorts the anchor file by the initial rank. With `--anchor-stride 8`, it instead uses the operations at indices 4, 12, 20 and so on. `--anchor-step` takes every nth internal anchor split. Values can include Boolean `live_in` and `live_out` flags. An empty anchor sequence or a step with no internal split returns the starting rank.

The native adapter accepts placed or unplaced JSON containing `ssa_ops` and `vector_group_lanes`. It uses explicit dependence IDs, memory edges, conditional select dependencies, and the RAW edges implied by typed operands, disjoint lane groups and declared subprogram boundaries. Each exported dependency is strict in the priority even if the native scheduler can co-issue its endpoints. The adapter includes reads from `auxiliary_uses` when exported. A placed export often lacks that field, in which case the report marks auxiliary liveness as unavailable. The report counts values with missing placement data. The model uses typed widths and ignores physical addresses. The adapter rejects overlapping or nested lane aliases, mixed whole-vector and lane definitions of a group, unsupported control flow, standalone `keep_live`, and reads without a known definition or live-in. The native scheduler remains responsible for physical aliases, allocation, encoding-specific liveness and frame validation.

## Experimental native evidence

A direct-leaf packet experiment had 13,606 operations and reported 4,147 peak live words in its relaxed-scratch failed dump. The experimental rank was produced in two passes. First, use a reverse-priority packet anchor rank, the packet births and their readers, and an anchor step of 24. Second, start from that result and sample the rank every eight positions from offset four, with an anchor step of 14. The prototype counted some values using placement metadata that omitted typed unplaced registers.

Using that prototype priority in a separate experimental native scheduler gave the following allocated tapes. The window was a scheduler lookahead setting and is independent of the min-cut checkpoint spacing. All four builds passed symbolic dataflow, both-layout sampled replay, frozen correctness and the frozen frame. They missed the historical speed thresholds in the strict grader. The modeled peak of the prototype priority is 1,465 words when evaluated with typed widths.

| Native priority window | Executed cycles | Allocated peak scratch words |
|---|---:|---:|
| 8 | 6,810 | 1,466 |
| 40 | 4,707 | 1,474 |
| 128 | 3,208 | 1,498 |
| 256 | 2,453 | 1,530 |

The reusable tool repeated those two anchor-selection strategies on the same raw dump, counting declared scalar and vector widths even when a placement record was absent. It found 85 first-pass cuts and 121 second-pass cuts. The modeled peak fell from 2,044 to 1,584 to 1,545 words. The resulting native rank produced two further allocations in the same experimental scheduler. Windows 8, 128 and 512 exceeded the 1,536-word budget at 1,546, 1,578 and 1,538 words respectively. The two below-budget tapes passed symbolic dataflow, both-layout replay, frozen correctness and the frozen frame. They also missed the historical speed thresholds.

| Typed priority window | Executed cycles | Allocated peak scratch words |
|---|---:|---:|
| 40 | 4,649 | 1,530 |
| 256 | 2,431 | 1,522 |

The typed priority JSON SHA-256 is `761e42f103185f65119bb08d898381101899fd49517a43de87a8a0b814705be3`.

The failed input dump SHA-256 is `9b145a7d6a22b18cafd40f96019721ad73aadd07f43f720c43355ffb51e2e3f7` and the prototype priority JSON SHA-256 is `1cb87c9feeaf2b55c778609e884ec0dd583546a52547409d66386d09590db09a`. The exhaustive tests enumerate every respecting subset of a small graph for all 64 four-operation edge sets, checking both the exact minimum and the canonical nesting.
