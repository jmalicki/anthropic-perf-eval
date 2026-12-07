# When can temporary memory banks share their addresses?

On the full eight-group compiler experiment, one shared bank minimizes address setup but takes 1,144 cycles. Five banks chosen from the compiler's own memory lifetimes take 1,049. That is eight cycles faster than using the same five banks in round-robin order. The five-bank alternatives have identical total arithmetic lanes, LOAD, FLOW and STORE counts. Scratch placement and issue order still differ. Every row below passed symbolic SSA dataflow checking and physical replay of the graded frame on two seeds and both header layouts.

| Whole banks | Owners | Cycles | Arithmetic lanes | LOAD | FLOW | Peak live scratch words |
|---:|---|---:|---:|---:|---:|---:|
| 1 | All together | 1,144 | 52,778 | 1,722 | 848 | 1,185 |
| 2 | Round robin | 1,066 | 52,803 | 1,722 | 850 | 1,164 |
| 4 | Round robin | 1,066 | 52,853 | 1,722 | 854 | 1,209 |
| 5 | Round robin | 1,057 | 52,878 | 1,724 | 854 | 1,228 |
| 5 | From live intervals | 1,049 | 52,878 | 1,724 | 854 | 1,228 |
| 8 | One per group | 1,051 | 52,953 | 1,726 | 858 | 1,310 |

All six rows issue 399 STOREs. Register routing of these eight groups takes 892 cycles and issues 111 STOREs. The existing compact source takes 885 cycles with its protected Tree, and the best previously replayed packed schedule is 880. These numbers concern different programs. [Matched sources and scope](README.md)

At a matched budget of 16 deterministic units, the fixed one-bank model finished at 1,144 cycles with lower bound 1,077. The five-bank placement finished at 1,049 with bound 1,047. Both runs stopped at the deterministic limit, consuming 20.17748 and 18.04280 units respectively. The bounds even permit arbitrary main-memory ordering. At a horizon of 1,076 or 1,046 respectively, the checked issue windows force two FLOW instructions onto one tick. The five-bank schedule therefore beats every fixed-binding retiming of the single-bank program by at least 28 cycles.

The placement stage identifies each bank's writes and its terminal reload on the compiler's initial eight-bank tape. Each group has two distinct epochs, one for the child and another for the pointer. Two groups may reuse one complete 24-word bank when their epochs are disjoint and retain their SSA memory order. A prior read can share a bundle with the next write because reads observe pre-bundle memory. CP-SAT minimizes the number of banks under those conditions. It used 0.000110 deterministic units at a one-unit budget and proved five optimal. Groups 24 through 28 conflict pairwise. The chosen five sets of owners are recorded in the receipt. Only the ownership sets enter the next compilation. The native compiler builds all address calculations again and chooses fresh clocks and scratch positions.

## Where the address work went

Counting actual round-5 scalar adds that copy a loaded packet word through zero finds 272 copies on the eight-group register tape. Of those, 256 copy one of the four pointer fields. The other 16 copy child fields. The bank tape eliminates all 272 copies; across the complete tape, its arithmetic falls by only 72 lanes because the other stages add a net 200. CP-SAT therefore needs the costs of both writing and reading the temporary, including constructing its address vectors, when it chooses whether to use a bank.

The all-register, 32-group tape issues 53,380 arithmetic lanes, including 1,040 such copies. Giving that program every one of the copies for free, and retaining the other issued work, leaves 52,340 lanes. Perfect pooling of twelve scalar and six eight-lane vector slots at 860 cycles supplies 51,600 lanes. Any transformation confined to these copies leaves at least 740 additional lanes to remove or transfer elsewhere. This accounting permits free moves and excludes changes to other instructions.

## Which parts of the all-bank graph could reach 860?

The native compiler declines physical placement for the all-32 compact graph with one or four banks. The four-bank failure asks for a 14-word scratch window for a round-4 packet select whose result supplies four XORs. Switching only round 4 to ordinary selects moves the refusal to a later 15-word window. With all strided selects disabled, a full eight-word VSTORE source exceeds the machine scratch limit.

The exporter can still price the four-bank SSA after dead-code elimination, before allocation. It has 6,124 full-width non-broadcast vector arithmetic instructions and 2,815 scalar XORs. These alone cost **51,807 lanes**, enough to require **864 cycles** even if every broadcast, scalar arithmetic operation other than XOR, select, load, store, literal and control instruction costs zero. The proof permits moving a full eight-lane binary operation between the scalar and vector engines. It covers this fixed set of meaningful arithmetic operations and assumes the charged vector operations compute all eight lanes. A rewrite that drops or fuses some lanes can cross this bound.

All 32 groups have already eliminated the round-7 gather FMAs. Rounds 5 and 9 each still issue 64 vector gather FMAs. Reducing one of those rounds from two to one per group would release 256 arithmetic lanes, before charging the replacement representation. The 207-lane deficit above already grants the other instructions for free; recovering 207 lanes alone on a real tape would give no schedule guarantee.

## Reproduction

Build the native extension from the integrated compiler commit in the [parent study](README.md). Run this study's driver with that compiler checkout as the working directory and its extension on PYTHONPATH. The register and eight-bank exports are the parent study's ordinary inputs. The placement consumes the banked compiler export. The reference program does not enter the estimator or the code generator.

```sh
python "$study/full.py" bank-mutable 8 "$out/one" --bank-count 1
python "$study/full.py" bank-mutable 8 "$out/five-round-robin" --bank-count 5
python "$study/full.py" bank-mutable 8 "$out/five-colored" --reuse-from "$out/bank8/ssa.json"
python "$study/full.py" bank-mutable 32 "$out/all-four" --bank-count 4 --emit-only
python "$study/arithmetic_floor.py" "$out/all-four/ssa.json"
python "$study/full.py" mutable-reg 32 "$out/mutable-reg-32"
python "$study/copy_funding.py" "$out/mutable-reg-32"
python -m pytest -q "$study/../../../tests/test_compact_bank_placement.py"
```

[Measurements and tape digests](bank-placement.json)
