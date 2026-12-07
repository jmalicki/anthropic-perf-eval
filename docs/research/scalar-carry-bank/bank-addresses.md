# Address producers for the four-field packet bank

The best replayed banked schedule uses 911 cycles. The four-field control with address CSE and zero bank sites uses 906. Reusing existing addresses removes issued work from the banked graph, and the additional scratch constraints can change its schedule. [Four-field source and lease proof](full-footprints.md) · [Full receipts](bank-addresses.json)

## Address choices in the compiler

The scalar form builds an eight-lane vector for each fixed window. The pass already caches each reload bank and each common sink across sites. The one-bank graph still has 16 scalar lane producers after ordinary address CSE, which runs after bank lowering. A scalar assembled into a VSELECT arm carries a contiguous scratch constraint. The ordinary pass leaves those lanes in place.

The lane-zero form emits a new window start directly into lane zero for a nonzero offset. The header value remains separate for offset zero. In the one-bank input this changes the SSA spelling while producing the same physical tape.

The reuse form finds a dominating scalar address with the exact header origin and word offset of each lane. It claims only scalars outside existing scratch groups, each at most once, and places them with the newly formed lanes in a contiguous assembly. The new readers use the original SSA values. Bank and sink selection, store order, memory dependencies and restoration use the existing pass. Native allocation accounts for the longer live ranges and the new placement requirements.

The translated-sink form adds the uniform offset difference to an earlier bank vector from the same header base. At each lane the result equals the scalar sink address under 32-bit arithmetic. If the sink is needed earlier than the bank, the pass uses scalar construction. The one-bank input already supplies the scalar step. Its broadcast and one eight-lane add replace eight sink adds, increasing pooled arithmetic by eight lanes. Native scheduling can place the vector add on the available engine.

## Physical comparisons

The full builds use the normal four-field emission plan and the same bank placement policy for each compared pair. Each replay checks typed SSA-to-physical correspondence and reference Values on `frozen7` and `local8`, with seeds 123 and 9241. The final-image comparison checks every word against the zero-bank control on the same inputs. The graded source changes 384 tree words. Header and extra workspace stay unchanged across the replays. Each pooled arithmetic lane count is ALU issues plus eight times VALU issues.

| Sites | Address CSE | Scalar cycles / lanes | Lane-zero cycles / lanes | Reuse cycles / lanes | Translated sink cycles / lanes |
| ---: | --- | ---: | ---: | ---: | ---: |
| 0 | Off | 910 / 53,916 |  |  |  |
| 0 | On | 906 / 53,898 |  |  |  |
| 1 | Off | 911 / 53,924 | 911 / 53,924 | 944 / 53,923 | 911 / 53,932 |
| 1 | On | 941 / 53,906 | 941 / 53,906 | 941 / 53,905 | 941 / 53,914 |
| 4 | Off | 950 / 53,953 | 953 / 53,948 | 956 / 53,941 | 954 / 53,956 |
| 4 | On | 969 / 53,930 |  | 973 / 53,923 |  |

At one site, reuse eliminates the sink lane-zero add by sharing a scalar already used for input address formation. At four sites, seven earlier input-address scalars occupy lanes in eight address vectors. The four-site graph without address CSE issues twelve fewer pooled arithmetic lanes and two fewer FLOW instructions overall. LOAD and STORE counts stay at 1,755 and 243, and peak live scratch rises from 1,425 to 1,429 words.

## Native scheduling

Each definite one-bank graph gets the same requested deterministic time and retains its native encoding and scheduling choices. The three runs are separate graph solves. The bounds are CP-SAT's best objective bounds for the corresponding complete graphs.

| Address form | Checked cycles | CP-SAT bound | Consumed deterministic units |
| --- | ---: | ---: | ---: |
| Scalar | 911 | 899 | 2.100 |
| Reuse | 944 | 899 | 2.092 |
| Translated sink | 911 | 899 | 2.101 |

The two-sided arithmetic certificate proves a stronger 903-cycle lower bound on each model. Both cases require 54,132 lane slots for scalar, 54,131 for reuse, and 54,138 for translated sink. A 902-cycle schedule has 54,120 slots. The scalar model digest matches the original #855 one-bank export. [Source-bound certificates](bank-addresses.json)

## Reproduction

Build the native extension with CP-SAT. From the checkout root, set `NATIVE` to its directory, `OUT` to a fresh output directory and `PYTHONPATH="$NATIVE:packages/cpsat_lab:."`. Use a separate process for each native export and replay, and the repository's S slot for each solver run.

```sh
study=docs/research/scalar-carry-bank
python "$study/full.py" "$OUT/control" --four --limit 0
for form in scalar lane-zero reuse translated-sink; do
  python "$study/full.py" "$OUT/$form" --four --limit 1 --reload-banks 1 --bank-address-form "$form"
  python "$study/address_inventory.py" "$OUT/$form/ssa.json" --reference "$OUT/control/kernel.json"
done

for form in scalar reuse translated-sink; do
  python "$study/full.py" "$OUT/export-$form" --four --limit 1 --reload-banks 1 --bank-address-form "$form" --stage export
  python scripts/build_slot.py run --slot S --who bank-address --minutes 6 --purpose 'Schedule a native address form' -- \
    env PYTHONPATH="$PYTHONPATH:$study" python -c \
    'import sys; from pathlib import Path; from portfolio import solve; solve(Path(sys.argv[1]), 2, Path(sys.argv[2]))' \
    "$OUT/export-$form" "$OUT/solved-$form"
  python "$study/full.py" "$OUT/solved-$form" --four --limit 1 --reload-banks 1 --bank-address-form "$form" --stage replay
done
```

Pass `--address-cse` to repeat the CSE column. For four sites, use `--limit 4` and the default reload-bank count.

To regenerate an arithmetic certificate directly from a native export, run the two-sided case analysis without another solve.

```sh
PYTHONPATH="$PYTHONPATH:docs/research/ssa-gather-fields" python -c \
  'import json, sys; from pathlib import Path; from consumer_split import derive; print(json.dumps(derive(Path(sys.argv[1]).read_bytes())[1], indent=2))' \
  "$OUT/export-reuse/model.pb"
```
