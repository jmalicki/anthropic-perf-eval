# Public joint packet portfolio

`--auto-joint-packet-portfolio` starts from the ordinary native band
chooser. It recognizes address forms in the emitted source, discovers
child routes through the native memory-lease proof and discovers mux
cohorts by their proved displacement. It compiles the coordinated choices
to price paid LOAD, FLOW and STORE issues. No catalog, input tape, older
clocks or site IDs need to be supplied. Legal paid variants are allocated
before the chooser scores them, and the ordinary layout stays available.
The chosen program goes through the usual native compiler entry.

The optional joint path requires a linked three-level packet band with
one recognized cover and child route per group. Separate address or
child plans and external graph-scoped bounds are incompatible with
automatic selection. The projection uses dates from a freshly compiled
ordinary schedule only to rank compatible reuse of the child bank. No
projected dates become issue constraints on the final placement. For
physical scoring, use greedy placement and scratch retiming as the sole
postpass. CP-SAT runs after the native comparison and certifies only the
chosen emission.

## Full ordinary input

The normal h10/b256/r16 comparison admits 23 of 24 paid catalog vertices.
The C/all-child/both-mux vertex could not allocate a 14-word packet window.
The soft/FMA placement under early splitting also refused a 14-word window.
These arms are recorded as refusals, and other verified arms stay available.

| Portfolio finalist | Native greedy | After physical retiming |
| --- | ---: | ---: |
| Ordinary fallback | 932 | 928 |
| Hard window, unrestricted mux master | 935 | 931 |
| Hard window, nonempty mux master, early splitting | 941 | 935 |
| Hard window, same nonempty master, late splitting | **889** | **889** |
| Soft window, unrestricted mux master | 1,007 | 1,007 |
| Soft window, nonempty mux master, late splitting | 972 | 969 |

The winning arm uses 32 B addresses, four dedicated child routes, and the
−4 displacement cohort. It goes from 956 to 889 cycles in native
justification, with 600 split vectors and 1,447 allocated live words.
All 13 attempted justification calendars are charged to this recipe,
including the 11 rejected for scratch. These deterministic native
heuristics do not invoke the CP-SAT solver.

The four joint masters each have a one-unit deterministic limit.
They consume 0.0699993, 0.0203986, 1.0000350 and 1.0000185 units.
Native child-lease discovery consumes 0.2875226 units, for **2.3779741**
between discovery and ranking. The calibrated placements and retiming
passes are native or Python scheduling heuristics. They are additional
work outside the reported CP-SAT deterministic time.

At matched final-solve settings the public CP-SAT entry accepts a complete
889 hint and returns **889/884** in 2.00087 deterministic units. The
option-off ordinary solver returns **932/885** in 2.00287 units and the
physical stage takes it to 929. The joint path therefore consumes about
4.378844 solver units including selection. Greedy and CP-SAT emit the
same ordered 889 instructions. Independent dual-ABI symbolic verification
matches 504 final written words, 13,097 loaded word pairs and 1,592 stored
word pairs per ABI. The four physical frame checks also pass.

The paid 889 program has 10,494 ALU, 5,305 VALU, 1,664 LOAD, 1,151 STORE,
and 846 FLOW issues. The independent endpoint certificate gives **886**
for this fixed-operation physical retiming family, including its
conservative memory chronology, and **885** with scratch dependencies
alone. Its four small endpoint solves are recorded separately. The CP-SAT
bound of 884 is for the selected native emission.

The h6/b104/r7 control uses an ordinary sibling layout without the linked
three-level band and the option retains its **219** physical cycles and
full frame. A second h8/b256/r9 control keeps its ordinary unlinked
descendant layout at 593.

## Reproduce from the compiler

```sh
common=(--index-form mirrored --select-bit-source path --merge-hash-stages
  --cached-select bits-flow --execution-contract graded --memory-contract frame-preserving
  --greedy-priority wavefront --greedy-barriers none --greedy-groups-in-flight 32
  --greedy-stagger-cycles 9 --greedy-load-priority final-last
  --pressure-inflation-threshold .95 --greedy-split-shift)
python generate_ssa_kernel.py "${common[@]}" --auto-joint-packet-portfolio \
  --use-greedy --physical-scratch-retime --save-kernel greedy.kernel.json --output-json greedy.ssa.json
python generate_ssa_kernel.py "${common[@]}" --auto-joint-packet-portfolio \
  --cpsat-workers 1 --cpsat-random-seed 0 --cpsat-deterministic-time 2 \
  --cpsat-probing-level 0 --cpsat-objective makespan --cpsat-makespan-rows floor \
  --cpsat-greedy-bounds policy-only --cpsat-greedy-alap-slack none \
  --cpsat-split-shift-hint --force-zero-gap --physical-scratch-retime \
  --save-kernel cpsat.kernel.json --output-json cpsat.ssa.json
```

For the ordinary fallback control replace `--auto-joint-packet-portfolio`
with `--auto-packet-band --auto-cached-pair-high`. Use distinct output paths.
