# Two coefficient windows for paired affine arms

In the graded 895 program, 512 vector XORs each join two singly used affine arms of the same eight-word input. On lane `i` the two expressions are `m0*x[i]+b0` and `m1*x[i]+b1`, computed modulo 2³². An odd lane can exchange both pairs of coefficients because XOR commutes. Two arrays with entries alternating between each pair of multipliers and biases then supply both vector FMAs. The first FMA reads the eight-word windows at offset zero and the second reads the windows at offset one. The pair needs 18 coefficient words. The original four uniform broadcasts occupied 32 words. The two FMAs and their join still execute at every site.

The structural matcher accepts pairs with one common variable, four constant operands and no reader of either arm except the XOR. It also checks native scalar lane aliases. The physical adapter requires private coefficient broadcasts and literal producers, and a unique physical slot for every changed operation. An independent bit-vector regression checks both parities for four arbitrary coefficients and an arbitrary 32-bit input. A subtraction join supplies a counterexample. [Provider and constructor](../../solver/count_bounds/affine_constant_views.py) · [Proof and regression cases](../../tests/test_affine_constant_views.py)

## Evidence from public programs

On frozen seeds 123 and 9241, each tape executed 512 vector FMAs per phase. The tracer matched all 8,192 individual affine arms to the reference operands and checked the final values. The addresses below give the multiplier and bias vector bases for the two phases on both seeds.

| Tape | Phase starting with multiplier 33 | Phase starting with 16896 |
|---|---|---|
| Native 895 | 65 and 201, uniform lanes | 121 and 81, uniform lanes |
| Public 861 | 42 and 52, alternating lanes | 41 and 53, alternating lanes |
| Public 864 | 0 and 9, alternating lanes | 1 and 10, alternating lanes |

These four native broadcasts are one part of the 38 versus six broadcast gap. Another two native broadcasts feed only scalar readers on that schedule. Their input scalars are both clobbered in the issue cycle of their respective broadcast. Extending each scalar producer's destination into an unused scratch word for the eight scalar adds removes those broadcasts. With `--reuse-resident` the adapter reuses a disjoint, uniform vector only when it can establish all the lane values at the broadcast and at every reader. A regression overwrites one candidate lane between producer and reader and checks that substitution is refused. Under its expression model the 895 tape yielded no such resident replacement. The scheduler's existing CP-SAT all-shifted broadcast-elision rule covers a related preallocation choice. [Public trace](../../scripts/research/trace_public_affine_views.py) · [Scalar carrier and residency check](../../scripts/research/broadcast_carriers.py)

## Verified native costs

Both shared constructors fit before the original first use on the 895 parent. CP-SAT chooses 18 literal writes among the free issue slots. An ALU may use an existing provably constant scalar or a stripe word initialized in an earlier cycle. Every use of a LOAD or FLOW immediate and every scalar arithmetic instruction is charged. Four private original scalar literals (two LOAD, two FLOW) and four broadcasts retire. The remaining scratch word addresses are compacted in order, so surviving contiguous vector views stay contiguous. The complete kernel is verified against its original SSA and replayed on both benchmark layouts.

| Graded 895 variant | ALU | VALU | LOAD | FLOW | ALU + 8×VALU | Addressed words | Cycles |
|---|---:|---:|---:|---:|---:|---:|---:|
| Uniform | 10,614 | 5,332 | 1,684 | 846 | 53,270 | 1,533 | 895 |
| Uniform, two scalar substitutions | 10,614 | 5,330 | 1,684 | 846 | 53,254 | 1,535 | 895 |
| Alternating, arithmetic objective | 10,628 | 5,328 | 1,684 | 846 | 53,252 | 1,528 | 895 |
| Alternating, at most one constructor LOAD | 10,629 | 5,328 | 1,683 | 846 | 53,253 | 1,528 | 895 |
| Arithmetic objective and two scalar substitutions | 10,628 | 5,326 | 1,684 | 846 | 53,236 | 1,530 | 895 |
| LOAD ceiling and two scalar substitutions | 10,629 | 5,326 | 1,683 | 846 | 53,237 | 1,530 | 895 |

All variants issue 1,087 stores. Addressed words mean one plus the highest scratch address in the physical tape. The constructor exchanges one ALU slot for one LOAD between the two observed choices. The provider count model retains uniform and alternating as exact ties at 888 for the shared fixed parent. Its typed inputs are the running vectors and its outputs are the joined vectors. It charges the constructor once across all 512 uses. That model gives an issue-count lower bound for these physical recipes. A whole-schedule makespan witness comes from physical replay.

On a different compiled 897 parent with one terminal packet consumer disabled, the same structural family matched all 512 pairs. The constructor solve excluded the zero-extra-bundle prefix under its scalar instruction and free-slot constraints and found a one-bundle setup (11 ALU, five LOAD, two FLOW). That candidate verified at 898 cycles and 1,522 addressed words. A different allocation, an existing vector constructor, or a change to other prefix operations can change this result.

## Reproduce

```sh
uv run python -m scripts.verify_address_execution_contracts --out artifacts/address-contracts
base=artifacts/address-contracts/graded
uv run python -m solver.count_bounds.affine_constant_views "$base.kernel.json" "$base.ssa.json" \
  --use-recipe docs/studies/affine-views-895-arithmetic.json --out artifacts/affine-arithmetic.kernel.json
uv run python -m solver.count_bounds.affine_constant_views "$base.kernel.json" "$base.ssa.json" \
  --use-recipe docs/studies/affine-views-895-load.json --out artifacts/affine-load.kernel.json
uv run python -m scripts.research.broadcast_carriers artifacts/affine-arithmetic.kernel.json "$base.ssa.json" \
  --out artifacts/affine-scalar.kernel.json
sh scripts/check_upstream.sh --strict --kernel artifacts/affine-scalar.kernel.json
uv run python -m pytest -q tests/test_affine_constant_views.py
```

Omit `--use-recipe` to run the CP-SAT constructor search. Add `--max-constructor-loads 1` for LOAD relief and `--compare-covers` to solve the typed issue-count comparison. A saved recipe binds the source and result instruction digests and carries the actual 18 setup writes. Replay checks available input words, issue limits and each required lane value before checking full-kernel dataflow and simulation. To inspect a public tape, run `uv run python -m scripts.research.trace_public_affine_views artifacts/public-kernels/861.kernel.json` or pass the archived 864 tape.
