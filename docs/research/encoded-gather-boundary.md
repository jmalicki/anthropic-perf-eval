# Choosing the running hash and gathered node representation

A raw gathered node requires the true running value. An adjusted node requires the lazy value. `GatherNodeForm` carries that requirement at the hash/lookup join. When the selected node is `n XOR K`, the lazy value `h XOR K` yields exactly the required next input `h XOR n`. The existing traversal branch keeps its original polarity. The matcher selects a whole heap level with actual raw gather consumers, independent of a particular round or VReg ID.

The ordinary build uses raw nodes. `--encoded-gather-depth D` materializes an adjusted table in already-read values storage. Typed loads at this depth consume adjusted nodes; final output stores overwrite the temporary table. Table setup is ordered immediately before its first visit, allowing earlier banks to borrow Values until the covering writes. `--encoded-gather-in-place` instead changes that tree level temporarily, uses the original physical addresses and restores the exact initial words after the traversal by applying the same XOR again. Cached or packetized lookups keep their existing prepared records. These choices require a complete, vector-aligned nonroot level and ordinary nonpartitioned traversal. The consumed-values backing must fit the batch.

The physical lease proof tracks checked integer coefficients for the tree, index and value bases. In particular, `(tree+i) + (values-tree)` retains the exact value-array origin. Distinct bases are independent symbols. The bound produces an array footprint only when the final expression has coefficient one for exactly one array and the entire access fits its extent. The temporal verifier recognizes a contiguous copied band by checking **every possible word** for the same source displacement and XOR mask at the program point. Missing, mispositioned and overwritten entries keep the ordinary per-word memory semantics.

## Graded benchmark

The 895 contract, all 32 recorded packet address forms and the other selected options were preserved. The address-form destination registers were rediscovered on each new graph. The compiler materialized all three choices and the comparison retained the best simulator result. Structural discovery uses native unplaced SSA and its vector aliases. Only the separately rebuilt physical kernel is scored.

| Backing | Cycles | Peak live words | Loads | Stores | ALU | VALU | FLOW | Packet banks |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Raw tree | 895 | 1,533 | 1,684 | 1,087 | 10,614 | 5,332 | 846 | 32 |
| Adjusted values | refused | 1,813 | — | — | — | — | — | 32 requested |
| Adjusted tree, restored | 1,039 | 1,509 | 1,760 | 1,151 | 7,470 | 5,757 | 866 | 32 |

The first alternate address cover returned by the provider solver ran at 900 cycles with raw nodes and 1,037 with a restored tree. Its consumed-values schedule required 1,797 words. Both restored-tree forks proved the protected frame on both layouts. The raw and restored-tree choices passed physical replay and both reference simulators. The restored tree also passed strict upstream and temporal equivalence against the graded 895 under both memory layouts, including every modified tree word in its protected frame. A diagnostic values table with 12 conditional packet banks ran at 1,094 and 1,510 peak words. Moving tree preparation to the prologue and restoration immediately after the last visit ran at 1,167. The retained tree placement preserves all banks and uses fewer cycles. These comparisons do not establish a best schedule at any given issue count.

At depth 8 this program previously corrected the running value across 256 lanes. Independently preparing the complete adjusted band also requires 256 lane XORs, 32 vector loads and 32 vector stores in the emitted constructor. Restoring the tree costs another 256 lane XORs, 32 vector loads and 32 vector stores. The before/after total for actual ALU + 8×VALU work is 53,270 versus 53,526; the latter also pays the temporal memory ordering costs. Pairing with a different record producer can change this arithmetic if the d8 payload is already adjusted and the producer's existing setup and memory frame cover that use.

## Reproduce

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.verify_address_execution_contracts --out artifacts/address-contracts
uv run python -m scripts.emission_encoded_gather_choices \
  --plan docs/studies/stage1-portable-address-902-plan.json \
  --address-seed artifacts/address-contracts/graded.ssa.json --depth 8 --out artifacts/encoded-gather
uv run python -m scripts.emission_structure refine --budget 0 --provider-budget 1 --encoded-gather-budget 2 \
  --seed-plan artifacts/encoded-gather/winner-plan.json --encoded-gather-choice 8 \
  --trace artifacts/encoded-gather/refine-trace.json --out artifacts/encoded-gather/refined-plan.json
sh scripts/check_upstream.sh --strict --kernel artifacts/encoded-gather/tree.kernel.json
uv run python -m verification.ssa_equivalence --temporal-memory --values-only \
  artifacts/address-contracts/graded.ssa.json artifacts/encoded-gather/tree.ssa.json
uv run pytest -q tests/test_encoded_gather.py tests/test_ssa_equivalence.py
```

The standard Stage 1 refinement CLI exposes this family as `--encoded-gather-choice DEPTH`. Its CP-SAT cover model binds the compiler's nonpacket gather consumers to emitted gather regions using round and group. Each whole-level alternative supplies their mixed hash inputs and the original tree frame. It charges each native vector load, XOR and store in the eager constructor once per chunk. A restored-tree cover additionally pays the restoration loop once. In the raw graph it charges a private correction only when it finds a vector XOR with the stage-five constant in that consumer region. It relaxes common body work, scalar address construction, occupancy and memory ordering. The resulting count objectives rank these constructors. A changed constructor or fusion needs its own projection.

On the graded seed, the matcher found 32 distinct consumers and 32 raw correction ops. CP-SAT scored the first nonseed cover, consumed values, at 16 pooled issue cycles for the represented work. With the default one-cover budget it left the restored tree pending when the values schedule exceeded scratch. At budget two it scored the restored-tree cover at 32 and materialized it. Both figures use only the modeled work. The physical results appear in the table.

Refinement reopens the model on every verified address cover within its address-provider budget, including slower raw parents. It rematches address forms and requires both physical replay and temporal frame equality on both layouts before accepting a changed representation. The incumbent wins cycle ties. The trace records model statuses, pending covers and per-parent scratch failures. [Recorded comparison](../studies/encoded-gather-895.json)
