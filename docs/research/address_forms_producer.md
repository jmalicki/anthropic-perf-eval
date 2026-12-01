# Address-form choice producer (three-bit packet addresses)

The round-3 address of each packet group, `addr = P * s + base` with `P = 4*b0 + 2*b1 + b2`, has three equal covers:

| form | ops | note |
|---|---|---|
| a | the emitted cover (2 FLOW selects + 2 multiply_add, or 3 multiply_add at FMA-form sites) | baseline; select-form a reads the broadcast of 3 |
| b | 3 FLOW selects of the offsets `base + 2ks` + 1 multiply_add | |
| c | 1 FLOW select + 2 multiply_add (`t = 2*b1 + b2`) | |

- **Identities:** mod 2^32 for symbolic base, stride and Boolean bits, proved by `verification/address_form_templates.py` (Z3).
- **multiply_add:** never shiftable, since the scalar ALU has no multiply_add.

## Build option

- `address_forms` (CLI `--address-forms JSON|path`, plan key `address_forms`; recorded in `run_options`) maps the address op's destination VReg id to `a`, `b` or `c`.
- Absent or `{}`: the program is untouched. The 902 plan stays byte-identical (digest 402c697e…), and so does all-`a`.
- Transform: `scheduler_rs/src/kernel_builder/transform/address_forms.rs`. It runs after every transform and after the late packet-address reuse, so the address's readers (8 VLOAD lanes, the carry) are final.
- The address op is replaced by the chosen cover into the SAME destination. The old cone is removed by dead-code elimination unless something else reads it.
- Refusals: an unknown key or form.

Measured on the 902 plan, `scripts/study_bank_pointer.measure`:

| forms (groups 0-31) | simulator cycles | digest |
|---|---|---|
| absent / all a | 902 | 402c697e… |
| `aabbbbbbbbbbbbbbbbbbbbbbbbbbbbbb` | 897 | 7ef97000… (= l5's verified 897) |
| `cbccccbbbbbbbbbbbbbbbbbbbbbbbbbb` (P1) | 898 | 90056b12… |

All of these pass `check_upstream --strict`, `kernel_dataflow` (PROVED, 7/8-word) and `ssa_equivalence` against the baseline (PROVED, both headers).

## Producer (`scripts/address_forms_producer.py`)

- `match_sites(d)`: a structural matcher over a scheduler output JSON. A multiply_add qualifies when it has 8 lane VLOADs and P is read only by it. P must be a function of three `x & 1` leaves that equals `4*b0 + 2*b1 + b2` for all 8 assignments (32-bit, exhaustive). No rounds or groups are assumed. On the 902 emission it finds 32 sites (30 select-form, 2 FMA-form).
- `fold(inst, sched, d)`: in a `solver.count_bounds.from_ssa.cut` instance, turns each matched cone into ONE site `ssa:<address id>` (cohort `three_bit_address`, baseline `a`, alternatives a/b/c with per-op engines, words and preds). The broadcast of 3 becomes setup `bcast3` (active iff some site picks a) only when that is exact:
  - it is in the cut;
  - its prerequisites are pinned and carry no scratch value (v1 setup has no inputs);
  - every reader is a folded baseline cover.

  Otherwise the window keeps it as fixed work or as a pinned input. The source placement is carried over and re-validated with `validate`.
- `materialise(choices, d)`: `{site: enc}` becomes `{"address_forms": {dest: enc}}`.
- `implements(scheduler, encoding, baseline)`: checks that a materialised build lowered each site as selected (template shape, plus `run_options.address_forms`).

## Scoped Stage 1 and Stage 2

For an eligible baseline scheduler JSON, run:

```sh
python -m solver.count_bounds solve baseline.ssa.json --window START:END \
    --address-forms --out address-selection.json
```

The window cut discovers the address sites structurally and keeps its other supported choice
sites. Stage 1 may prove restrictions from a locally validated upper bound. Stage 2 chooses
from the resulting alternatives, with all unproved choices open. The output includes
`address_build_options` when the Stage 2 schedule validates. Supply that mapping to the compiler
with the original emission options and check the rebuilt result and its schedule independently.
The mapping encodes only the chosen addresses. Other joint choices and exact issue times are
still in the Stage 2 schedule. The pinned-window certificate applies only to this model.

An alternative may use definitions within the window and earlier definitions live at entry
in the source. The cut accepts latency-one memory ordering from stores. It refuses touching latency-zero edges,
split shifts, and free SelectChoice sites without a precomputed delta. The archived 902 emission
has all three of those unsupported features. The options used to recompile the archived 897
sequence were supplied for regression verification.

The setup interface can encode release times. It cannot encode a read of a live input.
A shared broadcast with only folded readers can become optional setup if its predecessors
are pinned and carry no scratch words. A broadcast that reads a scalar input or another
window site stays fixed with its dependency and scratch lifetime. An earlier broadcast
remains a pinned input. Distinct optional broadcasts receive distinct setup names.

`replay.implements` supports address choices when given the baseline scheduler JSON. It checks
the selected forms against the replacement's stable destination VRegs and rejects out-of-scope
address replacements.

## Historical fixture checks

An earlier acceptance run on the registered `iso4.json` fixture validated the oracle and
greedy-bound checks. Its chosen address vector `aabb` compiled to 901 cycles on the original
902 plan, with all four selected sites checked and dataflow proved. That fixture allows
multiply_add to shift to scalar ALU and is looser than this machine. The address templates in
the structural producer never mark multiply_add shiftable.

## Compiler reproduction of the 897 and 895 witnesses

With the execution-contract and address-form changes both present, run
`python -m scripts.verify_address_execution_contracts --out PATH` using the project environment
with the rebuilt scheduler. The script compiles the original 902 plan twice with the witness's
supplied choices, then runs the strict frozen upstream suite, both-layout simulator checks and
the symbolic kernel dataflow check. It saves both compiler outputs and prints the report.

| Execution contract | Simulator cycles | Peak scratch words | SHA-256 of saved kernel |
|---|---:|---:|---|
| Per-yield wrapped | 897 | 1,533 | `d948b073fc60b05b97c3b83c506a56f6c4a26a84ce7f814b98c628b47e5bf471` |
| Graded | 895 | 1,533 | `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23` |

The wrapped build is byte-for-byte equal to the decompressed archive. The graded compiler
build emits the same 895 body bundles through its graded execution contract. Both passed all
strict upstream speed thresholds and the kernel dataflow proof on the seven- and eight-word
layouts. The solver's ability to choose the full witness vector remains unverified.
