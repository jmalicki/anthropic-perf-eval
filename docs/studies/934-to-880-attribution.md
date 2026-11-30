# Where the portable kernels spend their work

The round-9, 16-group flow-pointer plan reproduced at **934 simulator cycles, 932 scheduled**, with 1,497 peak live scratch words. A fresh capture of Sakauma’s pinned builder reproduced **880 cycles**. Both passed the strict frozen correctness and speed suites. The 934 program also passed machine-to-SSA replay on both supported layouts. The attribution below uses those two actual programs. [934 plan](stage1-pointer-934-round9-plan.json) · [880 reference revision](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d)

## Updated result at 919 cycles

The portable full-width packet-bank and carried-window build takes **919 simulator cycles, 917 scheduled**, with 1,373 peak live scratch words. It applies 32 grandchild banks and carries the flow-selected pointer from round 8 for all 32 groups. Its exact captured kernel passes the strict frozen harness and machine-to-SSA replay on both layouts. At seed 123 it produces all 256 values on both layouts without touching the header, tree or extra memory. It issues 248 word writes to the index array and 1,280 to the values array, where temporary bank writes precede final output. [919 plan](stage1-reference-oracle-919-plan.json)

| Issued work | Portable 919 | Frozen 880 | 919 minus 880 |
|---|---:|---:|---:|
| ALU slots | 10,868 | 10,418 | +450 |
| VALU slots | 5,458 | 5,239 | +219 |
| Load slots | 1,677 | 1,724 | −47 |
| Store slots | 1,087 | 1,591 | −504 |
| Flow slots | 614 | 843 | −229 |
| Arithmetic vector equivalents | 6,816.5 | 6,541.25 | +275.25 |

The 39-cycle difference is **36.7 cycles of extra issued arithmetic and 2.3 cycles of extra unused arithmetic capacity**, at 7.5 equivalents per cycle. The 919 program fits the 880-cycle load, store and flow capacities. It still needs at least **216.5 fewer arithmetic equivalents** to fit the 880-cycle arithmetic budget, before precedence and scratch. Its flexible arithmetic floor is 909 cycles. The observed arithmetic split has a VALU floor of 910 cycles.

The whole-program excess is now concentrated in **multiply-add (+172), XOR (+79.25), and broadcast (+18)**. Subtract excess fell from +101.125 to +1.625 equivalents relative to the same reference. The phase totals put +275 in traversal, −1 in hashing and +1.25 in setup, bank support and output combined.

| Producer round | 919 excess vs. 880 | Largest opcode deltas |
|---|---:|---|
| 1 | +32 | +32 multiply-add |
| 3 | +69.5 | +64 multiply-add, +5 broadcast |
| 5 | +66.125 | +64 multiply-add, +2 broadcast |
| 6 | +51 | +32 multiply-add, +19 XOR |
| 7 | −23.125 | −32 subtract, +8.875 add |
| 8 | +3.25 | +33.125 subtract, −32 XOR |
| 9 | 0 | All arithmetic opcode totals match |
| 10 | +32 | +32 XOR |
| 14 | +31 | +30 multiply-add |
| 15 | +29.25 | +29.5 XOR |

In both rounds 3 and 5, our source tags identify 32 branch-index FMAs and 32 packet-address FMAs. The reference uses flow-selected packet-base offsets and carries addresses across the packet hierarchy. Round 6 still has 32 branch FMAs and 19 excess XOR equivalents. The largest remaining deep difference is tagged round 10. Def-use tracing finds 32 vector XORs of the round-9 hash with constant 3,042,594,569. Each result feeds eight scalar node XORs, for 64 equivalents against 32 tagged in the reference. The reference uses already-adjusted state at the node XOR, with state preparation charged to earlier producer rounds. These are measured differences in representation. The counts alone do not establish that an operation can be removed while preserving the portable memory frame. [Reference packet addresses](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1198-L1249) · [Reference deep XORs](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1291-L1310)

## Issued work

