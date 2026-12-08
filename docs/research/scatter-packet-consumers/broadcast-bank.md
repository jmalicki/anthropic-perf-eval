# Lowering scalar broadcasts through an existing bank

The interleaved joint R9 tape contains 36 `vbroadcast` issues. Each reads a distinct reaching scalar definition. The producers are 17 literals, seven scalar XORs, six subtractions, four immediate address additions, one vector-load lane, and one addition. The store/reload form still needs each scalar value. [Joint R9 tape and replay](interleaved.md)

At 860 cycles the tape has 22 spare LOAD issues, 1,326 spare STORE issues, and a deficit of 640 pooled arithmetic lanes. Lowering one broadcast as eight scalar stores and one VLOAD saves eight arithmetic lanes. Even with free bank addresses and restoration, the LOAD budget allows at most 22 exchanges and leaves a deficit of at least 464 pooled lanes. Even with unlimited LOAD, removing all 36 broadcasts would still leave a deficit of 352 lanes. Scalar arithmetic remains at 10,464 issues against 10,320 available. In the fixed scalar and vector assignment the scalar resource floor stays at 872 cycles.

The isolated experiment reuses both scalar producers for the `−4` and `−8` coordinate corrections. At bundles 137 and 139, all eight addresses of the existing Tree+31 bank are in scratch and agree on both ABIs. The transform uses those registers directly. It adds no address operations, scalar producers, scratch words, backup loads, or restore stores. Existing original STORE versions make all eight words clean again. The original whole-bank raw restore issues at bundle 1701.

A conservative backwards word analysis retains all STORE data, all memory addresses and potential arithmetic faults. On each ABI, the only original reads that may see the changed bank are 12 dead VLOAD padding lanes. The eight staged stores per broadcast execute before its new VLOAD. The VLOAD writes the original broadcast destination. Both tapes pass the exact protected-frame check on both ABIs and full reference execution on four seeds per ABI.

| Physical tape | Raw cycles | Compacted cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Joint R9 | 1724 | 1144 | 10464 | 5222 | 1698 | 394 | 848 | 52240 |
| Two store/reload broadcasts | 1732 | 1152 | 10464 | 5220 | 1700 | 410 | 848 | 52224 |

The two variants each use 1,536 scratch words. The bank writes take four STORE bundles per broadcast, so stand-alone triples of producer, bank writes, and reload add local latency. The measured whole-bundle compaction retains all eight extra cycles. For a fresh bank with an existing base but without offset addresses, seven one-time address producers must also be charged. If those additions use ALU, the pooled reduction becomes eight lanes per lowered broadcast minus seven setup lanes. A bank without an existing covering restore also needs to retain or recover the prior memory words. The [earlier native solver experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/372) charged seven scalar additions and one literal for a shared bank. Its forced small control rose from 50 to 57 cycles. The forced full control finished with no incumbent at its reported deterministic budgets.

Generate the joint physical tape with `interleaved.py --write-joint` and use the same `PYTHONPATH` as the interleaved study.

```sh
python docs/research/scatter-packet-consumers/broadcast_bank.py PATH_TO_JOINT_TAPE_GZ
```

[Exact replay and address receipts](broadcast-bank.jsonl)
