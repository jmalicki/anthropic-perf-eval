# Selecting four lookup lanes with one control transfer

The paid 32-lane R14/R15 lookup takes **64 cycles with direct gathers, 58 with two-lane dispatch, and 55 with four-lane dispatch** when it competes with 80 LOAD issues. CP-SAT chose four lanes in the open model and proved 55. With the lookup constants already resident, both dispatch widths attain 48. The cost of forming the jump target is part of each comparison. [Reduced source contract](README.md) · [Measured programs and solver bounds](wide-lookup.json)

## Which programs can be combined

Each two-lane family selects two three-word records from a table. An earlier compiler pass promoted the selected children to scratch, so each case now executes two node XORs and four register copies. The new transformation takes two consecutive finite selections. When their register effects permit it, it combines one body from each family into a single bundle for every pair of control keys. Four nodes and eight children then fit in the machine's 12 scalar ALU slots. The existing hash and round 15 child consumer receive the same scratch ports. No memory staging is added.

The rule checks that the second body can read the same values before the first body's writes commit, that no destinations collide, and that the combined body fits each engine. It accepts total register operations and requires the original stages to have uniform transfers. The caller must prove the key mapping and preservation of any externally observable state. For a first pair key A and a second pair key B in 0 through 63, the new target is the family base plus 64A+B. The existing vector key setup is relocated and one vector multiply-add per group constructs the final targets. This uses two jumps per group in place of four. The code grows from four families of 64 cases to two families of 4,096 cases per group. On the paid four-group cut the open winner occupies 33,000 static bundle positions, including the reserved prefix and replicated work.

## What the solver chose

All columns measure the same live inputs and outputs through the round 15 mix. Each arm runs with one worker, seed zero and two deterministic units on each of two memory layouts. All 48 runs closed the gap. Each number below is both a feasible makespan and a proved bound for its fixed graph or the modeled union. Neither lookup needs the compiler to choose dispatch in advance.

| Other issued work | Constant setup | Fixed gather | Fixed two-lane | Fixed four-lane | Open |
| --- | --- | ---: | ---: | ---: | ---: |
| None, eight lanes | Resident | 22 | 20 | 19 | 19 |
| None, eight lanes | Paid | 23 | 22 | 21 | 21 |
| 20 FLOW, eight lanes | Resident | 24 | 26 | 24 | 24 |
| 20 FLOW, eight lanes | Paid | 24 | 26 | 24 | 24 |
| 80 LOAD, 32 lanes | Resident | 62 | 48 | 48 | 48 |
| 80 LOAD, 32 lanes | Paid | 64 | 58 | 55 | 55 |

In the last row, the two-lane and four-lane arms issue 116 and 109 LOADs. Widening eliminates eight target literals and pays for a shared radix. It changes FLOW from 21 to 13 and VALU from 86 to 91. The 109 LOADs alone require 55 ticks. The matching calendar proves that this is sufficient. On the seven-word layout the open model closed at 1.641 deterministic units. Under FLOW pressure the four-lane version ties gathers, which use a much smaller program image. The model optimizes cycles and leaves code-size ties open.

The verifier checks all 4,096 bodies of each product family against the lookup fields and the original value operands. Z3 checks the emitted prefix for all Boolean path bits and arbitrary table words. Disjoint case outputs allow the result to compose across families. Separately, the calendar checker verifies the source dependencies, control adjacencies, and engine capacities. Each selected calendar replays on the local and frozen Machines at seeds 0 and 67. The original and two-lane control witnesses also pass the existing whole-CFG symbolic checker. For each of the 22 four-lane witnesses, a factored symbolic check also executes the actual scheduled common instructions. It proves the final round 15 mix, all live inputs and background results, the jump targets, and unchanged memory for all allowed keys and arbitrary table and value words. This avoids enumerating the Cartesian product of successive families.

## When earlier dispatch wins

On an independent gain-and-bias classifier, fusing two four-way choices reduces the optimum from seven to six cycles when both selectors are available early. When bias decoding is on the critical path, the fused program takes eight cycles and the original takes seven. The open model selects the faster implementation in both cases. Both Machines replayed all 16 case pairs for each schedule. [Independent classifier study](../control-dispatch/case-fusion-classifier.md)

## Applying the same rule to a complete native program

The retained-table experiment already identified a legal register placement for the final eight-lane group of the ordinary 883-cycle program. Its four two-lane families copy their selected records into real scratch. The same register-case transformation combines adjacent families. The full-size test discovers the source operands at the control boundary and pays for the target with shifts and additions in existing temporary registers. It checks that every changed temporary is dead on entry to the retained suffix. The original Values and complete memory frame match for five seeds on each supported ABI.

| Fixed exterior with setup inserted serially | Simulated cycles | ALU | VALU | LOAD | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ordinary | 883 | 10,471 | 5,273 | 1,655 | 861 |
| Earlier retained-table dispatch | 899 | 10,523 | 5,275 | 1,654 | 862 |
| Rebuilt two-lane dispatch | 898 | 10,515 | 5,275 | 1,655 | 862 |
| Rebuilt four-lane dispatch | 897 | 10,517 | 5,275 | 1,655 | 860 |

