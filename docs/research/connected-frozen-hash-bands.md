# Connected packet and hash regions in the frozen 880 tape

The compiler can absorb the scalar node mix into a complete eight-lane
hash. The new ALU operations write a compiler-allocated contiguous
vector, and the vector FMA reads that exact definition. A producer's
issue can follow any legal retained packet-word and state version.
It has no obligation to write the old prehash location. This switches
ownership of a physical interface between two compiled regions.

For D3 group 0, the solve relocates all eight prehash words from
894–901 to 1053–1060. It emits eight ALUs and eleven VALUs, and
certifies 96 generated word definitions. D4 group 0 can join it in the
same model. D3's eight lazy hash words are then internal to the joint
region, consumed by its own parity calculation and the generated D4
prehash XORs. The D3 bit vector still feeds the unchanged packet child
selection and remains an exact exterior requirement. In the two-round
witness all 16 prehash words move, 37 of 38 arithmetic encodings
change, and the 880-cycle full tape passes 32 original-memory and
reference replays. The packet VLOADs and child selectors are the
previously verified packet witness in this composition.

## All-depth census

Discovery distinguishes tail forms by matched operand signatures on
two full-traversal inputs. Physical word-version proof checks every
classified slot at actual width. The census covers 512 group-rounds,
12,206 arithmetic slots and 45,568 word definitions. Census counts
measure exact binding, independent of whether the compiler can
reschedule a group's frozen interface.

| Tail mode observed in the 880 tape | Groups |
| --- | ---: |
| Lazy hash and lazy parity | 350 |
| True hash repaired after the lazy XOR, lazy parity | 32 |
| True hash repaired after the lazy XOR, true parity | 64 |
| Lazy hash with no parity producer | 32 |
| True hash repaired after the lazy XOR, no parity producer | 28 |
| True hash repaired before the final XOR, no parity producer | 4 |
| Separate affine and shift taps with a masked-parity side path | 2 |

Depth 10 exports a lazy hash with no parity. Depth 15 has both
restore orders with no branch tap. Depth 14 groups 23 and 31 export
the split tail ABI. Other regions also export interior head and
middle nodes. Every actual outside reader is preserved, including
physical lanes that are mathematically irrelevant to an exterior
instruction's output.

The exact unpinning rule admits 62 of the 64 D3/D4 groups. D3 group 2
has a frozen FLOW reader at cycle 60 of prehash word 800. D4 group 20
has frozen FLOW readers at cycles 410 and 409 of words 950 and 951.
All three reads are lane 7 of retained VSELECTs, and all three lane-7
results have no readers. This proof still preserves all physical
operands of those instructions.
A contiguous FMA operand would inherit the original base from any
lane that stays pinned. These groups need the observed reads to join
the compiled region or a separate copy to each retained read. The
census also identifies the only scattered prehash vector, at D14
group 29, which needs an adapter or a wider producer ABI. Its one
outside prehash read is also lane 7 of a retained VSELECT with a dead
corresponding result. A separate
trace label counts prehash XORs recognized as raw/true or adjusted/lazy.
It does not treat every unidentified prehash producer as a simple XOR.

## Cumulative executable

An initial pass jointly compiles the hash bands for D3/D4 groups 0–7,
D8 group 0, and fused D14 group 23. It absorbs the mixes of 16 bands,
excluding D3 group 2 and D8 group 0. It emits 390 slots and proves
1,720 generated words. A second CP-SAT solve adds 14 disjoint bands
covering the remaining depths and tail forms. It emits 211 slots,
replaces 56 scalar lane slots with seven vector slots, and moves 122
lane operations to different issue cycles. Because the first pass
recompiles some previously generated packet XORs, those XORs count
only once in cumulative operation ownership.

The second tape covers 32 hash bands including both fused bands,
across all sixteen depths and all seven observed tail forms. It passes
the strict frozen correctness and speed suites and 32 independent
full-memory replays against each parent tape at 880 cycles. The
solver maximizes vector issue in each offered grammar. The stagewise
witness does not certify a maximum count of compatible regions.

