"""Storage cleanup so the drive doesn't fill up. Runs hourly; never touches clips still waiting for you.

- Raw recordings of finished clips (published / scheduled / rejected / failed) after keep_recordings_days
  (default 8, so the weekly compilation can still use them).
- All files of rejected / failed clips after keep_rejected_days.
- Superseded versions (earlier edits, caption frames) of clips older than a day.
- Local copies of published Shorts after keep_published_days (they live on YouTube).
- Published compilations after 14 days.
- Emergency: if free space drops below min_free_gb, delete the oldest raw recordings of finished clips
  (then of Ready clips older than 3 days) until there's room again.
"""

import shutil
import time
from pathlib import Path

from . import db
from .config import CLIPS_DIR, DATA_DIR

DAY = 86400
_usage_cache: dict = {}


def _size(path: Path) -> int:
    total = 0
    if path.is_file():
        return path.stat().st_size
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def _rm(path: Path) -> int:
    try:
        if path.is_dir():
            n = _size(path)
            shutil.rmtree(path, ignore_errors=True)
            return n
        if path.exists():
            n = path.stat().st_size
            path.unlink()
            return n
    except OSError:
        pass
    return 0


def free_gb() -> float:
    return shutil.disk_usage(DATA_DIR).free / 1e9


def usage(refresh: bool = False) -> dict:
    if refresh or not _usage_cache or time.time() - _usage_cache.get("at", 0) > 3600:
        du = shutil.disk_usage(DATA_DIR)
        _usage_cache.update({"at": time.time(), "used_gb": round(_size(DATA_DIR) / 1e9, 2),
                             "free_gb": round(du.free / 1e9, 1), "total_gb": round(du.total / 1e9, 1)})
    return dict(_usage_cache)


def _drop_source(clip: dict) -> int:
    freed = 0
    if clip.get("source_path"):
        freed += _rm(Path(clip["source_path"]))
    db.update_clip(clip["id"], source_path=None)
    return freed


def cleanup() -> dict:
    cfg = db.get_settings()
    now = time.time()
    freed, counts = 0, {"recordings": 0, "rejected": 0, "old_versions": 0, "published": 0, "emergency": 0}
    finished = ("published", "scheduled", "rejected", "failed")

    # raw recordings of finished clips
    for c in db.q(f"SELECT * FROM clips WHERE source_path IS NOT NULL AND status IN {finished} AND detected_at < ?",
                  (now - float(cfg["keep_recordings_days"]) * DAY,)):
        freed += _drop_source(c)
        counts["recordings"] += 1

    # everything of rejected / failed clips
    for c in db.q("SELECT * FROM clips WHERE status IN ('rejected','failed') AND detected_at < ? "
                  "AND (output_path IS NOT NULL OR source_path IS NOT NULL)",
                  (now - float(cfg["keep_rejected_days"]) * DAY,)):
        freed += _rm(CLIPS_DIR / str(c["id"]))
        db.update_clip(c["id"], source_path=None, output_path=None)
        counts["rejected"] += 1

    # superseded versions + caption frames (keep the current video and the recording)
    for c in db.q("SELECT * FROM clips WHERE status NOT IN ('processing','recording','queued') AND detected_at < ?",
                  (now - DAY,)):
        folder = CLIPS_DIR / str(c["id"])
        if not folder.exists():
            continue
        keep = {Path(p).name for p in (c.get("output_path"), c.get("source_path")) if p}
        for f in folder.iterdir():
            if f.name in keep:
                continue
            if f.is_dir() or f.suffix in (".mp4", ".ffconcat", ".txt", ".ass") and f.name.startswith(("short_", "captions")):
                freed += _rm(f)
                counts["old_versions"] += 1

    # local copies of published Shorts
    if float(cfg["keep_published_days"]) > 0:
        for c in db.q("SELECT * FROM clips WHERE status='published' AND output_path IS NOT NULL AND published_at < ?",
                      (now - float(cfg["keep_published_days"]) * DAY,)):
            freed += _rm(Path(c["output_path"]))
            db.update_clip(c["id"], output_path=None)
            counts["published"] += 1

    # published compilations
    for comp in db.q("SELECT * FROM compilations WHERE status='published' AND path IS NOT NULL AND publish_at < ?",
                     (now - 14 * DAY,)):
        freed += _rm(Path(comp["path"]).parent)
        db.ex("UPDATE compilations SET path=NULL WHERE id=?", (comp["id"],))

    # emergency: low disk
    min_free = float(cfg["min_free_gb"])
    if min_free > 0 and free_gb() < min_free:
        candidates = db.q(f"SELECT * FROM clips WHERE source_path IS NOT NULL AND status IN {finished} "
                          "ORDER BY detected_at") + \
            db.q("SELECT * FROM clips WHERE source_path IS NOT NULL AND status='ready' AND detected_at < ? "
                 "ORDER BY detected_at", (now - 3 * DAY,))
        for c in candidates:
            if free_gb() >= min_free:
                break
            freed += _drop_source(c)
            counts["emergency"] += 1
        if free_gb() < min_free:
            db.log(f"disk is still low ({free_gb():.1f} GB free) after cleanup", "warn")

    result = {"freed_gb": round(freed / 1e9, 2), **counts}
    if freed:
        db.log(f"storage cleanup freed {result['freed_gb']} GB "
               + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in counts.items() if v))
    usage(refresh=True)
    return result
