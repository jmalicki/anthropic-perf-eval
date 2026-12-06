# Throughput of independent record continuations

Four eight-query groups can use paired wide stores to finish a banked continuation in **71 cycles**, while the scalar bank needs **at least 72**. This comparison pays for the bank addresses and all continuation loads. Direct register transpose remains the fastest available route. The open portfolios prove **33, 44, and 55 cycles** for two, three, and four groups, respectively.

Each group has its own input records, permuted targets, bank homes, and sink ranges. The retimer schedules all groups on a single machine with shared issue capacity and at most 1,269 allocated scratch words. The groups read their first and second selector bits from the real packet payload and continue through the selected eight-word target load. The scalar bank orders its four stores using the earlier bit first. On the transposed fixture it emits the same graph as the explicit `bank-first` control.

## Four-group bank crossover

The input-image setup places 40 immutable relative-offset words in a disjoint read-only region. A scalar or paired family activates only its own table. It pays two or three scalar LOADs of table pointers and the corresponding two or three VLOADs. Each banked group also pays one scalar LOAD of its own base, one VBROADCAST, and two or three VALU adds to form its address columns. All five alternatives see the same input image. The register alternatives never read the table.

| Forced cover | LOAD | VALU | ALU | FLOW | STORE | Cycles | Proved bound |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Scalar bank | 80 | 24 | 64 | 44 | 128 | 76 | 72 |
| Paired bank | 82 | 28 | 64 | 44 | 96 | 71 | 69 |
| Two scalar banks and two paired banks | 86 | 26 | 64 | 44 | 112 | 74 | 64 |
| Open, independently choosing each group | 68 | 12 | 192 | 44 | 0 | 55 | 55 |

The matched forced covers use the same three list-scheduling priorities and 50 seeded perturbations, followed by one CP-SAT worker configured for two deterministic units. The paired 71-cycle schedule comes from candidate 49 of the seeded priorities. CP-SAT kept both bank incumbents. Tested budgets exclude no alternative from the declared portfolio. The reported bounds apply to these fixed graphs and schedules, including same-cycle store ordering with deterministic within-bundle order.

For the scalar graph, the per-operation head and tail proof requires all 128 STOREs to issue during ticks 3 through 65 at horizon 71. That interval can issue 126 STOREs. A separate decision run therefore refutes the scalar arm at 71, and accepts and replays the paired arm at 71. The paired optimum remains in [69, 71]. Without adding resource-window rows, the same two-unit solver runs keep identical incumbent tapes but report bounds of 64 and 48 on the scalar and paired arms. The windows expose the bottleneck caused by the continuation dependencies. They also raise the two-unit open-arm bound from 44 to 55.

## Other setup and routing controls

| Groups | Prior scalar-select route, exact | Hybrid register route, exact | Direct register transpose and open, exact |
| --- | ---: | ---: | ---: |
| 2 | 72 | 61 | 33 |
| 3 | 104 | 86 | 44 |
| 4 | 136 | 111 | 55 |

These optima stay the same under three other address setups. Per-group scalar literals pay the entire table again per group, producing 87/70 scalar versus 99/84 paired at four groups. A shared table formed by scalar literals pays its 16 or 24 column words once per selected family, producing 82/75 versus 83/70. Supplying the exact addresses in scratch yields 72/70 versus 71/69. These rows use 0.35 deterministic units and their paired and scalar optimality intervals overlap except where noted above. The input-image layout is the paid crossover in this study.

The open solver admits mixed routes. It orders route labels across interchangeable, disjoint groups while retaining each multiset. An independent checker enumerates all 15, 35, or 70 such multisets for each setup, rebuilds their full issue graphs, and computes a lower bound from per-engine windows. Its lowest bounds agree with the register witnesses. Mixed policies that can still attain the smallest certified bound are listed in the receipt.

Every returned tape was replayed using 28 row/bit cases, three seeds and both machine ABIs, for 168 runs per tape. The checker compares parent and child vectors, exact pointers and the entire final memory, including discarded-store sinks, and validates that all input and bank footprints are disjoint across the groups. The checked-in receipts record each tape's digest without saving duplicate tapes.

## Reproduction

Use Python OR-Tools 9.15.6755 and the repository's solver slot. A fixed-horizon success establishes feasibility for that horizon. The decision solver's raw OPTIMAL status does not give a makespan lower bound. The comparison allows numerical differences of up to \(10^{-6}\) in the deterministic work counter and checks all schedules by digest.

```sh
study=docs/research/record-continuation-choice
out=$(mktemp -d)
export PYTHONHASHSEED=0
PYTHONPATH=. python "$study/multi.py" --budget .35 > "$out/multi-complete.jsonl"
PYTHONPATH=. python "$study/multi.py" --portfolio-floor > "$out/multi-portfolio.jsonl"
PYTHONPATH=. python "$study/multi.py" --groups 4 --setup image --budget 2 --hint-trials 50 \
  --cover bank --cover paired-bank --cover mixed --cover open > "$out/multi-paid.jsonl"
PYTHONPATH=. python "$study/multi.py" --groups 4 --setup image --budget 4 --hint-trials 50 \
  --limit 71 --cover bank --cover paired-bank > "$out/multi-decision.jsonl"
PYTHONPATH=. python "$study/multi.py" --groups 4 --setup image --budget 2 --hint-trials 50 --bounds path \
  --cover bank --cover paired-bank --cover mixed --cover open > "$out/multi-paid-path.jsonl"
python - "$study" "$out" <<'PY'
from pathlib import Path
import json
import sys

source, output = map(Path, sys.argv[1:])
for path in sorted(output.glob("multi-*.jsonl")):
    expected = (source / path.name).read_text().splitlines()
    actual = path.read_text().splitlines()
    for old, new in zip(expected, actual, strict=True):
        a, b = json.loads(old), json.loads(new)
        assert abs(a.pop("deterministic", 0) - b.pop("deterministic", 0)) <= 1e-6, path
        assert a == b, (path, a, b)
PY
```
