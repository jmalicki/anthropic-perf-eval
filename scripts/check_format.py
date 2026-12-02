"""Formatting ratchet: every file is formatted except the ones listed in `.format-pending`.

The tree is being reformatted in subsets (ruff format, cargo fmt), so files that open branches
still touch are not reformatted yet. `.format-pending` lists them, one path per line. This check:

- fails if a file that is NOT listed would be reformatted (format it, or list it if it is being
  held back on purpose: but the list should only shrink);
- fails if a listed file is already formatted, or no longer exists (remove it from the list:
  this keeps the list shrinking, as tests/test_no_toplevel_ortools.py's KNOWN_VIOLATIONS does).

Python files are checked with `ruff format --check` ([tool.ruff] in pyproject.toml), Rust files
with `cargo fmt --check` (scheduler_rs/rustfmt.toml). A file leaves `.format-pending` in the PR
that formats it.

Usage:
    uv run python scripts/check_format.py            # both languages
    uv run python scripts/check_format.py --python   # only Python (no Rust toolchain needed)
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PENDING = ROOT / ".format-pending"


def read_pending() -> set[str]:
    lines = PENDING.read_text().splitlines() if PENDING.exists() else []
    return {line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")}


def unformatted_python() -> set[str]:
    """Files `ruff format --check` would change (the configured excludes apply)."""
    proc = subprocess.run(
        ["ruff", "format", "--check", "--output-format", "concise", "."],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.returncode not in (0, 1):
        sys.exit(f"ruff format --check failed to run:\n{proc.stdout}{proc.stderr}")
    return {m.group(1) for m in re.finditer(r"^(\S+\.py):\d+:\d+: ", proc.stdout, re.M)}


def unformatted_rust() -> set[str]:
    """Files `cargo fmt --check` would change, relative to the repository root."""
    proc = subprocess.run(
        ["cargo", "fmt", "--manifest-path", "scheduler_rs/Cargo.toml", "--", "--check", "-l"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if proc.returncode not in (0, 1):
        sys.exit(f"cargo fmt --check failed to run:\n{proc.stdout}{proc.stderr}")
    files = set()
    for line in proc.stdout.splitlines():
        path = Path(line.strip())
        if line.strip():
            files.add(path.relative_to(ROOT).as_posix() if path.is_absolute() else path.as_posix())
    return files


def compare(unformatted: set[str], pending: set[str], suffix: str) -> list[str]:
    pending = {p for p in pending if p.endswith(suffix)}
    errors = []
    for path in sorted(unformatted - pending):
        errors.append(f"{path}: not formatted (and not in .format-pending)")
    for path in sorted(pending - unformatted):
        state = "already formatted" if (ROOT / path).exists() else "does not exist"
        errors.append(f"{path}: {state}; remove it from .format-pending")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--python", action="store_true", help="check Python files only")
    parser.add_argument("--rust", action="store_true", help="check Rust files only")
    args = parser.parse_args(argv)
    both = not (args.python or args.rust)
    pending = read_pending()
    errors = [
        f"{path}: .format-pending lists only .py and .rs files; remove this entry"
        for path in sorted(pending)
        if not path.endswith((".py", ".rs"))
    ]
    if both or args.python:
        errors += compare(unformatted_python(), pending, ".py")
    if both or args.rust:
        errors += compare(unformatted_rust(), pending, ".rs")
    for error in errors:
        print(error)
    if errors:
        print(
            f"\n{len(errors)} formatting ratchet error(s). Format a file with `ruff format <file>` "
            "or `rustfmt --edition 2021 --config-path scheduler_rs/rustfmt.toml <file>`."
        )
        return 1
    print(f"formatting ratchet: OK ({len(pending)} file(s) still pending)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