| Issued slots | Portable 934 | Frozen 880 | 934 minus 880 |
|---|---:|---:|---:|
| ALU | 11,028 | 10,418 | +610 |
| VALU | 5,544 | 5,239 | +305 |
| Load | 1,794 | 1,724 | +70 |
| Store | 47 | 1,591 | −1,544 |
| Flow | 830 | 843 | −13 |

One arithmetic vector equivalent is one VALU slot or eight ALU slots. The combined capacity is 7.5 equivalents per cycle. The 934 and 880 programs issue **6,922.5 and 6,541.25 equivalents** and leave **82.5 and 58.75 equivalents** unused respectively. The 54-cycle gap consists of 50⅚ cycles of additional issued arithmetic and 3⅙ cycles of additional unused arithmetic capacity. This identity describes the whole programs. Individual changes can affect precedence, scratch and slot balance.

At 880 cycles, the 934 program would need to remove at least **322.5 arithmetic equivalents and 34 loads**, even if scheduling achieved perfect arithmetic and load packing. Loads alone account for 897 cycles of its capacity floor. At its existing engine split, VALU gives a fixed floor of 924 cycles. The 880 capture uses 1,675 VLOADs and 49 constant loads. The 934 capture uses 835 VLOADs, 915 scalar loads and 44 constant loads. Each VLOAD counts as one issue slot.

| Arithmetic by purpose | 934 | 880 | Excess |
|---|---:|---:|---:|
| Hash body | 5,120 | 5,121 | −1 |
| Traversal, including branch/index, tree access and node XOR | 1,680.5 | 1,321.75 | +358.75 |
| Setup, packet preprocessing, bank support and output | 122 | 98.5 | +23.5 |
| **Total** | **6,922.5** | **6,541.25** | **+381.25** |

Our setup subtotal includes 45 broadcasts and the reference subtotal includes 13. Both spend exactly 32 equivalents on the final value XOR. For the whole program, the largest opcode deltas are multiply-add **+142** (2,410 versus 2,268), subtract **+101.125** (133.375 versus 32.25), XOR **+87.25** (2,823.875 versus 2,736.625), and broadcast **+46** (59 versus 13). The labels group the two implementations’ work slightly differently. Engine and opcode totals come directly from all issued slots, including the two pause bundles in the 934 capture.

## Where the excess arithmetic occurs

The table groups the 934 program by SSA source round and the 880 by the destination register’s round in traversal and hash. A producer round can prepare a later consumer. The table shows the main opcode deltas in each high-excess round. Exact cross-tabulations and reference issue family counts are available from the attribution command.

| Producer round | Total excess | Largest opcode differences in vector equivalents |
|---|---:|---|
| 1 | +32 | +32 multiply-add |
| 3 | +39.5 | +34 multiply-add, +5 broadcast |
| 5 | +65.125 | +64 multiply-add |
| 6 | +51 | +32 multiply-add, +19 XOR |
| 7 | +33.125 | +32 XOR |
| 8 | +1.125 | +32 subtract, −32 XOR |
| 9 | +36.375 | +33.125 subtract, +3 broadcast |
| 10 | +49.125 | +32 XOR, +16 subtract |
| 14 | +31 | +30 multiply-add |
| 15 | +29.25 | +29.5 XOR |

- **Rounds 5–7 account for +149.25 equivalents.** The 934 compiler uses three-word depth-5 records, consumes the children in round 6 and feeds round 7 with 256 scalar reads. Its round 5 issues 32 branch-index FMAs and 32 tree-access FMAs. The 880 source uses seven-word reversed records in round 5 and uses both branch bits to route already-loaded leaf values. Two round-7 families issue 256 conditional scalar writes each, and the round-7 node input comes from 32 vector bank reloads. This replaces a node-fetch path with prefetch and store/reload routing. The net workload comparison includes the earlier packet preparation and flow choices. [880 routing and reload](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1257-L1277) · [880 bank writes](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1736-L1755)
- **Rounds 8–10 account for +86.625 equivalents.** Both issue 768 node reads for these rounds. The 934 issues 256 scalar reads in round 8 and an even scalar/vector split in each of rounds 9 and 10. The 880 stream uses 768 vector windows and all corresponding node XORs consume lane 6. Its 64 pointer FMAs for the last two transitions directly carry the preceding window pointer and add true hash parity. The 934 keeps separate tree-access subtracts in nine/ten even with 16 groups on carried pointers. Round 10 has a further 32-equivalent XOR excess. The exact references include the cost of converting from the adjusted hash state. [880 deep window addresses and consumers](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1278-L1324)

