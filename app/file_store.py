"""Atomic file replacement while Windows readers briefly hold the target open."""
from __future__ import annotations

import os
import time
from pathlib import Path


def atomic_replace(source: Path, target: Path) -> None:
    for attempt in range(6):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            # Windows may reject replacement while a poller or scanner has the
            # target open. Retry only these errors, for at most 310 ms total.
            if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(0.01 * 2 ** attempt)
