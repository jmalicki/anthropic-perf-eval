# Full bias selection for a two-bit packet carry

The native 895 rebuild has 32 depth-5 address groups, each with a
depth-3 carried address, one high-bit vector select, and two FMAs.
The first FMA is private to the second. The result feeds eight packet loads
and remains available to the later depth-8 carry. The optional full-bias
provider selects the entire two-bit offset before one FMA. Its output is the
same physical address, so the following access and carry retain the native
memory frame. `packet_address_full_bias_sites` records the selected round
and group pairs. The native configuration accepts it only for eligible
two-bit, index-backed, mirrored packet carries.

Let `P` be the earlier physical address, `M` the existing scale, `s` the
target record stride, `B` the rebased bias, and `h,l` the two true
Boolean branch bits. Both forms compute `P*M + B - s*(2*h+l)` modulo
2^32. The proof test enumerates the four branch pairs with symbolic 32-bit words. The
full form uses the original bias arms `B,B-2*s` and computes two additional
rebased biases once per selected round. That exchanges one FMA for two
FLOW issues at each selected group. A binary tree with two two-input
selects can expose at most three distinct constant leaves. For the
measured stride seven, four biases are distinct. Saving a FLOW issue
requires a different representation, an arithmetic arm or an independently
proved correlation in the two branch bits.

## Measured native rebuild

The count-provider search matched all 32 sites on the actual native 895,
SHA-256 `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23`.
It charges the original two shared biases as background and the two
extra offsets once via a shared setup literal. The count model treats the
observed rest of the issue footprint as fixed. This is a ranking
approximation because the native rebuild can change CSE, allocation and
placement.

The count optimum is 886 in that model. Four tied covers with 18–20 changed
groups recompiled to 910, 912, 914 and 915 cycles. The FLOW-only calendar
projection pins outside FLOW, branch readiness and the original load
edges, granting free bias preparation, scratch and VALU. Its optimum is
one group, with tied choices 19 and 20. Adding original VALU occupancy,
carried-address readiness and the actual new FMA reduces that envelope's
optimum to **zero**. The latter result rules out an in-place replacement
under the pinned calendar. It leaves the unrestricted native retiming
search open.

The ordinary rebuilds of groups 19 and 20 separately scored 896 and 938.
The group-19 build has one fewer FMA but issues two extra FLOW and two extra
LOAD slots, ten more arithmetic lanes in all, and the same number of STORE
slots. This is a whole-kernel footprint after CSE and scheduling.
Group 19 used 1,477 peak scratch words versus 1,533 for the 895 baseline.
The search retained 895 for throughput. The separate 896 witness is
available for experiments requiring its different allocation. Its kernel SHA-256 is `92d47e08076ad4cf55588d2a26e14fd565b6895221462c40c80594197cf8821a`. Strict frozen replay passed. Machine dataflow proved both header layouts, and separate temporal SSA equivalence proved all-input agreement with 895 on both layouts. It is not a
claim about the global cycle/scratch frontier. At a target of 860 with the
baseline FLOW footprint fixed, 14 global FLOW slots remain, which permits
at most seven substitutions before placement or preparation constraints.
That arithmetic is conditional and is not used to prune the native search.

## Reproduce

```sh
sh scripts/build_scheduler_rs.sh --release
out=$(mktemp -d)
uv run python -m scripts.emission_structure refine --budget 0 \
  --seed-plan docs/studies/stage1-full-packet-bias-896-plan.json \
  --execution-contract graded --out "$out/896-plan.json" --save-kernel "$out/896.kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$out/896.kernel.json"
uv run python -c 'import json,sys; p=json.load(open(sys.argv[1])); k="packet_address_full_bias_sites"; p.pop(k); p["build_options"].pop(k); json.dump(p,sys.stdout)' \
  docs/studies/stage1-full-packet-bias-896-plan.json > "$out/895-plan.json"
uv run python -m scripts.search_packet_full_bias "$out/895-plan.json" --out "$out/search"
uv run pytest -q tests/test_packet_full_bias.py
```