## Layout and memory frame

These results are from seed 123 on the authoritative seven-word frozen and eight-word local simulators. Counts distinguish every issued word write, including multiple writes to the same address, from words whose final value changed.

| Program and layout | Header writes / changed | Tree writes / changed | Index writes / changed | Value writes / mismatches |
|---|---:|---:|---:|---:|
| 934, seven words | 0 / 0 | 0 / 0 | 120 / 120 | 256 / 0 |
| 934, eight words | 0 / 0 | 0 / 0 | 120 / 120 | 256 / 0 |
| 880, seven words | 644 / 7 | 259 / 249 | 873 / 32 | 256 / 0 |

The 880 changes every frozen header address, 0 through 6. On the eight-word image it faults at bundle index 68, with an out-of-range VLOAD at address 46,220 in a 5,174-word image. It had issued no value writes at that point.

The 880 emitter can use the fixed frozen geometry. It reads the root from lane 7 of its initial header load, relocates XOR-adjusted depth-3 and depth-5 packets into absolute words 8–31 and 32–255, and uses consumed header words as conditional sinks. Bank addresses occupy part of the consumed index array. The 934 obtains the bases from the header, sets up its packet tables in the index array, and uses a width-eight in-tree window with a fixed offset of seven words, which works with either tree base. These are observed design and contract differences. The 322.5-equivalent target is a lower bound for the measured 934 graph. The measurement does not isolate how much of the arithmetic gap comes from portability, frame preservation or the rest of the representation. [880 setup](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L61-L106) · [880 in-place packet assembly](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L343-L384) · [880 memory banks and sinks](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py#L1510-L1545) · [Portable pointer derivation](deep-pointer-chains.md#address-and-memory-proof)

## Reproduction

Build the release extension on the branch containing the selected plan. Use a local copy of the public builder at the pinned revision above. The attribution code verifies its SHA-256, reconciles its issue annotations against the capture’s cycle/engine/opcode counts, and checks all lowered local operands against issued bundles.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -I scripts/capture_public_kernel.py "$PUBLIC_BUILDER" --out "$STUDY_DIR/880.kernel.json"
plan=docs/studies/stage1-pointer-934-round9-plan.json
label=934
uv run python - "$STUDY_DIR" "$plan" "$label" <<'PY'
import json
import sys
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args

out = Path(sys.argv[1])
plan = Path(sys.argv[2]).resolve()
label = sys.argv[3]
options = json.loads(plan.read_text())["build_options"]
instrs, _ = build_kernel_with_args(
    **options, emission_plan=plan, verbose=False, output_json=str(out / f"{label}.ssa.json"),
)
save_kernel_to_json(instrs, out / f"{label}.kernel.json", 10, 256, 16, 123)
PY
uv run python -m scripts.attribute_kernel_gap \
  --kernel "$STUDY_DIR/$label.kernel.json" --schedule "$STUDY_DIR/$label.ssa.json" \
  --reference-kernel "$STUDY_DIR/880.kernel.json" --reference-source "$PUBLIC_BUILDER" \
  --details-json "$STUDY_DIR/$label-vs-880.json" --memory-seed 123
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/$label.kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/880.kernel.json"
uv run python -m verification.kernel_dataflow \
  --kernel "$STUDY_DIR/$label.kernel.json" --scheduler "$STUDY_DIR/$label.ssa.json"
```

For the updated comparison, set `plan=docs/studies/stage1-reference-oracle-919-plan.json` and `label=919` in the same commands. The details JSON retains exact engine/opcode counts and each source-tagged count.
