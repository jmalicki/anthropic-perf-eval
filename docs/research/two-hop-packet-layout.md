# Two one-FMA address hops in 63 words

CP-SAT found a three-level layout for the D3, D5 and D7 packet roots and their children. All three use the same fixed field positions. The twenty-one records in each tile use exactly 63 words. Across all eight D3 ancestors this accounts for 504 independent tree words. Every lookup is one VLOAD per item. The address transitions from D3 to D5 and D5 to D7 each use one vector multiply-add.

## Which operations buy the fit

Let the high and low mirrored branch bits of each hop be `h,b` (one means left). With an incoming physical pointer `P`, the new pointer is `P + step[h] * factor[b]`.

| Hop | Steps for high bit 0 and 1 | Factors for low bit 0 and 1 | Per group, given high predicate and low lazy hash |
|---|---|---|---|
| D3 to D5 | 9, 24 | −1, +1 | One AND, two VSELECTs and one FMA |
| D5 to D7 | −3, +3 | −2, −1 | One OR, one VSELECT and one FMA |

The low hash OR with −2 directly supplies the second factor. The extra VSELECT at the first hop converts a true Boolean to ±1. The address setup requires the step and sign constants to be live. The standalone probe materializes all seven distinct vectors from scalar literals and broadcasts. Producing the initial D3 pointer, the high predicate, staging payloads and scheduling the consumers still need a compiler lowering.

The D3 root window is centered at tile offset 30 in the forward readout. Its four D5 windows start at offsets 6, 21, 39 and 54. The four D7 windows around each D5 start at relative offsets −6, −3, +3 and +6. All 21 window starts are distinct multiples of three from 0 through 60. Keeping the two factors at −2 and −1 at both hops makes the dense tile infeasible. CP-SAT proved the control infeasible in 0.050782 deterministic units and minimized the number of extra sign selects to one in 0.158782 units. The model covers three-word records on triple-aligned coordinates with one common pair of signed steps per depth.

## Two physical readouts

At pitch 63 the forward window reads the children at offsets 0 and 1 and the root at 2. The last VLOAD reads five additional words inside the available image. At pitch 64 the forward window would overrun the frozen image. Starting each window five words earlier instead exposes its root at 5 and children at 6 and 7. The first VLOAD reads five protected words and the staging stores touch none of them. In both cases the table base tracks the runtime index base.

| Tile pitch and readout | Frozen seven-word header read span | Eight-word header read span | Written payloads |
|---|---|---|---:|
| 63, forward | [2054, 2563) | [2055, 2564) | 504 |
| 64, backward-shifted | [2049, 2565) | [2050, 2566) | 504 |

The executable probe assigns each tree node a unique payload and stages all 504 through machine loads and stores. It computes both incoming address vectors from the branch digits on each machine, then issues actual VLOADs using those computed pointers. Each of the four runs checks all three fields at all three levels for each of the 128 paths (384 VLOADs). It compares every unleased memory word against the original image.

## Continuation to the raw tree

At pitch 64, successive D3 tiles advance by the same 64 words as successive D9 subtrees. The 16 D7 starts inside each tile are permuted. For a fixed D5 parent, the physical increment from flipping the last branch bit has opposite signs on the two high-bit arms. Its corresponding ordinary heap increment has the same sign on both. Consequently no common affine coefficient maps the D7 pointer directly to the ordinary consecutive D9 prefixes on both arms: modulo 2³² it would have to map both +3 and −3 to the same ±4. The D9 continuation must account for that information. Kernels that terminate after the D7 or D8 payloads have no such continuation. No full-size cycle result follows from these address and readout checks.

Run the search and the paired interpreter probes with the repository environment.

```sh
uv run python scripts/build_slot.py run --slot S --who two-hop-layout \
  --purpose 'Select two packet-address hops' --minutes 2 -- \
  uv run python -m scripts.research.two_hop_packet_layout --deterministic-time 5
```
