# Two-bank lease for fused pointer fields

The folded direct-D5 tape uses tree offsets [39, 47) and [47, 55) for transient pointer fields. The only ordinary accesses to these words are the full raw VLOADs at folded source ticks 29 and 30. Each reads the original eight input words under both headers. The banked construction moves these ordinary VLOADs to ticks 49 and 50 and takes two separate backing snapshots during setup. Tree offsets [31, 39) overlap later ordinary fused packet reads and cannot serve as a bank under this contract.

The [lease verifier](bank_lease_proof.py) authenticates the inputs through the fused construction and derives both physical tapes. It uses conservative address sets and shared symbolic terms to compare ordinary loads and stores in their original relative order. The comparison checks each pointer and each word of a store's input. Ordinary reads either come from unchanged memory or read a verified initial bank word. The verifier gives matching reads a common symbol, so later equal terms imply equal operands for every input covered by the address analysis. It models stores committing after all reads in a bundle. Every extra memory operation must be a fixed header read, a bank snapshot, a capture, a reload of eight previously committed lanes, or the matching whole-bank restore.

Each header has 1,736 matching ordinary memory operations. The lease adds one header read, two snapshots, 256 scalar captures, 32 vector reloads and two vector restores. The last reloads are at ticks 1078 and 137. The verifier also moves the restore bundle to tick 1079 and repeats the symbolic checks, including confirmation that both banks are restored before the first final write to the protected Values array. The original banked construction first writes a final Values word at tick 1112. Ticks refer to the constructed physical tapes.

As negative controls, the verifier rejected tree offset 31 when the ordinary fused VLOAD at tick 40 overlapped the proposed lease. Swapping two captured lanes at ticks 94 and 95 left the resulting VLOAD's address range in bounds but changed its symbolic pointer. Both headers failed the ordinary memory comparison at tick 171.

The proof starts from the fixed 7- or 8-word header for this program and zero-initialized Indices. It treats initial Tree and Values words as arbitrary 32-bit inputs. It certifies these physical tapes and the checked restore move. A retimed tape must also preserve the alias and old-value constraints of its own schedule.

The two ordinary raw VLOADs could supply the snapshots if their scratch destinations and original consumers are renamed together and the raw vectors remain live until restoration. The baseline computes their physical pointers in scratch 634 (tree + 39) and scratch 681 (tree + 47). Those pointer versions can likewise be renamed and kept live. The checked construction uses independent snapshots and address setup. A construction that reuses the original loads needs its own scratch liveness check and lease proof.

## Reproduce

Use the native affine archive and direct producer receipt from the [fused layout study](fused_layout.md). Include the repository, producer and readout modules on the Python path.

```sh
study=docs/research/ssa-gather-fields
export PYTHONPATH=".:scripts/research:docs/research/native-lease:docs/research/d7-edge-readout:$study"
python "$study/bank_lease_proof.py" "$NATIVE_AFFINE_ARCHIVE" "$DIRECT_PRODUCER_RECEIPT"
```
