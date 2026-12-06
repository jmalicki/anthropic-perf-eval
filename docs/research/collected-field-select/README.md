# Select between collected packet fields

`--transform collected-field-select-delta` offers the existing native
`SelectChoice` encodings for a Boolean select of two assembled packet
columns. The pass follows literal-zero copies and adds of the immutable reserved
zero to their source fields.
Each lane's two fields must come from the same VLOAD, and the
[correlated field proof](../uniform-vload-fields/README.md) must give
one common nonzero 32-bit displacement across all eight lanes. In that case
the FMA arm computes `bit * (true - false) + false`, using wrapping word
arithmetic. The FLOW arm uses the original operands.

`--transform collected-field-select-fma` commits the same proof to ordinary
VALU SSA before scheduling. Dead-code elimination can then drop the unused
column if it has no other readers. Each distinct displacement costs one shared scalar LOAD literal and vector
broadcast. In the open menu both columns' SSA producers remain materialized,
including the column the direct FMA does not read. Packet reads stay in place
under both transformations.

The Rust controls replay the entire memory image on both header layouts,
including with true and false lanes in the same bundle. Negative controls
cover a mismatched lane displacement, a predicate that can be greater than
one, a zero-valued copy with a faulting ancestor, and a constant menu that
would materialize the wrong mask. The closed and open menus use one CP-SAT worker, seed 0, one
deterministic unit per solve, LOAD constants, and VALU shifting disabled.
The open test also fixes the native FMA encoding in a separate solve to
exercise that lowering and its scratch lifetimes.

| Reduced CP-SAT arm | Optimal cycles | Physical ALU issues | Deterministic time |
|---|---:|---:|---:|
| Original | 13 | 24 | 0.014549 |
| Forced ordinary FMA | 14 | 16 | 0.003106 |
| Open menu | 13 | 24 | 0.021507 |
| Open menu fixed to FMA | 14 | 24 | 0.005038 |

The open comparison uses one CP-SAT model with both encodings available.
The fixed-native-FMA row retains all eight unused scalar copies.

## Whole kernel

[`compare.py`](compare.py) compiles the staged D3/D5/D7 layout through the
normal 16-round, height-10, batch-256 compiler. It starts from the archived
883 plan's settings and gives round 7 the two staged half-anchor fields.
The comparison disables R9 carry that requires the separate region-aware
pointer pass and leaves three-bit address forms at their ordinary compiler
definitions. This is a distinct configured kernel. Typed dataflow and both
ABI replays use the generated tapes. The graded contract observes final
Values and permits overwrite of the staged Tree and Indices words.

Run from the repository root with a CP-SAT-enabled scheduler extension
built from this checkout.

```sh
for arm in original forced open; do
  PYTHONPATH=. python docs/research/collected-field-select/compare.py \
    --arm "$arm" "/tmp/collected-field-$arm-greedy"
  PYTHONPATH=. python docs/research/collected-field-select/compare.py \
    --arm "$arm" --deterministic-time 1 "/tmp/collected-field-$arm-cpsat"
done
```

| Greedy arm | Cycles | Peak live words | R5 scalar column copies | R5 packet VLOADs | R7 encoding |
|---|---:|---:|---:|---:|---|
| Original | 914 | 1,362 | 512 | 256 | 32 VSELECTs |
| Forced ordinary FMA | 915 | 1,209 | 256 | 256 | 32 direct FMAs |
| Open menu | 914 | 1,366 | 512 | 256 | 32 VSELECTs |

The forced tape issues one scalar LOAD of `-6` and one vector broadcast for
the 32 FMAs. The open greedy tape retains the scalar literal issue and skips
its unused vector broadcast. The forced tape's net physical ALU count drops
from 10,867 to 10,835 because the greedy scheduler also changes VALU shifts.
The subtraction avoided by the direct FMA is a possible encoding cost.
The measured original tape selects VSELECT at every rewritten site.

The whole-kernel CP-SAT probes used one worker, seed 0 and a cap of one
deterministic unit per arm. All returned `Unknown` without an incumbent.
Consumed deterministic time was 1.000661 original, 1.011547 forced and
1.001819 open. The [receipt](receipt.json) records the actual deterministic
times, the declared graded contract and separate digests for each kernel
file and instruction tape.
