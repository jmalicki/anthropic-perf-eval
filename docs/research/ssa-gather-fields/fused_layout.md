# What changes when the original table producer builds the pointer field?

On the 256-item, 16-round input, fusing construction into the existing producer brings the one-field implementation down from 925 to 829 FLOW instructions. It still uses more arithmetic than the original compiler selection. The best replay from the fixed-order retimer is 927 cycles against the original 883. This is an integration experiment on the authenticated native tape and SSA. The compiler does not yet discover or select this layout on ordinary inputs. [Predecessor field study](README.md) · [Native source and expanded bound](https://github.com/jmalicki/anthropic-perf-eval/pull/654)

## Program and machine interface

The D3 records occupy 24 original tree words. The producer retains these words and restores them after the last reader. The 32 four-word D5 rows and 128 three-word D7 rows share the original 512-word input slab. Each D5 VLOAD returns the three live data words and an anchor for the next address. The high and low predicate bits correct that anchor by −6 and −3. The 256 D7 VLOADs use the resulting pointers. The new D7 layout moves the read start three words above its source address and takes its live payload from lanes 5 through 7. [Producer and restore](https://github.com/jmalicki/anthropic-perf-eval/pull/669) · [D7 readout](https://github.com/jmalicki/anthropic-perf-eval/pull/667) · [Live packet lanes](https://github.com/jmalicki/anthropic-perf-eval/pull/668)

The direct variant changes shared setup operands to compute D5 addresses in the new coordinates. At D9, the coefficient of the preceding address is 4/3 modulo 2³². Increasing the D7 coordinate by three therefore requires subtracting four from its shared D9 intercepts. Two changed literals pay that cost once for the whole program. The driver independently re-evaluates every arm in all 32 D9 families and checks equality as an affine expression over symbolic inputs. The variant that restores the old D7 coordinate instead pays for 32 additional vector subtractions and their shared constant. [Integrated construction and replay](fused_comparison.py)

The banked alternative stores the anchor lanes and reloads a contiguous vector once per group. At most two groups have overlapping transfers. Two eight-word banks at tree-relative offsets 39 and 47 suffice. The implementation saves and restores both raw vectors. This replaces 256 scalar copies with 256 scalar stores and 32 vector loads. It also pays for bank addresses, snapshots and restoration. A symbolic comparison checked all 1,736 common memory operations on each header for arbitrary initial Tree and Values and zero initial Indices. [Memory proof](bank_lease.md) · [Checked receipt](bank_lease.json)

| Full-size source | LOAD | STORE | FLOW | VALU | ALU | Arithmetic lanes | Constructed cycles |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 1,655 | 95 | 861 | 5,273 | 10,471 | 52,655 | 883 |
| Translate D5, restore D7 coordinate | 1,661 | 102 | 830 | 5,341 | 10,772 | 53,500 | 1,241 |
| Translate D5, fold D7 displacement into D9 | 1,661 | 102 | 830 | 5,309 | 10,772 | 53,244 | 1,209 |
| Direct D5, restore D7 coordinate | 1,658 | 102 | 829 | 5,308 | 10,779 | 53,243 | 1,206 |
| Direct D5, folded D9 | 1,657 | 102 | 829 | 5,275 | 10,779 | 52,979 | 1,173 |
| Direct D5, folded D9, memory banks | 1,693 | 360 | 845 | 5,275 | 10,523 | 52,723 | 1,226 |

The input construction serializes inserted bundles. Retiming measures some of the available overlap. Every constructed arm replayed on two seeds with both headers. The checks compare all 256 D7 address values at their producer boundaries, all final Values against the reference, the entire protected header and tree against the initial image, and output and trailing memory against the original. Exactly 253 words of the disposable index array end with different values from the native tape. The largest used scratch index is 1483. [Twenty full-size replays](fused_arms.json) · [Benchmark output contract](../../../upstream/tests/submission_tests.py)

## What the fixed-order retimer proves

| Fixed instruction choice | Replayed cycles | Solver bound | Deterministic time consumed |
| --- | ---: | ---: | ---: |
| Original | 883 | 883 | 0.045823 |
| Direct D5, folded D9 | 927 | 902 | 5.379452 |
| Direct D5, folded D9, memory banks | 1,082 | 962 | 6.870294 |

All arms used one worker, seed zero and the same configured limit of four deterministic units. The solver overshot this limit during internal work. The two transformed schedules were already available as greedy hints. Each retimed tape passed a full-memory comparison with its own source tape on all four inputs. The graph fixes physical scratch operands, commits stores in their source groups and preserves same-tick old-value reads. The direct source has 76 store groups and the banked source has 333. Disjoint bank stores can legally move independently. All bounds in this table apply to this restricted graph. [Retiming driver](fused_retiming.py) · [Deterministic results and replay](fused_retained_order.json)

At 860 cycles the machine supplies 51,600 arithmetic lanes. Even the banked program needs 1,123 fewer lanes, assuming perfect rebalancing between engines. Further search over issue times cannot make up that difference. Layout choice reduces FLOW demand, but any profitable compiler pass must account for copying, selection, and address formation across adjacent stages. The expanded original native model separately has a justified lower bound of 882 and an incumbent of 883. Changing the available implementations changes the scope of that bound. [Target capacity and reference comparison](../target860-resource/README.md)

## Reproduce

Use the native affine archive identified in the predecessor study. The producer command examines the authenticated input and emits a placement receipt. Supply fresh output paths for the retimer.

```sh
study=docs/research/ssa-gather-fields
export PYTHONPATH=".:scripts/research:docs/research/native-lease:docs/research/d7-edge-readout:$study"
python scripts/research/native_d3_tree_compact.py "$NATIVE_AFFINE_ARCHIVE" > "$TMPDIR/fused-producer.json"
python scripts/research/native_d3_tree_compact.py "$NATIVE_AFFINE_ARCHIVE" --direct-d5 > "$TMPDIR/fused-direct.json"
python "$study/fused_comparison.py" "$NATIVE_AFFINE_ARCHIVE" "$TMPDIR/fused-producer.json"
python "$study/fused_comparison.py" "$NATIVE_AFFINE_ARCHIVE" "$TMPDIR/fused-producer.json" --fold-suffix
python "$study/fused_comparison.py" "$NATIVE_AFFINE_ARCHIVE" "$TMPDIR/fused-direct.json"
python "$study/fused_comparison.py" "$NATIVE_AFFINE_ARCHIVE" "$TMPDIR/fused-direct.json" --fold-suffix
python "$study/fused_comparison.py" "$NATIVE_AFFINE_ARCHIVE" "$TMPDIR/fused-direct.json" --fold-suffix --bank
python "$study/fused_retiming.py" "$NATIVE_AFFINE_ARCHIVE" "$TMPDIR/fused-direct.json" "$TMPDIR/fused-retiming.json"
```