A third pass appends D3/D4 groups 8–31 in 24 separate solves. Each
solve keeps the full serving tape as its exterior and certifies every
unchanged operand's reaching definition. All two-depth solves close.
A single 16-band trial reaches UNKNOWN at 45 seconds, so this pass
uses smaller overlapping frozen windows.

The final 880-cycle tape has **78 complete hashes and two fused
bands**. It covers every D3 and D4 group. It internalizes 63 prehash
mixes, including D14 group 23. All 504 generated prehash words move
to new scratch locations. The compiler links 31 D3→D4 hash-state
vectors directly across its own generated region boundaries. The
three disjoint hash passes emit 1,967 arithmetic slots (1,168 ALU,
799 VALU). The first verified witness moves 500 lane-operation issues.
The saved-plan rerun moves 501. D3/D4 group 21 selects the alternate
head XOR association and moves 32 lane issues in both runs. These counts
cover the hash passes. Some prehash issues were already emitted by
the packet compiler, so its count cannot simply be added.

The final tape passed the strict speed and correctness tests at
880 and matched the pinned donor's final memory and all reference
outputs on 32 held-out executions. Each stage records its typed
lowering plan and parent/result instruction digests. The
`verify_recorded_plan` entry point reapplies a plan and checks its
entire splice without CP-SAT. Independently solved optimal plans can
choose distinct scratch placements.

## Reproduce

Use a pinned `CAPTURE` and the [no-hint packet witness](frozen-packet-envelope.md)
as `PACKETS`. For the commands in the packet study, set `PACKETS=/tmp/ape-880-retimed-independent.json`. Keep
generated tapes in a task directory outside version control and use a
new path for each output.

```sh
uv run python -m scripts.research.frozen_hash_band --kernel "$CAPTURE" --census > census.json

# Minimal connected two-round witness
uv run python -m scripts.research.frozen_hash_band \
  --kernel "$CAPTURE" --input-witness "$PACKETS" \
  --band 3 0 --band 4 0 --couple-packet 3 0 --couple-packet 4 0 \
  --split-scalar --unaligned-temporaries --cases 32 --witness connected-two.kernel.json

# Use the shell arrays below with bash or zsh.
args=()
for depth in 3 4; do
  for group in {0..7}; do
    args+=(--band "$depth" "$group")
    if [ "$depth:$group" != 3:2 ]; then
      args+=(--couple-packet "$depth" "$group")
    fi
  done
done
uv run python -m scripts.research.frozen_hash_band \
  --kernel "$CAPTURE" --input-witness "$PACKETS" "${args[@]}" \
  --band 8 0 --band 14 23 --couple-packet 14 23 \
  --split-scalar --unaligned-temporaries --seconds 45 --cases 32 \
  --witness connected-eighteen.kernel.json > connected-eighteen.report.json
uv run python -m scripts.research.frozen_hash_band \
  --kernel "$CAPTURE" --input-witness connected-eighteen.kernel.json \
  --band 0 1 --band 1 0 --band 2 0 --band 5 0 --band 6 0 --band 7 0 \
  --band 9 0 --band 10 0 --band 11 0 --band 12 0 --band 13 0 \
  --band 14 31 --band 15 0 --band 15 28 \
  --split-scalar --unaligned-temporaries --seconds 45 --cases 32 \
  --witness connected-all-depths.kernel.json > connected-all-depths.report.json
uv run python -m scripts.research.frozen_hash_growth \
  --kernel "$CAPTURE" --input-witness connected-all-depths.kernel.json \
  --witness connected-80.kernel.json > connected-80.report.json
jq -e '(.solved | sort) == ([3,4] | map(. as $d | range(8;32) | [$d,.]))' \
  connected-80.report.json
sh scripts/check_upstream.sh --strict --kernel connected-80.kernel.json
PUBLIC_880_TAPE="$CAPTURE" uv run pytest -q tests/test_frozen_hash_band.py
```
