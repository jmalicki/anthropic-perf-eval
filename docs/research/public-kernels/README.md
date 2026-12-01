# Public kernel provenance and local replay

Four public instruction streams can be reproduced locally and checked against the unmodified frozen grader. The repository contains the [manifest](manifest.json), decoder, hashes and analysis, **not** the third-party source files or instruction tapes. `artifacts/public-kernels/` is an ignored, repository-local cache: it survives fresh turns and does not depend on a temporary worktree. A clone starts with that cache empty.

| Program | Author and pinned builder | Decoding | Raw source SHA-256 | Canonical emitted instruction SHA-256 |
|---|---|---|---|---|
| 861 | [rosadelmar, `7703d8d1`](https://github.com/rosadeImar/paradigm-puzzles/blob/7703d8d1c4c0645dea778203f453005e1c654f11/take-home/perf_takehome.py) | sparse base64/zlib JSON literal | `743b3588e9f5c3f1a173c412e163654ddb601452bc0c685a80e3f45f5fdd3230` | `e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4` |
| 864 | [txdywy, `c375ba9d`](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/perf_takehome_864.py) | base85/zlib JSON literal | `98d0f4ce1ecae152378e31ddae70d52f0ed4cb6ace5b027ce191d4027346a884` | `3f4cc919d7c5b05d105b5e41ba2ea3502020a03ec1318388a1138718abf2d4f1` |
| 865 | [Kiet1308, `2a13debc`](https://github.com/Kiet1308/take-home-fork/blob/2a13debc6420b43e65e2f9f16e79836321ffb537/perf_takehome.py) | sandboxed builder capture | `4dfd4e14958319c61c6469736fabed3a03476ca0e4d4f3b1d039554054ac5ed4` | `c7b31c595738d19b3e0e8ba1b91f7d226afcecd667f617615c807ab2c5401ea3` |
| 880 | [Sakauma, `cb2e0554`](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py) | sandboxed builder capture | `c955068f8ea8c6180e4c55aea32549137228ec37364d04907370731d0431f710` | `40df13783044d0d9f41c58cf749978663383cef8e956a02171d736581c64cfb4` |

The 861 root submission in txdywy's pinned repository is a credited copy of rosadelmar's program; the source above is the original. The optional readable Sakauma [913 source at `c5c8d3e3`](https://github.com/Sakauma/my_original_performance_takehome/blob/c5c8d3e3f3601b15f5438025306a5bc3d925c736/perf_takehome.py) is useful lineage, not one of the replay targets; its raw SHA-256 is `91b5f8625566d529b2107b569001778e508f6b416d78ff3b061f5e45f3753674`.

The program digest covers the instruction list, not the source file or JSON wrapper: UTF-8 `json.dumps(instrs, separators=(',', ':'), ensure_ascii=True)`, preserving object insertion order. The 861 includes 61,904 instruction-address positions and indirect jumps. The grader executes 861 nonempty bundles for the tested inputs; static list length or static opcode counts are not its executed score.

## Download and replay

From a configured checkout, run one or more of:

```sh
uv run python -m scripts.public_kernel_archive fetch 861
uv run python -m scripts.public_kernel_archive fetch 864
uv run python -m scripts.public_kernel_archive fetch 865
uv run python -m scripts.public_kernel_archive fetch 880
uv run python -m scripts.public_kernel_archive verify 861
uv run python -m scripts.public_kernel_archive replay 861
```

`fetch` verifies the raw source before processing it and checks the emitted digest before saving. The 861 and 864 decoders parse a single literal with Python AST and decode it as data; no third-party Python is imported or executed. The 865 and 880 builders are not literal instruction tapes. Their extraction uses `scripts.capture_public_kernel.capture` and **requires macOS `sandbox-exec`**; it refuses rather than running unsandboxed when unavailable. It uses the repository's pinned frozen simulator in a restricted temporary directory. `replay` checks the program digest and then calls `scripts/check_upstream.sh --strict` on the data file. These are fixed-shape values-only captures: height 10, 2,047 nodes, batch 256, 16 rounds, seven-word frozen layout, pauses disabled.

With an already downloaded source, `fetch 861 --source /path/to/source.py --out /path/to/kernel.json` and `fetch 864 --source ...` work offline. `fetch NAME --offline` requires the cached source and never calls the network. For all four programs, a previously obtained instruction JSON can be verified and copied without any source execution using `import NAME /path/to/kernel.json`; then `verify NAME` and `replay NAME` need no network. `--kernel /path/to/kernel.json` selects a different local file for verification or replay. Existing cache files are never silently replaced: an existing source must match its raw digest, and an existing program must match its program digest. Use a different output path if it does not.

The strict replay checks final values on the frozen ABI. It does not imply that the programs support the local eight-word header, preserve the header or tree, write final indices, or satisfy a stronger memory-frame contract. The reference 880 is known to fault on the eight-word layout. The digest checks identity, not the correctness of arbitrary user-supplied builders.

## Redistribution status

The pinned rosadelmar repository has an [MIT No Attribution root license](https://github.com/rosadeImar/paradigm-puzzles/blob/7703d8d1c4c0645dea778203f453005e1c654f11/LICENSE), while its [861 source file](https://github.com/rosadeImar/paradigm-puzzles/blob/7703d8d1c4c0645dea778203f453005e1c654f11/take-home/perf_takehome.py) also carries an Anthropic notice prohibiting publication or redistribution of solutions. We record both texts rather than treating the root license as resolving the file-level conflict. The pinned [864](https://github.com/txdywy/aopt/blob/c375ba9d3c50ac6239ca06c8999c8b574a19aee4/codex/perf_takehome_864.py), [865](https://github.com/Kiet1308/take-home-fork/blob/2a13debc6420b43e65e2f9f16e79836321ffb537/perf_takehome.py), and [880](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py) source files also carry a no-redistribution notice; no root license was found in those pinned repository trees. Accordingly, no source or emitted tape is checked in here. The links, raw hashes, program hashes, and local reconstruction recipes are the durable artifacts.
