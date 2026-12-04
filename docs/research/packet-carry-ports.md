# Trading round-9 address arithmetic against round-10 FLOW

The packed reserve compiler can emit the public 864's two-bit bias tree at a raw round-9 gather while retaining the native three-word D5 and D7 records. Selecting all 32 groups saves **244 arithmetic lanes** and adds 64 FLOW issues. A layout-specific round-10 recurrence removes 32 FLOW issues. The guarded build using that recurrence and 12 round-9 substitutions saves **92 arithmetic lanes** against the matched portable reserve build and executes in **885 cycles on either header**. The fastest guarded build used eight substitutions and ran in 883 cycles on either header. The 12-group tape issues 59 fewer arithmetic lanes than the verified straight-line 880, which remains the faster executable. [Packed 880 lineage](packed-pooled-880/README.md)

## Producer and consumer forms

For an earlier packet address `P`, the raw round-9 start is `M*P + B - 2*b7 - b8`, where the branch bits are one on the left. The normal carry selects one of two biases, uses a vector multiply-add, then subtracts the low bit. The full-bias form selects from four shared biases before the multiply-add. The change trades one vector arithmetic issue for two FLOW issues per selected group. Extension of the existing per-site option leaves the round-5 selections and round-7/8 readout in place. The public 864 uses the same four-way bias structure with a different packet placement and a scalar subtraction. [Public packet geometry](deep-record-spec.md)

The seven- and eight-word fixed windows use payload lanes six and seven respectively. On their matching layouts the pointer is `index + 1` and the next one is `2*pointer + true_parity`. Round 10 already needs the restored hash state to mix with the raw node. Computing the bit from that state supplies the multiply-add directly. Each specialized arm requires its explicit matching memory-layout contract. The portable carry still selects the header-dependent recurrence term on FLOW.

The guarded build shares the arms' 12 identical startup bundles in the 12-group run. The guard takes bit zero of the already loaded tree base and writes its predicate in reserved scratch. Base 7 takes the seven-word branch and base 8 falls through to the eight-word branch. The guard adds one scalar ALU and one FLOW issue on either path. The eight-word arm issues its exit jump in the last bundle, which has a free FLOW slot. Both paths add one cycle and use the original LOAD count. The executable contains 1,757 static bundles.

## Matched full-batch builds

All rows use height 10, batch 256, 16 rounds, and the original reserve scheduler and 32 round-3 address forms. The guard rows count the executed arm. All issue counts include setup.

| Build | R9 full-bias groups | Cycles | Arithmetic lanes | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Portable control | 0 | 883 | 52,655 | 10,471 | 5,273 | 1,655 | 861 | 95 |
| Portable | 8 | 893 | 52,611 | 10,019 | 5,324 | 1,657 | 877 | 95 |
| Portable | 32 | 937 | 52,411 | 9,019 | 5,424 | 1,656 | 925 | 95 |
| Specialized, either arm | 0 | 883 | 52,638 | 10,478 | 5,270 | 1,654 | 829 | 95 |
| Specialized, either arm | 8 | 882 | 52,594 | 10,466 | 5,266 | 1,656 | 845 | 95 |
| Specialized, either arm | 12 | 884 | 52,562 | 10,354 | 5,276 | 1,656 | 853 | 95 |
| Specialized, either arm | 16 | 887 | 52,530 | 10,202 | 5,291 | 1,656 | 861 | 95 |
| Specialized, either arm | 32 | 903 | 52,394 | 9,490 | 5,363 | 1,655 | 893 | 95 |
| Shared dispatch, seven-word path | 8 | 883 | 52,595 | 10,467 | 5,266 | 1,656 | 846 | 95 |
| Shared dispatch, eight-word path | 8 | 883 | 52,595 | 10,467 | 5,266 | 1,656 | 847 | 95 |
| Shared dispatch, seven-word path | 12 | 885 | 52,563 | 10,355 | 5,276 | 1,656 | 854 | 95 |
| Shared dispatch, eight-word path | 12 | 885 | 52,563 | 10,355 | 5,276 | 1,656 | 855 | 95 |

All 32 portable substitutions alone rule out 880 through their 925 FLOW issues. Specialization cuts that demand to 893 before dispatch. The 12-group dispatch fits the raw 880 capacities and has an arithmetic floor of 877. Its measured cycle count includes dependency placement and scratch allocation. These results measure the address graph and actual issue counts separately from scheduling quality.

The two-header proof checks each physical arm against its allocated SSA. It then checks equality against the portable control in the complete written footprint and all 512 written words for the matched benchmark header. The temporal proof normalizes the low-bit complement from the restored stage-5 hash using `(x ^ K) & 1 = (x & 1) ^ (K & 1)`. There were no unresolved traps. The 32-group portable arm passed this proof on both layouts, as did the selected 12-group specialized arm on each of its layouts. Both guarded tapes passed strict vendored grading and the protected frame at seeds 1, 7, 123 and 9241 on both layouts. The ordered instruction digests are `eea622e40ac2262e78083be5ca91aee04c7420bca432a05a828cb8b6f6cf424c` for the 8-group tape and `9f8ff3c674e3ec167b8657d821d91246c7e7b3f0d808d68686493936167b7a4d` for the 12-group tape.

## Reproduce

```sh
./scripts/build_scheduler_rs.sh --release
run=$(mktemp -d)
uv run --locked python -m scripts.research.packet_carry_ports "$run/tapes" --dispatch
uv run --locked python -m scripts.research.packet_carry_ports "$run/tapes" \
  --prove portable-full32 7-full12 8-full12
for n in 8 12; do
  sh scripts/check_upstream.sh --strict --kernel "$run/tapes/dual-full$n.kernel.json"
done
```
