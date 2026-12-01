# Reversible frozen7 frame repair for public 864

The pinned straight-line 864 donor runs in **903 cycles** with whole-frame
restoration. The original donor operation calendar is unchanged relative to its
entry. Six prefix bundles construct address and decode constants. The wrapper
coissues during the donor and appends 33 restore bundles.

The frozen7 memory has a 7-word header, a 2,047-word tree, 256 disposable
indices, and 256 input/output values. Static analysis proves the donor
definitely writes 518 protected words in `[0,518)`. The first protected write
is at donor PC 33. The last possible donor touch is PC 749 for 507 words,
PC 779 for three words, and PC 849 for eight words. In the index array the
donor can access only `[2054,2062)`, and every possible index read follows a
definite write. The recovery uses no index storage.

| Protected originals | Recovery |
|---:|---|
| 7 | Generate the fixed frozen7 header literals |
| 388 | Undo a permutation and, where present, constant XOR on surviving memory copies |
| 117 | Load donor copies during the tail before they are overwritten |
| 6 | Copy expiring encoded values from donor scratch into unused scratch |

At donor exit the 388 tree originals have 438 exact memory copies. Of those
originals, 385 have an XOR-encoded copy, 14 have an unencoded copy and 11
have both. There are no single-word raw or constant-XOR donor scratch
survivors at exit. At the first vacant LOAD slot, donor PC 834, 117 of
the 123 exit-missing originals remain recoverable in memory. Six
earlier scratch copies cover original addresses `[8,14)`. Six repair
ALUs preserve those values before donor scratch reuse in donor PCs 676,
679, 685 and 698.
No prefix input loads are needed.

## Analysis and scheduling

Forward execution attaches an original memory word and a 32-bit XOR mask
to each recognized representation. Moves and known XORs propagate the tag.
A dynamic read retains a tag only if every possible location supplies
the same tag. An independent finite-set domain overapproximates addresses and
rejects unresolved address bounds or possibly zero divisors. The pass uses
the pinned ISA operations and the frozen7 entry shape. It derives the
locations, mask, source lifetimes and overwrite deadlines from the tape.

The schedule loads 27 expiring and 64 surviving windows with VLOAD.
The expiring windows issue between donor PCs 834 and 857. The schedule
uses the donor's 40 available LOAD slots and issues the other 51 after
the donor. The six early taps and the repair address bank use scratch
untouched by the donor. The donor has 235 such words, all in `[1301,1536)`.
Additional packet and restore buffers use physical words released by the
donor. The recovery acquisition buffers occupy 728 scratch words and the
restore buffers occupy 630, including padding for ordered vector gathers.
The highest scratch address touched by repair is 1530 of 1535.
Each restore is an eight-word VSTORE from a contiguous bank of
decoded originals. The last restore window overlaps two destinations
with the preceding window, and the two stores issue separately with
identical values for the shared words.

The scheduler forbids any repair scratch write that would overwrite a
simultaneous donor definition or a value live across that bundle. It
also waits until after the donor's last possible access to every restore
destination. When a destination still holds a recovery source, the
restore waits for the source VLOAD. That LOAD and the restore may issue
together because the ISA reads memory before committing stores. The
whole patched tape is then reinterpreted and every protected word is
checked against its exact entry tag or header literal. These checks
establish frame preservation and donor side-effect equivalence on the
analyzed frozen7 domain. The output values are checked separately
against the frozen reference.

For this fixed donor calendar and gather lowering, the 33-cycle suffix
meets a store-capacity bound. Every restore group has an added ALU or
VALU gather that depends on a repair LOAD. The first free donor LOAD slot
is PC 834 and the first later arithmetic vacancy is at PC 861. All
later donor STORE slots are occupied. The suffix therefore needs to
issue all 65 restores at two stores per cycle. The prologue, alternative
layouts or recovery graphs, other ABIs, and joint donor/repair
scheduling have separate costs.

| Added issue | Prefix | Coissued | Suffix |
|---|---:|---:|---:|
| ALU | 3 | 34 | 327 |
| VALU | 18 | 11 | 154 |
| LOAD | 10 | 40 | 51 |
| STORE | 0 | 0 | 65 |
| FLOW | 5 | 0 | 0 |

## Reproduction

Run from the worktree root with Python 3.11 or newer and the existing
locally pinned 864 capture. The recipe checks the archive manifest digest
before processing the tape.

```sh
python3.11 -m scripts.research.public_864_frame "$CAPTURE_864" \
  --emit artifacts/reversible-frame/temporal-903.kernel.json
sh scripts/check_upstream.sh --strict \
  --kernel artifacts/reversible-frame/temporal-903.kernel.json
```

Use Python 3.11 or newer on PATH for the strict harness. The generated
kernel is a local ignored artifact. Its SHA-256 is
`67df59dc16eed709eb29a19b7abd10903da1dd0b1adbce9be84b81cc75f68abe`.
The strict run passed the vendored integrity checks, correctness tests and
all eight speed tests at 903 cycles. The stronger frame test passed 132
replays at 903 cycles, using 66 seeds with standard memory and with all
256 initial index words perturbed. It checked access permissions, the
complete header and tree, and the 256 reference final values.

A simpler point of comparison reaches 909 cycles by holding the 123
exit-missing words in donor-untouched scratch from entry and using only
the 388 exit-surviving locations for recovery. That result passed the
strict harness and 132 stronger-memory replays.
