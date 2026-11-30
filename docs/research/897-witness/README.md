# The 897-cycle kernel as a Stage 1 witness

The saved program is a feasible whole-kernel completion with **897 benchmark simulator cycles and 1,533 peak scratch words** out of 1,536. Its value is an upper bound on the minimum cycles of any family containing this program. The bound applies to the 16-round, batch-256, height-10 values-only benchmark. The frozen seven-word and local eight-word layouts both replay at 897. The historical SSA proofs checked the final values and memory outside the index array on both layouts. [Saved program](kernel.json.gz)

## Choices the compiler made

Start with the [902 emission plan](../../studies/stage1-portable-address-902-plan.json). The pilot adds a choice of address expression at each of 32 round-3 packet groups. Form `a` keeps the original address calculation, `b` uses three vector selects to prepare the base before the last path bit arrives, and `c` uses one vector select and arithmetic. The saved 897 realization uses `a` at groups 0 and 1 and `b` at groups 2 through 31. Rebuilding the base plan alone produces 902. The saved instruction stream below replays the pilot choices independently of the experimental compiler.

The pilot fixed groups 4–31 to `b` heuristically. The postprocessor left groups 0–3 open, giving 81 assignments. The compiler built one schedule per assignment. Two ran in 897 cycles (`aabb` and `abab`), 77 in 898, and two in 899. Both 897 rows used 1,533 words. Within those two observed winners, the total counts are exactly two `a`, thirty `b`, and zero `c`. Fixing groups 4–31 or imposing those counts on the global search would require a separate proof over all competitive schedules. The pinned micro model selected `cccc`, which the compiler realized at 898. [All 81 measured assignments](residual.csv)

## Bounds and Pareto coordinates

| Quantity | Value | Scope |
|---|---:|---|
| Witnessed upper bound on cycles | 897 | The whole scheduling problem and each family containing this completion |
| Lower bound on cycles for this engine assignment | 891 | 5,332 VALU operations require at least 889 issue cycles on six slots. The two standalone pause bundles remain exclusive. |
| Lower bound with the pooled arithmetic accounting | 890 | Holding 6,658.75 vector-equivalent operations and the two standalone pauses fixed, at most 7.5 equivalents issue per active cycle. |
| Observed frontier in (cycles, peak scratch) | (897, 1,533), (898, 1,461) | Exactly the 81 measured realizations in the CSV |

Thus a rescheduling family that keeps the saved engine counts and both standalone pauses has best cost between 891 and 897 inclusive, provided it includes this realization. Alternative emissions can change the workload. The global whole-kernel optimum has a verified upper bound of 897. The lower endpoints above do not establish a global lower bound for other emissions.

The 898-cycle control with 1,477 words discussed in the research note is a separate measured realization. The 1,461-word rows give a tighter witnessed scratch trade-off in this particular 81-row comparison. None of these comparisons proves which plans admit a faster schedule. To preserve every whole-kernel optimum when using 897 as a cutoff, bounds must cover every legal completion in their stated scope and exclude only families proved to require more than 897 cycles. A family with a lower bound of 897 can still tie.

## Replay

From a configured checkout with the project Python environment active, run:

```sh
witness_dir=$(mktemp -d)
gzip -dc docs/research/897-witness/kernel.json.gz > "$witness_dir/kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$witness_dir/kernel.json"
```

The decompressed SHA-256 is `d948b073fc60b05b97c3b83c506a56f6c4a26a84ce7f814b98c628b47e5bf471`. The capture is byte-for-byte the pilot's `best897.kernel.json`. The CSV transcribes the residual choices, simulator cycles, and scratch peaks from `residual-k4.enum.json` at study commit `4e394629`. The base-plan JSON matches the 902 plan above after parsing.
