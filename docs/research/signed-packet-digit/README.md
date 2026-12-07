# Sharing a two-bit digit across packet addresses

The compact 885-cycle compiler program and the public 861 perform the same 40,960 core hash lanes. Of the 1,238 additional arithmetic lanes on the compiler tape, 1,072 compute addresses. The excess by round is 16 at R3, 256 at R5, 512 at R7, 256 at R9 and 32 at R14. Broadcasts contribute another 208 lanes before accounting for their suppliers. These counts reproduce on frozen seeds 123 and 9241. The other setup and dead-work categories vary with the input. [Matched attribution](attribution.json) · [Public pointer provenance](../reference-pointer-supply/README.md) · [Compact source](../compact-child-record/README.md)

## Native implementation

Consider a shallow record lookup at address `P + stride * (2*h + l) + displacement`, where `h` and `l` are Boolean lanes. A later address also depends on the same digit. The earlier native lowering saves the scaled displacement and converts its coefficient for the later use. If `displacement / stride` is exactly −4 or −2, the native compiler can instead save a signed digit whose scale is one. For −4, form `2*(h-2) + l`; for −2, form `2*h + (l-2)`. When a bit was extracted from a hash with AND 1, OR with 0xfffffffe produces the signed bit directly from that hash. All arithmetic is modulo 2³². The successor uses the same digit with its own multiplier and adjusted base.

A record descriptor enables the lowering only after validating the geometry, including all four branch cases and physical field positions. The temporal verifier expresses the OR as a bounded low bit plus a constant so it can prove the resulting addresses. This rule applies to every 32-bit input.

## Full compiler controls

The driver tiles eight shallow records into 120 words and keeps the 384-word later table. Every program includes setup, 256 R7 gathers, zero R8 gathers, 256 R9 gathers, and 95 STORE issues. It passes physical-to-SSA and memory-frame checks on both header layouts. The original compact 885 control uses a different shallow layout. Each cycle count below is from the full compiled program. [Full receipts and source hashes](full.json)

| Shallow layout and readout | Cycles | Arithmetic lanes | FLOW |
|---|---:|---:|---:|
| Compact 885 control | 885 | 52,737 | 850 |
| Split signed product | 895 | 53,263 | 850 |
| Shared scaled displacement | 890 | 53,000 | 850 |
| Shared signed digit | 893 | 53,238 | 818 |
| Signed digit, retain muxes and select complete bias in 16 groups | 892 | 53,128 | 850 |
| Scaled displacement, assemble R6 in registers | 898 | 53,512 | 812 |
| Zero displacement, assemble R6 in registers | 898 | 53,495 | 780 |

The signed digit saves 32 FLOW instructions relative to the scaled displacement. The other consumers still need the original Boolean predicates. On the signed tape the classifier finds 256 additional parity lanes, the same 2,576 address lanes, and smaller constant costs. With mux folding disabled, spending those 32 FLOW issues on sixteen paired bias selectors removes 128 R7 address lanes and adds 18 helper lanes, for a net saving of 110 lanes. The sixteen groups are a forced experimental setting. On the normal fold-enabled pipeline the optimizer absorbs those offers and the tape stays at 893. The zero-displacement control puts the child words in the interior of the packet, so both controls on the last two lines assemble R6 the same way.

The round induction on the scaled, signed, priced signed and assembled control graphs checks every output over arbitrary admissible tree and value words, under the benchmark's fixed shape and initial-index contract. It verifies all 384 later payload words and 531,968 possible lane histories per ABI. The setup, per-round node lookup, hash recurrence, writes and protected frame are part of the induction. [Induction verifier](../compact-child-record/induction.py)

### Full fixed-instruction retiming

With the physical instructions and scratch allocation fixed on each graph, CP-SAT returns 890 with a bound of 888 for the original joint displacement and proves 893 for the signed form. At a horizon of 892, the signed graph requires 3,031 VALU instructions between ticks 215 and 719, which contain only 3,030 VALU slots. On the original, the corresponding witness excludes 887. The forced runs get two deterministic units each. An open portfolio gets one unit per member and returns 890 with a bound of 888 across the two whole-program choices. Propagating the saturated VALU windows tightens the original bound to 889. In particular, at horizon 888, ticks 56 through 770 must issue 4,290 mandatory VALUs into exactly 4,290 slots. One other VALU instruction must issue by tick 55. That deadline propagates to its predecessors and requires six LOADs in the program’s first two ticks, which have capacity four. The independent checker rebuilds the saturated membership from the physical graph. [Single-deadline witness](window.json)

