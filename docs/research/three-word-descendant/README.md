# D7 addressing without a fourth D5 record word

The 883 reserve recipe uses a contiguous three-word D5 record. Its physical address is an affine function of the traversal rank with odd stride three. The existing native two-bit carry can therefore derive the ordinary raw D7 pointer by multiplying the D5 address by `4 × 3⁻¹` modulo 2³², then applying the two new path bits and the difference between address bases. The native plan below removes the entire D7 packet table. D5 remains unchanged.

| Full native program | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original reserve, D7 record and D8 child from the same visit | 883 | 52,655 | 1,655 | 861 | 95 |
| D7 raw start from D5 affine pointer; continue raw through D10 | 973 | 52,688 | 1,860 | 830 | 47 |
| D7 raw start from ordinary index; continue raw through D10 | 966 | 53,684 | 1,858 | 763 | 47 |
| D7 raw start from ordinary index; use the reserve R9 start | 964 | 54,214 | 1,860 | 699 | 47 |

Reusing the existing D5 pointer saves 996 arithmetic lanes against the ordinary raw-pointer start. It uses two extra LOAD and 67 extra FLOW. Comparing to reserve, the additional raw D8 visit brings the LOAD count to 1,860, which requires at least 930 cycles at two LOAD issues per tick. All measured programs returned the complete values and protected frame on both headers for seeds 1, 7, 123 and 9241.

| Frozen one-group cone | D5–D7 fixed optimum | D7–D9 fixed optimum |
| --- | ---: | ---: |
| Original reserve | 23 | 18 |
| Affine raw start from D5 | 17 | 22 |
| Ordinary raw start from index | 19 | 33 |

Each bound equals the fixed-instruction CP-SAT schedule. The incoming live-outs are supplied by that tape's actual full execution. The reducer retains both arms and checks each scheduled write on frozen seeds 123 and 9241. The solver used one worker and a budget of two deterministic units per row. The full-program LOAD counts include the work outside these warm cones.

## Dense interleaving with an adjacent low-bit read

Consider one D5 subtree's four D7 records. Each has three independent payload words, which fill a dense 12-word cell. An alternative encodes the second path bit into adjacent VLOAD starts. With high-bit displacement `G`, the four starts are `0, 1, G, G+1`. The D7 root and two D8 child fields each occupy a fixed physical lane of the eight-word VLOAD. Fix the first field to zero up to translation and enumerate all positive displacements and physical field triples. CP-SAT and an independent exhaustive enumeration agree on exactly one geometry, `G = 6` and fields `{0,2,4}`. CP-SAT proved complete enumeration in 0.00004015 deterministic units.

The same address form permits one raw D7/D8 visit per item. However, the two native low-hash forms `b = hash & 1` and `b−2 = hash | −2` have displacement two. A single vector select between those forms cannot supply displacement six; shifting the shared origin cannot change that difference. The minimum distance between the two D8 payload roles is now two words, so the incumbent's adjacent-pair overlapping load readout also needs to change. This result covers the stated dense cell and fixed physical fields. It leaves other fields, paid setup and additional instructions open. [Exact packing model](layout.py)

## Reproduction

The native variants start from [the 883 plan](../../studies/stage1-graded-883-plan.json). The driver matches the original R3 forms by group and preserves the original reserve issue policy. Invoke it in a build slot. To check the geometric enumeration use a solver slot.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who no-sidecar --minutes 2 --purpose 'replay full no-sidecar raw D7' -- python docs/research/three-word-descendant/replay.py /tmp/three-word-raw --variant affine
python -m scripts.build_slot run --slot S --who dense-d7 --minutes 1 --purpose 'enumerate compact unit-low-bit cells' -- python docs/research/three-word-descendant/layout.py
```
