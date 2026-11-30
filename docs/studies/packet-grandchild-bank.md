# Three-level packet selection through memory

The fastest active plan ran in **940 simulator cycles** with three compiler-discovered bank selections. The matching four-group wider packet ran in **939** cycles with scratch selection, and the two-level incumbent still ran in **935**. An eight-group wider packet with seven bank selections ran in **941** cycles, saving one cycle and 24 peak scratch words against its matching scratch control. [940 plan](stage1-packet-bank-940-plan.json) · [941 plan](stage1-packet-bank-941-plan.json) · [Trial trace](stage1-packet-bank-trials.json)

The compiler analyzes finished SSA and follows use-def edges from a vector selection through two exclusive inner selections with a common predicate. Each of the four result vectors must be assembled by exclusive identity copies from the same eight per-lane record loads. The pass extracts the four record word positions from operand definitions. It chooses physical bank and sink slices only when the existing bounded lease checker proves all accesses and the original stores that restore both slices.

Each lane writes its default payload to the bank. It then conditionally writes three successive overrides, guarded by the first predicate, the second predicate, and both predicates. Three vector address selections route these stores to the correct bank lane or to a private sink lane. The final choice uses one vector reload. The pass shares fixed address vectors across at most four disjoint bank/sink pairs and may reuse a pair for later sites. The ordinary memory dependency pass orders conflicting stores and reloads. Wavefront priority follows the latest store set into each fixed vector reload when that set completely initializes the bank and includes a conditional scalar write. RAW, WAR and WAW constraints still determine when each operation can issue. [Transform source](../../scheduler_rs/src/kernel_builder/transform/packet_grandchild_bank.rs) · [Wavefront source](../../scheduler_rs/src/kernel_builder/ssa_greedy/wavefront.rs)

| Graph and selection | Wider packet groups | Applied bank sites | Simulator / schedule cycles | Peak live words | ALU / VALU / load / store / flow slots |
|---|---:|---:|---:|---:|---|
| Two-level incumbent | 0 | 0 | 935 / 933 | 1,513 | 11,058 / 5,554 / 1,793 / 47 / 814 |
| Wider scratch control | 4 | 0 | 939 / 937 | 1,521 | 11,106 / 5,576 / 1,778 / 63 / 826 |
| Best active | 4 | 3 | **940 / 938** | 1,521 | 11,119 / 5,569 / 1,782 / 159 / 827 |
| Wider scratch control | 8 | 0 | 942 / 940 | 1,529 | 11,098 / 5,585 / 1,746 / 63 / 838 |
| Reused bank pairs | 8 | 7 | 941 / 939 | 1,505 | 11,081 / 5,568 / 1,755 / 287 / 838 |
| Wider scratch control | 16 | 0 | 951 / 949 | 1,514 | 10,810 / 5,637 / 1,682 / 63 / 862 |
| Original wavefront | 16 | 1 | 961 / 959 | 1,522 | 10,395 / 5,687 / 1,685 / 95 / 862 |
| Bank-aware wavefront | 16 | 1 | 953 / 951 | 1,526 | 10,699 / 5,649 / 1,685 / 95 / 862 |
| Wider scratch control | 32 | 0 | 1,021 / 1,019 | 1,520 | 9,209 / 5,868 / 1,553 / 63 / 910 |
| Bank-aware wavefront | 32 | 1 | 981 / 979 | 1,520 | 10,098 / 5,755 / 1,556 / 95 / 910 |

The 940 build applied the pass to groups 0–2 in producer-tagged round 7. Compared with the matched control, it saved 5.375 arithmetic vector-equivalents and added four loads, 96 stores and one flow slot. Compared with the 935 incumbent, it used 22.625 more arithmetic vector-equivalents and 11 fewer loads. The seven-site build used 19.125 fewer arithmetic vector-equivalents and nine more loads than its matching wider control. The three-site and seven-site builds both retained 28 affine packet address sites, 66 pack-XOR sites and four coalesced load windows. The two-level incumbent reproduced its exact instruction digest on both compiler versions.

The experiment calibrated packed third-level coverage at 4, 8, 16, 24 and 32 groups with up to three bank coverage settings per shape. CP-SAT selected 17 proposals using estimates from the compiled slot counts, preferring broader bank coverage among equal estimated floors. Eleven proposals added new measurements. Of 31 distinct points, nine refused the 1,536-word scratch ceiling. All other points passed value simulation. Full bank coverage at widths 16, 24 and 32 peaked at 1,572, 1,828 and 2,084 words, respectively. The lower slot floor did not predict those scratch failures. [Measurement driver](../../scripts/measure_packet_grandchild_bank.py)

## Verification and reproduction

The 940 and 941 candidates passed both-layout machine-to-SSA replay and the strict frozen correctness and speed tests. Temporal SSA equivalence proved each candidate against its matching wider scratch control with zero Z3 queries on each layout. The checker compares output values and the frame outside indices under benchmark headers and zero initial indices. The original-wavefront 961 candidate also passed the same three checks against its matching wider scratch control.

Rebuild the native extension and run the three stage 1 phases in distinct processes. The driver saves the best active build as `active`, its matching scratch control as `matched`, and the unchanged 935 build as `incumbent`.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.measure_packet_grandchild_bank calibrate "$STUDY_DIR"
uv run python -m scripts.measure_packet_grandchild_bank propose "$STUDY_DIR"
uv run python -m scripts.measure_packet_grandchild_bank trial "$STUDY_DIR"
uv run python -m verification.ssa_equivalence "$STUDY_DIR/matched.ssa.json" \
  "$STUDY_DIR/active.ssa.json" --values-only --temporal-memory
uv run python -m verification.kernel_dataflow --kernel "$STUDY_DIR/active.kernel.json" \
  --scheduler "$STUDY_DIR/active.ssa.json"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/active.kernel.json"
```

The original wavefront measurements used compiler commit `b8c9211`. The saved active plans enable `packet-grandchild-bank` and set `packet_grandchild_bank_limit` to the selected coverage.
