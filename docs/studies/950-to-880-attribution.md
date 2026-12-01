# Where the 950-cycle program spends its arithmetic

Both checked-in 950 plans reproduced on main `06c2f57`. A fresh sandboxed capture of Sakauma’s 880 builder reproduced 880. All three passed the strict frozen harness. The principal comparison below uses the 950 plan with selective CSE. It issues 7,054.875 vector-equivalents of arithmetic against 6,541.25 in the reference. One equivalent is one VALU slot or eight scalar ALU slots. The machine can sustain 7.5 equivalents and two loads per cycle. All counts include setup and output. [Reference revision](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d) · [950 plan](stage1-cse-950-plan.json)

## Where the difference comes from

| Arithmetic by purpose | Our 950 | Public 880 | Our excess |
|---|---:|---:|---:|
| Hash body | 5,120 | 5,121 | −1 |
| Traversal, including node XOR, branch/index update, and tree access | 1,812.875 | 1,321.75 | +491.125 |
| Setup, bank support outside traversal, and output | 122 | 98.5 | +23.5 |
| Total | 7,054.875 | 6,541.25 | +513.625 |

Our traversal subtotal consists of 800 branch/index, 592 node XOR, and 420.875 tree-access equivalents. The reference subtotal uses the author's traversal section. The separate reference memory-selection section contributes 4.125 arithmetic equivalents to the last row, and also issues loads and stores. These source labels partition the work differently at a few boundaries. The total and the following opcode counts are independent of those labels.

| Arithmetic opcode | Our 950 | Public 880 | Our excess |
|---|---:|---:|---:|
| Multiply-add | 2,466 | 2,268 | +198 |
| Add | 156.125 | 14.875 | +141.25 |
| Subtract | 147.875 | 32.25 | +115.625 |
| Broadcast | 55 | 13 | +42 |
| XOR | 2,757.875 | 2,736.625 | +21.25 |
| AND | 448 | 448 | 0 |
| Remaining opcodes | 1,024 | 1,028.5 | −4.5 |

**Packet assembly is an identified cost.** At 66 round/group sites, our compiler reads eight packets, one per lane. It copies word 1 from each packet into one vector and word 2 into another, using scalar adds against the reserved zero register. One select in the following round consumes the pair. The audit followed every copy through the lane aliases to its consumer and checked that the copies issued. There are 32 copies in round 3, 512 in round 5, and 512 in round 14. Those 1,056 slots are 132 arithmetic equivalents, about a quarter of the total gap. The second 950 plan still issues 1,040 copies of this form. The measured cost is gross. The alternative must still select the correct lane, deliver it to the consumer, and pay for any address setup and reloads.