The strengthened portfolio interval is therefore 889–890. A direct decision run at horizon 889 remained open after 2.000336 deterministic units. The reduced comparison below places the internal implementation choice directly in one solver model. [Full retimings, interval witnesses and physical checks](retiming.json)

## When the solver chooses each representation

Two independent vector workloads use both address outputs and additional independent instructions. Each includes the same source predicates, both encodings, their true dependencies and the frozen machine's per-engine capacities. Operand vectors enter in scratch. Each arm gets one worker and one deterministic unit. Each returned schedule runs on the frozen machine with all four Boolean histories, random remaining input bits, and checks on every observable output. These fixtures price the arithmetic and select operations with live inputs. The full programs above also pay for building their tables. [Driver](controls.py) · [Solver receipts](controls.json)

| Independent useful work | Original forced | Signed forced | Both available |
|---|---:|---:|---:|
| Five vector selects | 6 | 5 | 5, signed |
| Twenty vector FMAs | 4 | 5 | 4, original |

Every table entry has a matching lower bound. In the second workload a cumulative capacity constraint alone leaves the open model at incumbent 5 and bound 3 after 73,720 branches and 1.000022 deterministic units. Adding the implied inequality `capacity * makespan >= common_issues + original_issues * (1 - signed) + signed_issues * signed` for each engine gives 4/4 in 100 branches and 0.00004924 deterministic units. With six VALU slots, the 24 instructions in the original fit four cycles and the 25 in the signed arm require five. This exposes the choice's cost before the solver has assigned issue times.

## A layout limit for using the physical address as the carry

With one four-word record per deeper rank and a three-word target record two tree levels later, the physical cursor can contribute to the later address with integer multiplier three. Four adjacent deeper records use a 16-word tile. If each record also supplies the same three distinct field offsets, each of three residues modulo four is occupied throughout the tile. The four remaining words are four apart, so any three span at least nine words. A single eight-word VLOAD cannot supply the three distinct shallow payload words solely from those holes. This still holds with arbitrary load alignment and either order of deeper ranks. A separate shallow provider or multiple observations changes the premise. The Z3 model also admits three words in width nine and two in width eight. [Layout model](layout.py) · [Results](layout.json)

## Reproduction

The original full tapes and their fixed-graph bounds use the compiler at `cf6731c0`. After integration with main, the same joint and signed commands at `34ab8367` replayed in 898 and 901 cycles. Arithmetic lanes were 53,486 and 53,724, FLOW issues were 726 and 694, and both arms issued 95 STOREs. Each passed the frame and physical checks on both headers with both seeds. [Integrated full receipts](integrated-full.json)

Build the native Python extension with CP-SAT and expose it and the checkout on PYTHONPATH. Run from the repository root. The output arguments below name fresh task directories.

```sh
study=docs/research/signed-packet-digit
python "$study/compile.py" "$out/joint" joint
python "$study/compile.py" "$out/signed" signed
python "$study/compile.py" "$out/priced" signed --keep-muxes --complete-groups 16
python "$study/compile.py" "$out/aligned" aligned
python "$study/compile.py" "$out/assembled" joint --assemble-r6
python docs/research/compact-child-record/induction.py "$out/priced/ssa.json" --compact
python "$study/controls.py" "$out/controls.json"
python "$study/layout.py" "$out/layout.json"
for arm in joint signed; do
  for budget in 1 2; do
    python -m scripts.reschedule_kernel "$out/$arm/kernel.json" --hint original --both-headers \
      --workers 1 --cpsat-deterministic-time "$budget" --cpsat-mandatory-window-floor --seeds 0 \
      --save-kernel "$out/$arm/retimed-$budget.kernel.json" --json "$out/$arm/retimed-$budget.json"
  done
done
python "$study/retiming.py" "$out/joint" "$out/signed" "$out/retiming.json"
python -m scripts.lane_role_attribution "$paid/kernel.json" "$public/861.kernel.json" --seeds 123 9241
```
