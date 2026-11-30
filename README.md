# VLIW SIMD kernel optimization

[![CI](https://github.com/jmalicki/anthropic-perf-eval/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/jmalicki/anthropic-perf-eval/actions/workflows/ci.yml)

This repository is a compiler and scheduler for a performance take-home. It generates a tree-traversal and hashing kernel for a custom VLIW SIMD machine (`problem.py`), with the goal of the fewest simulator cycles. The benchmark is 16 rounds, batch 256, tree height 10. The original scalar baseline takes 147,734 cycles.

As of 2026-11-30 the best kernel in an open PR runs in **902 simulator cycles**, and the best on `main` in 935. Both pass the unmodified upstream tests (`./scripts/check_upstream.sh --strict`). [docs/PROGRESS.md](docs/PROGRESS.md) has the details and the commands to reproduce them.

- [docs/README.md](docs/README.md): documentation index.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how a kernel is built, and the planned two-model CP-SAT design.
- [docs/REFERENCE_880_KERNEL.md](docs/REFERENCE_880_KERNEL.md): the public 880-cycle kernel we compare against.
- [CLAUDE.md](CLAUDE.md): build, test and CI commands, generator options, and project skills.
- [BUGS.md](BUGS.md): known bugs.
