"""The one gate every file deletion goes through.

StreamClipper may only delete things inside its own working folders:
    <data>/clips/<id>/...       finished and in-progress clips
    <data>/compilations/<id>/... weekly compilations
    <data>/buffers/<channel>/... the rolling recording buffer
Anything else - including those folders themselves, the data folder, or anything a symlink points to outside
them - is refused and logged, whatever a database row or setting says.
"""

import shutil
from pathlib import Path

from .config import BUFFER_DIR, CLIPS_DIR, DATA_DIR

ROOTS = tuple(p.resolve() for p in (CLIPS_DIR, DATA_DIR / "compilations", BUFFER_DIR))


def is_deletable(path: Path | str) -> bool:
    """True only for something strictly inside one of the working folders (symlinks resolved)."""
    try:
        target = Path(path).resolve()
    except (OSError, RuntimeError):
        return False
    return any(target != root and root in target.parents for root in ROOTS)


def remove(path: Path | str) -> int:
    """Delete a file or folder if (and only if) it's inside the working folders. Returns bytes freed."""
    from . import db

    p = Path(path)
    if not is_deletable(p):
        db.log(f"refused to delete {p} - it's outside StreamClipper's clip folders", "warn")
        return 0
    try:
        if p.is_symlink():
            p.unlink()  # remove the link itself, never what it points to
            return 0
        if p.is_dir():
            size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink())
            shutil.rmtree(p, ignore_errors=True)
            return size
        if p.exists():
            size = p.stat().st_size
            p.unlink()
            return size
    except OSError:
        pass
    return 0
