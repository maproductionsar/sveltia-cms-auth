"""Pause modes, off-hours editing windows, and low-priority subprocesses.

Recording + chat watching is cheap (stream copy, no re-encode) so it keeps running while you use the
computer. The heavy work - Whisper and ffmpeg encoding - only runs when editing is allowed, and at low
CPU priority so your own apps win if you sit down mid-edit.
"""

import os
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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


def tz(cfg: dict | None = None) -> ZoneInfo:
    name = (cfg or db.get_settings()).get("timezone") or "America/New_York"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("America/New_York")


def now_local(cfg: dict | None = None) -> datetime:
    return datetime.now(tz(cfg))


def tz_label(cfg: dict | None = None) -> str:
    """Short zone name for display, e.g. 'ET' for America/New_York."""
    return {"America/New_York": "ET", "America/Chicago": "CT", "America/Denver": "MT", "America/Phoenix": "MST",
            "America/Los_Angeles": "PT", "UTC": "UTC"}.get(str(tz(cfg)), now_local(cfg).strftime("%Z"))


def fmt_minutes(m: int) -> str:
    h, mm = divmod(m % 1440, 60)
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{mm:02d} {suffix}" if mm else f"{h12} {suffix}"


def fmt_hours(spec: str, cfg: dict | None = None) -> str:
    """'23:00-07:00, 12:00-13:30' -> '11 PM–7 AM, 12 PM–1:30 PM ET'."""
    try:
        ranges = parse_hours(spec)
    except ValueError:
        return spec
    if not ranges:
        return ""
    return ", ".join(f"{fmt_minutes(a)}–{fmt_minutes(b)}" for a, b in ranges) + f" {tz_label(cfg)}"


def in_hours(spec: str, now: datetime | None = None, empty: bool = True) -> bool:
    """Is `now` inside any of the ranges? `empty` is the answer when no ranges are set."""
    ranges = parse_hours(spec)
    if not ranges:
        return empty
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
    if in_pause_hours(cfg):
        return False, f"Scheduled pause ({fmt_hours(cfg['pause_hours'], cfg)}) - not watching, recording or editing"
    if mode == "editing":
        return False, "Editing paused - still recording moments for later"
    if not in_hours(cfg["work_hours"], now_local(cfg)):
        return False, f"Outside editing hours ({fmt_hours(cfg['work_hours'], cfg)}) - moments are queued"
    return True, "Running"


def in_pause_hours(cfg: dict | None = None) -> bool:
    cfg = cfg or db.get_settings()
    try:
        return in_hours(cfg.get("pause_hours", ""), now_local(cfg), empty=False)
    except ValueError:
        return False


def watching_allowed(cfg: dict | None = None) -> bool:
    """False while everything is paused, by the button or by the pause schedule."""
    cfg = cfg or db.get_settings()
    return cfg["pause_mode"] != "all" and not in_pause_hours(cfg)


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
