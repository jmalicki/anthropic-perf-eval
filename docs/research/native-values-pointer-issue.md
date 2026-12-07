# Native Values pointer issue on the 891 plan

The `pointer-increments` transform can lower the first eligible scalar Values addresses
to FLOW `add_imm` with `--pointer-immediate-limit COUNT`. The transform matches a
scalar `base + offset` used as the address of a Values vector load or store, with a
known positive offset divisible by 8. FLOW adds that same offset modulo 2^32 and
keeps the original destination. It removes that add's dependency on a materialized
constant or a chain of previous addresses. The scheduler can move other loads and
FLOW operations in response, so the total issued LOAD and FLOW counts can change
by more than the selected addresses alone.

Separately, `--retain-index-header-lane` lets `header-read` use the existing header
vector lane for late index store addresses. The vector load and the scalar load it
replaces precede the first memory write. Lane 5 is the same index pointer on both
supported header layouts. Keeping that lane can extend the header vector's scratch
lifetime. Both options are off by default. Stage 1 refine keeps explicit
settings in the saved plan, and the generator reads them back on rebuild.

## Reconciled 16-round comparison

The compiler at `04c3a4fc39f059285cc46a80d3a5c243b9054939` authenticates the
scalar offset across all its encodings before replacing the add. The increment
chain also needs a certified step already defined before the rewritten add.
The Indices-only policy authenticates the header address and scalar readers.
It keeps the existing policy for late Values readers. The broad
`header-load-forward` transform remains available separately.

| Immediate limit | Retain index lane | Cycles | Arithmetic lanes | LOAD | FLOW | Peak scratch |
|---:|:---:|---:|---:|---:|---:|---:|
| 0 | No | 891 | 53,113 | 1,662 | 860 | 1,499 |
| 2 | No | 891 | 53,111 | 1,662 | 859 | 1,475 |
| 4 | No | 891 | 53,109 | 1,664 | 859 | 1,472 |
| 8 | No | 892 | 53,105 | 1,668 | 859 | 1,496 |
| 16 | No | 891 | 53,097 | 1,670 | 865 | 1,499 |
| 0 | Yes | 891 | 53,113 | 1,661 | 860 | 1,499 |
| 4 | Yes | 891 | 53,109 | 1,663 | 859 | 1,440 |

All seven builds passed native dataflow and sampled simulation on both layouts.
The control reproduced the historical digest below. The four-site composition
uses 59 fewer peak words, with digest
`344aba771bb1da2ae8f4b7d37a07c56a7ce357df9057b1e63edc7f38ac89fd71`.
The control, two- and four-site immediate cases, Index-only case and composition
passed the strict vendored grader and frame-preserving replay on both layouts.
Temporal SSA proved the four changed schedules preserved final memory on both
layouts. Nineteen focused Rust tests and 80 Python tests passed.
A separate Stage 1 `refine --budget 0` run preserved both fields at the plan
root and in `build_options`. Its own address defaults gave a 897-cycle tape.
Repeating refinement from the saved plan reproduced instruction digest
`c317e778dcdfb5d93d33c45cce9b2e1314b2e966e3587511a303cf28ebd07673`.

## Historical pinned 16-round comparison

Measured at compiler commit `520b3cfd1a223f6b53d2358fb0a7686cdf8ec580`.
All rows use the benchmark's graded contract and the exact emission, address
encoding and greedy policy in
[`stage1-graded-891-plan.json`](../studies/stage1-graded-891-plan.json).
Cycles are simulator cycles. Arithmetic lanes count one per ALU slot and eight
per VALU slot. Physical scratch is the reported peak in words.

