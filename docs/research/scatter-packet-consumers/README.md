# Shared predicate stores for two packet selections

The seven-field tree record contains left, right, root, P00, P01, P10 and P11. The consumer keeps eight loaded records in scratch. For high predicate h it chooses one of eight real bank addresses or the corresponding private dummy address per lane. It stores the default child to the real bank, conditionally overwrites with the other child, and vector-loads eight children. The next selection writes P00 unconditionally and then P10, P01 and P11 under h, l and their conjunction. The final reload supplies the eight actual next gather pointers. The two selections share the vector of addresses conditioned on h. Each group issues three vector selects, 48 scalar stores and two vector loads.

| Physical tape | Cycles | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|---:|
| Original | 883 | 10471 | 5273 | 1655 | 95 | 861 |
| Seven fields, four-word D7, serialized | 1846 | 10599 | 5210 | 1728 | 1698 | 878 |
| Same tape, compacted bundles | 1388 | 10599 | 5210 | 1728 | 1698 | 878 |
| Earlier seven-field producer, four-field copy and select | 1720 | 11935 | 5375 | 1713 | 151 | 1154 |
| Same earlier producer, shared predicate stores | 2301 | 10791 | 5375 | 1780 | 1689 | 1106 |

The first construction removes 376 scalar-equivalent arithmetic lanes relative to the original. Its 10599 scalar ALU instructions require at least 884 cycles at twelve per tick with fixed engines. Compaction preserves each input bundle and respects possible memory aliases under both supported headers, scratch versions and issue limits. It leaves the ordinary 883-cycle tape at 883. The last two rows compare on the earlier width-three D7 layout with a slower producer.

The four-word construction reuses the producer’s restore-backed bank at Tree[159,175), with different addresses for every real and dummy lane. The producer restores both packs from their actual entry values. No D5 record is reread. Lowering colors 7201 virtual scratch words into 1536 physical words and checks 148282 versioned read lanes. All three issue streams include their setup and restoration.

The low predicate becomes available two to seven cycles before the first dependent D7 load across the 32 original groups. For this shared full-vector reload, computing low-conditioned addresses, issuing sixteen scalar stores at two per cycle, reloading and consuming the result requires at least eleven cycles after the predicate issues. Those old deadlines therefore require retiming or a different lowering.

## Replay

From the repository root, run the standalone physical replay using the checked-in compressed zero-reread tape.

```sh
PYTHONPATH=. python docs/research/scatter-packet-consumers/replay.py
```

The checker binds decompressed input bytes to their SHA-256, reconstructs the compacted tape and independently checks protected header/tree provenance for arbitrary tree and Value words with initial indices zero. It compares all output Values against the reference on four seeds on each of the two Machines. These concrete output comparisons cover eight complete executions per tape. The JSON lines in replay.jsonl record the resulting digests, counts and cycles. To export the compact schedule, pass --write-compacted with a new path.

To reconstruct from the archived ordinary source, set PYTHONPATH to the repository root, docs/research/{ssa-gather-fields,native-lease,d7-edge-readout} (each as a separate entry), and scripts/research. Run full.py with the directory containing native.kernel.json and native.ssa.json. The inputs and producer are shared with the seven-field staging study. full.jsonl records the source-to-physical scratch verification. control.py takes the same input and reconstructs the earlier width-three D7 comparison in control.jsonl.
