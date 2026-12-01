"""Best posting times: schedule uploads into the hours (in your Schedule time zone) your clips do best.

Each published clip (at least a day old) is scored against your other clips (percentile of views, so channel
growth doesn't skew it) and grouped by the hour it went live. Until there are enough clips, a common
starting guess is used. No AI calls.
"""

import time
from datetime import datetime, timedelta

from . import db, schedule

DEFAULT_HOURS = [12, 15, 18, 21]  # starting guess until there's data (noon, 3, 6, 9 PM)
MIN_CLIPS = 15
TOP = 4


def stats() -> dict:
    cfg = db.get_settings()
    tz = schedule.tz(cfg)
    rows = db.q("""SELECT views, COALESCE(publish_at, published_at) AS t FROM clips
                   WHERE status='published' AND views IS NOT NULL AND COALESCE(publish_at, published_at) < ?
                   AND COALESCE(publish_at, published_at) > ?""",
                (time.time() - 86400, time.time() - 60 * 86400))
    if len(rows) < MIN_CLIPS:
        return {"hours": DEFAULT_HOURS, "learned": False, "clips": len(rows), "needed": MIN_CLIPS, "by_hour": {}}
    ranked = sorted(r["views"] for r in rows)

    def pct(v):  # share of clips this one beat
        return sum(1 for x in ranked if x < v) / max(1, len(ranked) - 1)

    by_hour: dict[int, list[float]] = {}
    for r in rows:
        h = datetime.fromtimestamp(r["t"], tz).hour
        by_hour.setdefault(h, []).append(pct(r["views"]))
    scored = {h: sum(v) / len(v) for h, v in by_hour.items() if len(v) >= 2}
    best = sorted(scored, key=scored.get, reverse=True)[:TOP]
    if len(best) < 2:
        return {"hours": DEFAULT_HOURS, "learned": False, "clips": len(rows), "needed": MIN_CLIPS,
                "by_hour": {h: round(s, 2) for h, s in scored.items()}}
    return {"hours": sorted(best), "learned": True, "clips": len(rows), "needed": MIN_CLIPS,
            "by_hour": {h: round(s, 2) for h, s in sorted(scored.items())}}


def next_slot(earliest: float) -> float:
    """First preferred hour at or after `earliest` (looks up to 4 days ahead)."""
    cfg = db.get_settings()
    if not cfg["smart_posting"]:
        return earliest
    tz = schedule.tz(cfg)
    hours = stats()["hours"]
    start = datetime.fromtimestamp(earliest, tz)
    for day in range(5):
        d = (start + timedelta(days=day)).date()
        for h in hours:
            cand = datetime(d.year, d.month, d.day, h, 3, tzinfo=tz).timestamp()  # :03 avoids the top-of-hour rush
            if cand >= earliest:
                return cand
    return earliest