| Immediate limit | Retain index lane | Cycles | Arithmetic lanes | LOAD | FLOW | Peak scratch |
|---:|:---:|---:|---:|---:|---:|---:|
| 0 | No | 891 | 53,113 | 1,662 | 860 | 1,499 |
| 2 | No | 891 | 53,111 | 1,665 | 859 | 1,504 |
| 4 | No | 891 | 53,109 | 1,667 | 859 | 1,464 |
| 8 | No | 933 | 53,105 | 1,670 | 859 | 1,419 |
| 16 | No | 933 | 53,097 | 1,671 | 865 | 1,426 |
| 0 | Yes | 891 | 53,113 | 1,661 | 860 | 1,499 |
| 4 | Yes | 891 | 53,109 | 1,666 | 859 | 1,496 |

The four-site build freed 35 peak scratch words at 891 cycles. The first and last
initial Values loads issued at cycles 1 and 59, compared with cycles 2 and 66 in
the control. Retaining the index lane at the same site limit saved another LOAD
and used 32 more peak scratch words. The two larger immediate limits both cost 42
cycles.

Every row passed symbolic kernel-to-SSA replay and sampled simulation on both
header layouts. The control, four-site build, index-only build and combination
also passed frozen correctness and all eight strict speed checks at 891 cycles.
The separate frozen frame check held for all four. Temporal SSA equivalence
against the control proved the outputs and memory frame on both header layouts
for each of the three changed builds under the benchmark input preconditions.
Each proof completed by term normalization with zero Z3 queries.

| Build | Canonical instruction SHA-256 |
|:---|:---|
| Control | `40e3206c12698dfb3436196a87b761664612fad33b44b5ebd79ec71de4c9c0d3` |
| Four immediate sites | `1dfc58671fc48cab9aed714024925617eea308b5218530e4a2c00195761df357` |
| Retain index lane | `51822e5cad6e7898f372b76513937b5d346215f804e6efa2419cf5594cffa86e` |
| Four sites and retain index lane | `779fb860113df3538d71fbfd1f87a7aeb6ce521c4819fe87d3a22708b72bf31d` |

## Reproduction

Run from the repository root after building the Rust extension. Run build
and generation commands in a build slot as described in `CLAUDE.md`.

```bash
out=$(mktemp -d)
uv run python - "$out" <<'PY'
import hashlib
import json
from collections import Counter
from pathlib import Path
import sys

from scripts.research.greedy_neighbourhood import build_one

out = Path(sys.argv[1])
plan = json.loads(Path("docs/studies/stage1-graded-891-plan.json").read_text())
variants = [
    ("control", 0, False), ("immediate2", 2, False), ("immediate4", 4, False),
    ("immediate8", 8, False), ("immediate16", 16, False),
    ("retain-index", 0, True), ("compose4", 4, True),
]
for name, limit, retain in variants:
    options = dict(plan["build_options"])
    if limit:
        options["pointer_immediate_limit"] = limit
    if retain:
        options["retain_index_header_lane"] = True
    row = build_one(plan, options, 16, out, name, plan["incumbent"]["address_encoding"])
    assert row["proved"] and row["passed"], row.get("error")
    instrs = row["instrs"]
    issued = Counter()
    for bundle in instrs:
        issued.update({engine: len(slots) for engine, slots in bundle.items()})
    digest = hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest()
    sched = json.loads(Path(row["scheduler_json"]).read_text())
    startup = [
        op["cycle"] for op in sched["ssa_ops"]
        if op.get("opcode") == "vload" and op.get("var_type") == "batch_data"
        and op.get("source_info", {}).get("phase") == "load_data"
    ]
    print(name, row["cycles"], row["lanes"], issued["load"], issued["flow"],
          row["peak_scratch"], (min(startup), max(startup)), digest)
    if name == "control":
        assert digest == plan["incumbent"]["instr_sha256"]
PY

for name in control immediate4 retain-index compose4; do
    sh scripts/check_upstream.sh --strict --kernel "$out/$name.kernel.json"
done

for name in immediate4 retain-index compose4; do
    uv run python -m verification.ssa_equivalence --temporal-memory --node-budget 0 "$out/control.ssa.json" "$out/$name.ssa.json"
done
```
