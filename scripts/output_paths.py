"""Preflight file destinations that must not overwrite one another or an input."""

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


def require_distinct_outputs(outputs, *, inputs=()):
    """Reject identical paths, symlink aliases and existing hard links."""
    seen = {identity: path for path in inputs for identity in file_keys(path)}
    for path in outputs:
        for identity in file_keys(path):
            if identity in seen:
                raise ValueError(f"file destinations must be distinct: {path} aliases {seen[identity]}")
            seen[identity] = path
