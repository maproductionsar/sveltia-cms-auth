"""Twitch clips as a signal: moments viewers already clipped (and watched) are proven moments.

Every few minutes, for each tracked streamer who is live, fetch their recent Twitch clips. A clip with
enough views that we haven't handled yet (and that isn't a moment we already caught from a chat spike) is
downloaded and run through the normal pipeline. The cheap "quick check" is skipped for these - viewers
already vouched for the moment.
"""

import asyncio
import time
from datetime import datetime, timedelta, timezone

from . import db, schedule, twitch
from .config import has_twitch_api
from .monitor import category_allowed

SCAN_EVERY = 300  # seconds
LOOKBACK = timedelta(hours=3)


def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


async def scan(pipeline) -> int:
    """One pass over all live streamers. Returns how many clips were started."""
    cfg = db.get_settings()
    if not cfg["twitch_clips_enabled"] or not has_twitch_api() or not schedule.watching_allowed(cfg):
        return 0
    monitor = pipeline.monitor
    started = 0
    since = (datetime.now(timezone.utc) - LOOKBACK).strftime("%Y-%m-%dT%H:%M:%SZ")
    for s in db.list_streamers():
        if not s["enabled"] or s["platform"] != "twitch":
            continue
        st = monitor.state(s["channel"]) if monitor else None
        if not st or st.live is not True or not category_allowed(s, st.category):
            continue  # only while they're live (offline = no credits)
        recent = db.one("SELECT COUNT(*) AS n FROM twitch_clip_seen WHERE channel=? AND outcome='processing' "
                        "AND ts > ?", (s["channel"], time.time() - 3600))["n"]
        budget = int(cfg["twitch_clips_per_hour"]) - recent
        if budget <= 0:
            continue
        bid = await twitch.user_id(s["channel"])
        if not bid:
            continue
        clips = (await twitch.helix("clips", {"broadcaster_id": bid, "started_at": since, "first": "20"})).get("data", [])
        clips.sort(key=lambda c: c.get("view_count", 0), reverse=True)
        for c in clips:
            if budget <= 0:
                break
            if c.get("view_count", 0) < int(cfg["twitch_clip_min_views"]):
                break  # sorted by views: the rest are smaller
            if db.one("SELECT 1 FROM twitch_clip_seen WHERE clip_id=?", (c["id"],)):
                continue
            created = _ts(c["created_at"])
            dup = db.one("SELECT id FROM clips WHERE channel=? AND detected_at BETWEEN ? AND ?",
                         (s["channel"], created - 120, created + 60))
            outcome = f"duplicate of clip #{dup['id']}" if dup else "processing"
            db.ex("INSERT INTO twitch_clip_seen(clip_id, channel, ts, views, outcome) VALUES(?,?,?,?,?)",
                  (c["id"], s["channel"], time.time(), c.get("view_count", 0), outcome))
            if dup:
                continue
            await pipeline.from_twitch_clip(s, c, st.category)
            budget -= 1
            started += 1
    return started


async def loop(pipeline) -> None:
    await asyncio.sleep(60)
    while True:
        try:
            n = await scan(pipeline)
            if n:
                db.log(f"started {n} clip(s) from popular Twitch clips")
        except Exception as exc:  # noqa: BLE001
            db.log(f"Twitch clip scan failed: {exc!r:.200}", "warn")
        await asyncio.sleep(SCAN_EVERY)