All four use 95 STORE issues. At this single site target setup consumes the LOAD savings. The 897-cycle variant fills the FLOW budget for 860 but retains 52,717 arithmetic lanes, 1,117 more than the machine can issue in 860 ticks. Applying dispatch to this group alone cannot produce a contender. Sharing key and table setup across groups or removing address arithmetic elsewhere changes the calculation. The region comes from the verified native compiler tape. Its fixed placement is an experiment, independent of the generic register transformation. [Full issue counts, tape digests and physical replays](wide-full.json) · [Matched input construction](../native-dispatch-boundary-schedule/README.md)

The full-program comparison also reschedules the region between original ticks 845 and 874 under identical boundary conditions. Common work can move into any case provided every path has the required capacity. The prefix and suffix, existing scratch assignments and conservative memory order remain fixed. With one worker and a two-unit deterministic budget per arm, the open model selected the ordinary implementation and proved 883 for this choice set and exterior.

| Regional choice | Best region / lower bound | Full replay | Deterministic units consumed |
| --- | ---: | ---: | ---: |
| Ordinary | 29 / 29 | 883 | 0.570 |
| Earlier retained-table dispatch | 36 / 36 | 890 | 0.343 |
| Rebuilt two-lane dispatch | 34 / 34 | 888 | 0.499 |
| Rebuilt four-lane dispatch | 34 / 33 | 888 | 2.000 |
| Open | 29 / 29 | 883 | 0.016 |

### Why the forced four-lane run stopped one tick short of proof

The broad optimization model found 34 ticks and bounded the region at 33. To decide the missing tick directly, we kept the same four-lane instructions and re-solved that arm with a 33-tick horizon. CP-SAT proved infeasibility in **0.000525 deterministic units and zero branches**. Together with the 34-tick witness this proves **888 cycles** for the forced full-program region. A separate clock analysis shows what the tighter horizon exposes. Only three entry clocks can satisfy the precedence paths. Two force 210 scalar ALU issues into windows with capacities 204 and 192. CP-SAT also excludes the remaining entry clock. The reported zero branches include presolve. The solver output does not identify one propagator as responsible.

We checked the conclusion with a second exact formulation. Each possible issue tick has a Boolean, and cumulative Boolean indicators express whether the issue has occurred by each tick. A precedence with lag `d` becomes a by-tick implication. Engine capacities charge only the selected issue tick. At 33 this formulation also proved infeasibility, using 0.162 deterministic units and 8,157 branches. At 34 it found a schedule in 0.988 deterministic units, and all ten full physical replays measured 888. Here the ordinary cumulative model made the faster cutoff proof. The tighter question and the specified arm matter more than expanding the clock encoding. [Cutoff results and full-size receipts](wide-full.json)

### Removing a copy on the critical region

The reduced program already computes the node XOR inside each case. The full placement still copies the selected node to scratch and computes its XOR later. All eight hash state words reach the case boundary before the first jump, so the compiler can read those words directly inside the cases. Rewriting the eight copies into XORs eliminates the corresponding eight later scalar operations. The proof checks which scratch definitions reach each original reader. This matters because writing the original XOR destination too early can destroy another live value.

At the same two-unit deterministic budget, the fused four-lane arm **proves 33 ticks and replays at 887 cycles** (0.549 deterministic units). The two-lane arm stays at 34 ticks with or without XOR fusion. Given all the choices, CP-SAT keeps the ordinary program and proves 29 ticks for the region (883 for this exterior). The independent 880-cycle full-workload incumbent uses a different graph. [Consumer-fusion measurements](wide-full-consumer.json)

## Reproduction

Run from the project root with the project Python environment. Supply a fresh path for the measurement.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who wide-lookup --minutes 8 \
  --purpose 'Compare scheduling choices for finite register lookups' -- \
  python -m scripts.research.dispatch_wide_study --out "$OUT/wide-lookup.json"
```

To reproduce the full experiment, including the cutoff and the alternative clock encoding, use the two archived native inputs and the original placement evidence.

```sh
inputs=docs/research/dispatch-choice-schedule/full-inputs
PYTHONPATH=. python -m scripts.build_slot run --slot S --who wide-native --minutes 6 \
  --purpose 'Reschedule full native lookup and test the remaining cutoff' -- \
  python -m scripts.research.full_wide_finite_lookup \
  "$inputs/renamed-original.json.gz" "$inputs/retained-trial.json.gz" \
  docs/research/ssa-gather-fields/packed-placement-receipt.json \
  --width4-cutoff --out "$OUT/full"
```

The consumer-fusion comparison uses the same archived inputs.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who wide-native-consumer --minutes 6 \
  --purpose 'Compare direct case consumers across both dispatch widths' -- \
  python -m scripts.research.full_dispatch_consumer_fusion \
  docs/research/ssa-gather-fields/packed-placement-receipt.json "$OUT/consumer" --solve
```
