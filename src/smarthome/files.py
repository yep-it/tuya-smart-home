from __future__ import annotations

import os
import time
from pathlib import Path


def write_atomic(path: Path, data: bytes) -> None:
    """Replace a file in one step, so a crash leaves either the old or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def set_aside(path: Path) -> Path:
    """Rename a damaged file instead of overwriting it."""
    kept = path.with_name(f"{path.stem}-damaged-{int(time.time())}{path.suffix}")
    os.replace(path, kept)
    return kept
