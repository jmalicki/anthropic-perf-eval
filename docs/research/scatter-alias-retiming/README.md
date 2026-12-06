# Fixed retiming of the zero-reread packet scatter

On the checked two-ABI alias graph, the original tape proves optimal at **883 cycles**. The zero-reread scatter retimes from 1,846 to **1,295 cycles**, with a proved lower bound of **1,000**. The aligned CSE form keeps the private sinks and yields **1,291 cycles**, with the same **1,000** lower bound. Both scatter solutions use the verified greedy hints. The matched runs configured four deterministic units, one worker and seed zero.

| Fixed physical tape | Source cycles | ALU / VALU | LOAD / STORE / FLOW | Pooled arithmetic lanes | Highest scratch word plus one |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native | 883 | 10,471 / 5,273 | 1,655 / 95 / 861 | 52,655 | 1,302 |
| Zero-reread scatter | 1,846 | 10,599 / 5,210 | 1,728 / 1,698 / 878 | 52,279 | 1,536 |
| Aligned CSE, private sinks | 1,839 | 10,533 / 5,210 | 1,728 / 1,698 / 877 | 52,213 | 1,536 |

| Fixed physical tape | Raw engine floor | Precedence path | One-sided resource floor | CP-SAT incumbent / bound | Deterministic units consumed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native | 879 VALU | 882 | 883 FLOW | 883 / 883 OPTIMAL | 0.047772235 |
| Zero-reread scatter | 884 ALU | 920 | 950 STORE | 1,295 / 1,000 FEASIBLE | 4.000859747 |
| Aligned CSE, private sinks | 878 ALU | 915 | 950 STORE | 1,291 / 1,000 FEASIBLE | 4.000404546 |

The two-sided STORE check proves both scatter floors before search. At makespan 999, the first scatter confines 1,568 stores to ticks 96–878, with capacity for 1,566. The aligned form confines 1,575 to ticks 92–878, with capacity for 1,574. Each certificate was checked against its own source graph. The 1,568 original scatter charges include 504 scalar stores with singleton tree footprints, 1,024 scalar stores with two-address tree footprints, 28 tree VSTOREs and 12 Values VSTOREs. Both ABIs give those same counts. The aligned producers save 66 arithmetic lanes and one FLOW issue while keeping the same STORE count and floor. The aligned tape also moves its shared prologue for scratch fit.

## Memory and replay contract

The source proofs use both fixed height-10 headers, 256 initially zero index words, and arbitrary tree and Values words. The per-slot observer reads the abstract scratch and memory before bundle writes commit. Every memory access has a proved footprint. The observer checks that its per-slot union equals the source frame proof's bundle union. The independent all-pairs audit checks 25,950 potentially overlapping pairs per ABI for native and 343,812 per ABI for either scatter. Unknown addresses abort preparation. [Receipts and full STORE window certificates](receipts.json.gz)

The retimer preserves physical instruction and scratch operand identities. It preserves scratch RAW, WAR and WAW edges and the source order of every potentially conflicting memory pair. The model allows a read before a same-tick write and preserves coissue and source slot order for potentially overlapping simultaneous stores. The reported floor is for that conservative alias graph and fixed encoding. Additional address facts, instruction alternatives or scratch reallocation change the model.

For every selected tape, the simulator matched its source's complete final memory on both ABIs at seeds 123 and 9241. The Values matched the reference and the protected header and tree matched their initial image. The greedy alternatives and the selected schedules have the same multiset of engines, opcodes and physical operands as their respective sources.

## Reproduction

The default measurements use the per-address pair audit from #673 at revision `01d935e17f3652812f978ef257a0f0a91b643152` and the mandatory-window implementation from #676 at revision `8a6c4b07`. Set `ALIAS_CHECKOUT` to the #673 checkout to reproduce the default. The local source frame checker adds a pre-bundle observer to the scatter producer's all-input frame proof. Use OR-Tools 9.15.6755 and the authenticated physical tapes. The output directories must be fresh.

For either optional mode, set `ALIAS_CHECKOUT` to [#684 at revision `6e3c32eb62e0bec1e9844421458bdad205d4aceb`](https://github.com/jmalicki/anthropic-perf-eval/tree/6e3c32eb62e0bec1e9844421458bdad205d4aceb). The `--stable-store-slots` option lets originally separate possibly overlapping stores issue together when their existing order is preserved within the bundle.

The `--compact-store-frontier` option also enables source-ordered STORE slots. The helper builds fewer memory edges and checks that the graph preserves the same feasible schedules, including strict memory lags.

The [native archive](../native-issue-hint-full/README.md) supplies `ORIGINAL_883` as `native.kernel.json`, alongside the SSA needed to reconstruct the aligned producer. The checked-in [1846-cycle tape](https://github.com/jmalicki/anthropic-perf-eval/blob/bd9b06ad/docs/research/scatter-packet-consumers/tape.json.gz) from #677 supplies `SCATTER_1846`. Rebuild `ALIGNED_1839` using the #679 checkout at `ff4b9bf9` and a single-file overlay of the scratch verifier from #675. Fetching main makes the merged #675 object available while the producer checkout stays at its pinned revision. Use absolute input and output paths for the subshell.

```sh
(
  cd "$PRODUCER_679"
  git fetch origin main
  overlay=$(mktemp -d "${TMPDIR:-/tmp}/scratch-repack-675.XXXXXXXX")
  git show 496b4088b7e1fb06a8d2c7eb795628444c76dd3c:scripts/research/scratch_repack.py \
    > "$overlay/scratch_repack.py"
  study=docs/research/scatter-packet-consumers
  export PYTHONPATH=".:$study:docs/research/ssa-gather-fields:docs/research/native-lease:docs/research/d7-edge-readout:scripts/research:$overlay"
  python - "$NATIVE_ARCHIVE" "$ALIGNED_1839" <<'PY'
import gzip
from hashlib import sha256
import sys
from pathlib import Path
from full import build
from replay import wire

raw, _ = build(Path(sys.argv[1]), aligned=True, uniform_sink=False)
data = wire(raw)
expected = "6f301df80a85350d73328c41ee526d1869008a0f70ddb3099583f010ebe4232a"
if sha256(data).hexdigest() != expected:
    raise ValueError("unexpected aligned tape digest")
with Path(sys.argv[2]).open("xb") as artifact:
    artifact.write(gzip.compress(data, mtime=0))
PY
)
```

```sh
export PYTHONPATH=".:${ALIAS_CHECKOUT:?}/docs/research/ssa-gather-fields"
study=docs/research/scatter-alias-retiming
python -m scripts.build_slot run --slot S --who scatter-fixed --minutes 7 \
  --purpose 'Matched fixed scatter retiming' -- \
  python "$study/retime.py" "$ORIGINAL_883" "$SCATTER_1846" "$OUT/matched"
python -m scripts.build_slot run --slot S --who scatter-aligned --minutes 7 \
  --purpose 'Matched fixed aligned retiming' -- \
  python "$study/retime.py" "$ORIGINAL_883" "$ALIGNED_1839" "$OUT/aligned" \
    --arm scatter --scatter-label aligned-private \
    --scatter-sha 6f301df80a85350d73328c41ee526d1869008a0f70ddb3099583f010ebe4232a
```
