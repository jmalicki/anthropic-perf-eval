# A stored D9 prefix in the native two-hop packet

Storing the raw D9 prefix in each D7 record removes the 160 rank-carry FMAs from the full-depth two-hop program. The all-bank variant lowers the arithmetic floor from 892 to 873 cycles. The best of the three matched reserve-policy schedules takes 922 cycles, compared with 898 for the carried rank. The stored prefix remains opt-in. [Carried-rank control](full-two-hop-native.md)

## Layout and transfer

A D7 node at ordinary level ordinal `j` determines the absolute right-right D9 window `F + 507 + 4j`, where `F` is the runtime tree base. The next two path bits subtract `2b7 + b8`, exactly as in the carried-rank suffix. D9 and D10 keep their native raw VLOADs and WindowFlow behavior.

The 504 folded data words plus 128 distinct prefixes require 632 live cells. Each 84-word tile holds one D3 record, four D5 records and sixteen D7 records. D5 starts are at displacements ±12 and ±32 from the D3 start. The next hop uses displacements ±4 and ±8. Children occupy VLOAD lanes 6 and 7, the parent uses lane 4, and the D7 prefix uses lane 5. The producer reuses sixteen tile-relative scalar literals to form the absolute prefixes.

Two tiles borrow tree words `[7, 175)` and six tiles use Input `[0, 504)`. D3 and its second visit choose the split base through four precomputed biases and the existing three-select shape, followed by the final low-bit FMA. The borrowed tree words use 21 already-loaded original vectors. The compiler checks their observers and emits exact restores after the last D3 table visit. Leading D7 overreads can touch up to four tree-tail words at the Input boundary, and the final D7 VLOAD ends before Input word 504.

The final Values block `[504, 512)` in Input coordinates can transfer a prefix vector. Eight scalar STOREs capture field 5 as soon as the D7 VLOADs produce it, and an early VLOAD packs the prefixes for R9. Final output stores cover the bank. Groups can instead copy the prefix fields directly into a packed scratch vector. The prefix and both child fields cannot all survive the original stride-two overlap. The transfer is scheduled before the prefix field is clobbered, independently of the later R7/R8 predicates.

For the original carried-rank clocks, an optimistic single-bank capacity model admits eight groups. It applies each D7 load release, each R9 address deadline, the two physical STORE and LOAD ports, and nonoverlap of bank transactions. It grants the new table and scratch ownership. The measured mixed arm uses the nine candidates from a looser independent reload matching screen, then reschedules the entire program.

## Native measurements

| Transfer | Cycles | Arithmetic lanes | Arithmetic floor | LOAD | FLOW | STORE | Peak scratch |
|---|---:|---:|---:|---:|---:|---:|---:|
| Carried-rank control | 898 | 53,514 | 892 | 1,657 | 845 | 95 | 1,307 |
| Stored prefix, direct copies | 922 | 52,613 | 877 | 1,670 | 847 | 137 | 1,307 |
| Stored prefix, nine banked groups | 972 | 52,548 | 876 | 1,688 | 847 | 209 | 1,295 |
| Stored prefix, all banked | 978 | 52,364 | 873 | 1,707 | 851 | 393 | 1,390 |

All three stored-prefix runs use the 883 reserve plan's greedy policy and pass the strict vendored grader, both-header sample and frame checks, and machine-to-SSA proof. The split R3/R14 biases are emitted directly. The old affine-site transform IDs therefore differ. The full R14 visit has the same 96 vector selects, 32 address FMAs and 256 VLOADs as the carried-rank control. R15 retains 64 demanded packet selects.

The direct copy pays one scalar operation per item. The bank saves those transfers in arithmetic and adds a serial memory route. The tested reserve policy gains arithmetic headroom in both arms while taking more cycles than the carried-rank schedule.

## Reproduce

```sh
run=$(mktemp -d)
uv run --locked python scripts/build_slot.py run --slot any-build --who stored-d9-prefix \
  --purpose 'Build and check the stored D9 prefix profiles' --minutes 6 -- sh -ec '
    ./scripts/build_scheduler_rs.sh --release
    uv run --locked python -m scripts.research.stored_d9_prefix_native --out "$1/tapes"
    for profile in bank copy mixed; do
      sh scripts/check_upstream.sh --strict --kernel "$1/tapes/$profile.kernel.json"
    done
  ' _ "$run"
```
