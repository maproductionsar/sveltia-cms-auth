"""Pause modes, off-hours editing windows, and low-priority subprocesses.

Recording + chat watching is cheap (stream copy, no re-encode) so it keeps running while you use the
computer. The heavy work - Whisper and ffmpeg encoding - only runs when editing is allowed, and at low
CPU priority so your own apps win if you sit down mid-edit.
"""

import os
import subprocess
import sys
from datetime import datetime

from . import db

PAUSE_MODES = ("running", "editing", "all")  # running = no pause; editing = queue edits; all = stop everything


def parse_hours(spec: str) -> list[tuple[int, int]]:
    """'23:00-09:00, 13:00-14:30' -> [(1380, 540), (780, 870)] in minutes since midnight."""
    out = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            a, b = (x.strip() for x in part.split("-"))
            ha, ma = (int(v) for v in (a.split(":") + ["0"])[:2])
            hb, mb = (int(v) for v in (b.split(":") + ["0"])[:2])
        except ValueError as exc:
            raise ValueError(f"can't read time range {part!r}; use e.g. 23:00-09:00") from exc
        if not (0 <= ha <= 24 and 0 <= hb <= 24 and 0 <= ma < 60 and 0 <= mb < 60):
            raise ValueError(f"bad time in {part!r}")
        out.append(((ha * 60 + ma) % 1440, (hb * 60 + mb) % 1440))
    return out


def in_hours(spec: str, now: datetime | None = None) -> bool:
    ranges = parse_hours(spec)
    if not ranges:
        return True  # no schedule = any time
    now = now or datetime.now()
    m = now.hour * 60 + now.minute
    for start, end in ranges:
        if start == end:
            return True
        if (start < end and start <= m < end) or (start > end and (m >= start or m < end)):
            return True  # second case wraps past midnight
    return False


def editing_state(cfg: dict | None = None) -> tuple[bool, str]:
    """(allowed, human-readable reason)."""
    cfg = cfg or db.get_settings()
    mode = cfg["pause_mode"]
    if mode == "all":
        return False, "Paused - not watching, recording or editing"
    if mode == "editing":
        return False, "Editing paused - still recording moments for later"
    if not in_hours(cfg["work_hours"]):
        return False, f"Outside editing hours ({cfg['work_hours']}) - moments are queued"
    return True, "Running"


def watching_allowed() -> bool:
    return db.setting("pause_mode") != "all"


def _lower_priority() -> None:  # runs in the child process on Linux/macOS
    try:
        os.nice(19)
    except OSError:
        pass


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    """subprocess.run, at idle CPU priority when the low_priority setting is on."""
    if db.setting("low_priority"):
        if sys.platform == "win32":
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.IDLE_PRIORITY_CLASS
        else:
            kwargs["preexec_fn"] = _lower_priority
    return subprocess.run(cmd, **kwargs)


def whisper_threads() -> int:
    """Leave half the cores free for you when running at low priority."""
    cores = os.cpu_count() or 4
    return max(1, cores // 2) if db.setting("low_priority") else 0  # 0 = faster-whisper default
