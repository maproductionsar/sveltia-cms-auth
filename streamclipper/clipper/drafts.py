"""Drafts: approved clips waiting to go to YouTube.

A clip lands here when you press "Save to Drafts", or automatically when YouTube refuses an upload because of
its upload limit / API quota. Drafts upload automatically in order - starred first, then the highest score,
then the oldest - into your normal posting slots. While YouTube is still refusing, the next attempt waits
(draft_retry_minutes). Drafts are never touched by storage cleanup.
"""

import json
import time

from . import db, decisions, publisher, timing
from .config import has_youtube

LIMIT_REASONS = ("uploadLimitExceeded", "quotaExceeded", "rateLimitExceeded", "userRateLimitExceeded")
PER_PASS = 3  # uploads per pass when YouTube is accepting them


def is_limit_error(exc: Exception) -> bool:
    return any(r in str(exc) for r in LIMIT_REASONS)


def _kv(key: str) -> str | None:
    row = db.one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else None


def _set_kv(key: str, value: str) -> None:
    db.ex("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
          (key, value))


def blocked_until() -> float:
    try:
        return float(_kv("_upload_blocked_until") or 0)
    except ValueError:
        return 0.0


def block(reason: str) -> float:
    until = time.time() + float(db.setting("draft_retry_minutes")) * 60
    _set_kv("_upload_blocked_until", str(until))
    _set_kv("_upload_blocked_reason", reason[:300])
    return until


def unblock() -> None:
    _set_kv("_upload_blocked_until", "0")


def ordered() -> list[dict]:
    rows = [db.clip_row(r) for r in db.q("SELECT * FROM clips WHERE status='draft'")]

    def key(c):
        score = (c.get("scores") or {}).get("overall") if isinstance(c.get("scores"), dict) else None
        return (-(c.get("starred") or 0), -(score or 0), c["id"])

    rows.sort(key=key)
    for r in rows:
        r.pop("transcript", None)
    return rows


def state() -> dict:
    until = blocked_until()
    return {"drafts": ordered(), "auto": bool(db.setting("auto_upload_drafts")), "youtube": has_youtube(),
            "blocked_until": until if until > time.time() else None,
            "blocked_reason": _kv("_upload_blocked_reason") if until > time.time() else None}


async def upload_one(pipeline, cid: int) -> bool:
    """Try to upload one draft. Returns True on success; on a limit error the queue pauses and it stays a draft."""
    clip = db.get_clip(cid)
    want = (clip.get("trigger") or {}).get("want_at")
    try:  # your chosen time if it's still ahead, otherwise the next smart slot
        await pipeline.publish(cid, at=want if want and want > time.time() + 300 else None)
    except Exception as exc:  # noqa: BLE001
        if is_limit_error(exc):
            until = block(str(exc))
            db.update_clip(cid, status="draft", stage=None,
                           error="YouTube upload limit reached - will upload automatically when it lifts")
            db.log(f"YouTube is refusing uploads for now; drafts retry at "
                   f"{time.strftime('%-I:%M %p', time.localtime(until))}")
        else:
            db.update_clip(cid, status="ready", stage=None, error=f"upload failed, moved back to Ready: {exc}")
        return False
    timing.record_approval(clip)
    decisions.record(clip, "approve")
    db.update_clip(cid, error=None)
    return True


async def tick(pipeline, force: bool = False) -> int:
    """Upload drafts while YouTube accepts them. Returns how many were uploaded."""
    if not has_youtube() or not (db.setting("auto_upload_drafts") or force):
        return 0
    if not force and time.time() < blocked_until():
        return 0
    done = 0
    for c in ordered()[:PER_PASS]:
        if not await upload_one(pipeline, c["id"]):
            break
        done += 1
    if done:
        unblock()
        db.log(f"uploaded {done} draft(s) to YouTube")
    return done


async def loop(pipeline) -> None:
    import asyncio

    await asyncio.sleep(90)
    while True:
        try:
            await tick(pipeline)
        except Exception as exc:  # noqa: BLE001
            db.log(f"draft upload pass failed: {exc!r:.200}", "warn")
        await asyncio.sleep(600)


def to_json(c: dict) -> dict:
    return json.loads(json.dumps(c, default=str))