**The traversal recurrence is a second, distinct cost.** The CSE plan issues 352 vector multiply-adds in index updates and 66 in packet addressing, in addition to the 2,048 in its hash. The reference uses the same 2,048 main hash multiply-adds, two for early branch computation, and 218 in traversal. We also perform 146 vector subtractions to turn a mirrored index into a gather address and issue 1,168 scalar tree loads at those sites. The same five rounds contain 146 node-phase vector XORs with the deferred hash constant. Those XORs have round tags but lack group tags. The reference issues zero scalar loads across the entire program. It uses vector windows, sometimes consuming a single word at an offset so the path state itself supplies a load address. Only a whole producer-to-consumer comparison can establish how much arithmetic this representation saves. Some corresponding work in the reference is charged to other opcodes and engines. [Reference access analysis](../BOUND_GAP_ANALYSIS.md#44-what-the-880-kernel-does-public-source-read-not-run)

**The excess is concentrated.** Group adjacent producer rounds because an address or packet issued for one round can feed the next. Rounds 5–6 contribute 148.125 excess equivalents, rounds 14–15 contribute 93.25, and rounds 8–10 contribute 99.375. These figures include hash work in both kernels and sum over the named windows. They locate comparisons to make and cannot be added to the opcode savings above. The bank-routing 950 plan shows the same concentration.

For an 880-cycle schedule, the CSE plan exceeds even the perfect-fill arithmetic budget by 454.875 equivalents and the load budget by 31 slots (1,791 versus 1,760). At its fixed engine split its capacity floor is 942 cycles, compared with 874 for the reference. An illustrative rewrite that replaces the 16 copies at every packet select with one extra reload per group would bring loads to 1,857 if all other operations stayed fixed. The load floor alone would then be 929 cycles. A competitive joint plan must also eliminate reads elsewhere or fold the reload into an existing read.

## Can stage 1 identify a useful neighborhood cheaply?

We rebuilt 107 scored rows from six existing stage 1 searches using their recorded greedy policy. Every simulator result reproduced. Some rows share plans across traces, and several settings produce the same code. The experiment uses them as the choices encountered by each search. It is a retrospective comparison within these searches.

The coarse score reads only logical SSA engine/opcode counts. It pools scalar and vector arithmetic at their ideal split, prices selects on flow, leaves constant placement free, and takes the largest of the compute, load, store, and flow capacity estimates. It uses no issue cycles, allocation, or schedule ordering. The current experiment obtains SSA dumps from greedy builds for comparison. Runtime savings from exporting the graph before scheduling have yet to be measured. The score is a ranking heuristic for this lowering policy.

| Recorded search | Scored rows | Lowest SSA score | Measured cycles at that score | Rows within one point | Best measured |
|---|---:|---:|---|---:|---:|
| CSE from 951 | 13 | 941 | 950–951 | 11 | 950 |
| CSE from 950 | 22 | 941 | 950–951 | 18 | 950 |
| Initial memory search | 25 | 943 | 953–968 | 13 | 953 |
| Calibrated memory search | 25 | 942 | 951–954 | 15 | 951 |
| Memory from 951 | 9 | 941 | 951 | 7 | 950 |
| Mixed memory from 950 | 13 | 941 | 951 | 10 | 950 |

Keeping the lowest score alone included a measured winner in four of six searches. Keeping scores within one point included a winner in all six and retained 74 of 107 rows. The widest miss among tied minimum estimates was 15 cycles. A one-point window was examined on these same traces. It is illustrative, with no held-out validation and no evidence to make it a default.

## Implication for the next plan

Keep two optimization stages. Enlarge the decision stage 1 can express to include a group of packet producers, the representation of the next path/address, and the consumer of the selected lanes. Compare direct consumption of packet words, scratch assembly, and memory assembly when each is legal. Compare them on the same access pattern and also let the search vary that pattern. Use gross removed arithmetic, net loads, setup reuse, and the capacity estimate to rank complete alternatives. Run the cheap greedy schedule on a diverse shortlist to expose pressure and serialization. Reserve full stage 2 CP-SAT for shortlisted program shapes whose arithmetic and load demand can support 880, the public reference and intermediate milestone. The existing 950 program is a useful control throughout. No new transformation or speedup was measured in this study.

## Reproduction

Use the scripts on this study branch and a release build of the native extension from `06c2f57`. Supply a local copy of the public builder at the pinned revision linked above. The audit requires SHA-256 `c955068f8ea8c6180e4c55aea32549137228ec37364d04907370731d0431f710`. Only aggregate measurements are recorded here.

```sh
python3 -I scripts/capture_public_kernel.py "$PUBLIC_BUILDER" --out "$STUDY_DIR/ref.json"
uv run python - "$STUDY_DIR" <<'PY'
import json, sys
from pathlib import Path
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args

out = Path(sys.argv[1])
for name in ("cse", "memory"):
    plan = Path(f"docs/studies/stage1-{name}-950-plan.json").resolve()
    options = json.loads(plan.read_text())["build_options"]
    instrs, _ = build_kernel_with_args(**options, emission_plan=str(plan), verbose=False,
                                      output_json=str(out / f"{name}.ssa.json"))
    save_kernel_to_json(instrs, out / f"{name}.json", 10, 256, 16, 123)
PY
for name in cse memory; do
  python3 -m scripts.attribute_kernel_gap --kernel "$STUDY_DIR/$name.json" \
    --schedule "$STUDY_DIR/$name.ssa.json" --reference-kernel "$STUDY_DIR/ref.json" \
    --reference-source "$PUBLIC_BUILDER" --trace-dir docs/studies
done
uv run python -m scripts.screen_stage1_trace docs/studies/stage1-*-trace.json
for name in cse memory ref; do
  sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/$name.json" || exit 1
done
```

The attribution checks the lowered local operands and opcodes against the machine program by cycle, reconciles reference phase and round annotations with the captured cycle/engine/opcode counts, and exits on a mismatch. The reference round labels use the destination register’s round in traversal and hash code. Setup, memory-selection support and output are grouped separately. Strict replay establishes correctness under the frozen benchmark contract. It does not relax the compiler’s layout, bounds, and memory-frame obligations for a proposed transformation.
