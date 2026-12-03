"""Preflight file destinations that must not overwrite one another or an input."""

import os
from pathlib import Path


def file_keys(path):
    path = Path(path)
    try:
        resolved = path.resolve()
    except RuntimeError as exc:
        raise ValueError(f"cannot resolve file path {path}: {exc}") from exc
    yield "path", resolved
    try:
        stat = resolved.stat()
    except FileNotFoundError:
        return
    yield "inode", stat.st_dev, stat.st_ino


def check_aliases(outputs, inputs):
    seen = {identity: path for path in inputs for identity in file_keys(path)}
    for path in outputs:
        for identity in file_keys(path):
            if identity in seen:
                raise ValueError(f"file destinations must be distinct: {path} aliases {seen[identity]}")
            seen[identity] = path


def require_distinct_outputs(outputs, *, inputs=()):
    """Reject aliases using the destination filesystem's actual name lookup."""
    outputs, inputs = tuple(outputs), tuple(inputs)
    check_aliases(outputs, inputs)
    reservations = {}
    try:
        # A missing path has no inode to compare. Reserve it exclusively so the
        # same identity check also sees aliases on case-folding filesystems.
        for path in outputs:
            resolved = Path(path).resolve()
            if resolved.exists():
                continue
            try:
                fd = os.open(resolved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                continue
            try:
                reservations[resolved] = os.fstat(fd)
            finally:
                os.close(fd)
        check_aliases(outputs, inputs)
    finally:
        for path, reservation in reservations.items():
            try:
                current = path.lstat()
            except FileNotFoundError:
                continue
            if os.path.samestat(current, reservation) and current.st_size == 0:
                path.unlink(missing_ok=True)
