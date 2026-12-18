"""drop-off: where viewers swipe away on each Short (YouTube Analytics' audience retention curve).

The curve has 100 points across the video: the share of viewers still watching (above 100% = people rewatching,
Shorts loop) and how that compares with similar Shorts. The learner gets a plain summary of the curve for
recent clips - where the big drops happen and what was being said at that moment - so its rules can say
things like "viewers leave during long setups" instead of guessing from view counts alone. No extra AI calls:
the summary goes into the learner's existing hourly step.
"""

import json
import time

from . import db, publisher

MIN_VIEWS = 100  # YouTube doesn't report a curve for videos with very few views
REFRESH_DAYS = 3


def due_clips(limit: int = 10) -> list[dict]:
    now = time.time()
    return db.q("""SELECT id, youtube_id FROM clips
                   WHERE status='published' AND youtube_id IS NOT NULL AND views >= ? AND published_at < ?
                     AND (curve_at IS NULL OR (curve_at < ? AND published_at > ?))
                   ORDER BY curve_at IS NOT NULL, published_at DESC LIMIT ?""",
                (MIN_VIEWS, now - 86400, now - REFRESH_DAYS * 86400, now - 21 * 86400, limit))


def refresh(limit: int = 10) -> int:
    """Fetch curves for clips that need one. Returns how many were stored."""
    n = 0
    for c in due_clips(limit):
        curve = publisher.retention_curve(c["youtube_id"])
        db.update_clip(c["id"], curve_at=time.time(), **({"retention_curve": json.dumps(curve)} if curve else {}))
        n += bool(curve)
    return n


def clip_length(c: dict) -> float:
    cuts = c.get("cuts")
    if isinstance(cuts, str):
        cuts = json.loads(cuts or "null")
    if cuts:
        return sum(b - a for a, b in cuts)
    return float((c.get("end") or 0) - (c.get("start") or 0))


def said_at(c: dict, t: float) -> str:
    """What was being said around second t of the finished clip."""
    tr = c.get("transcript")
    if isinstance(tr, str):
        tr = json.loads(tr or "null")
    words = (tr or {}).get("words") or []
    cuts = c.get("cuts")
    if isinstance(cuts, str):
        cuts = json.loads(cuts or "null")
    if cuts:  # finished-clip time -> recording time
        pos, src = 0.0, None
        for a, b in cuts:
            if t < pos + (b - a):
                src = a + (t - pos)
                break
            pos += b - a
        src = src if src is not None else cuts[-1][1]
    else:
        src = float(c.get("start") or 0) + t
    near = [w["w"] for w in words if src - 1.5 <= w["s"] <= src + 1.5]
    return " ".join(near)[:80] or "(no talking)"


def summarize(c: dict) -> str | None:
    """One line per clip: start/middle/end retention, rewatching, and the biggest drop with what was said."""
    curve = c.get("retention_curve")
    if isinstance(curve, str):
        curve = json.loads(curve or "null")
    if not curve or len(curve) < 20:
        return None
    length = clip_length(c)
    watch = [p[1] for p in curve]
    rel = [p[2] for p in curve if len(p) > 2 and p[2] is not None]

    def at(frac):
        return watch[min(len(watch) - 1, int(frac * len(watch)))] * 100

    # biggest drop over a 10%-of-the-video window
    win = max(1, len(watch) // 10)
    drops = [(watch[i] - watch[i + win], i) for i in range(len(watch) - win)]
    size, i = max(drops)
    t0, t1 = curve[i][0] * length, curve[i + win][0] * length
    vs = sum(rel) / len(rel) if rel else None
    return (f"{c['title']!r} ({c['channel']}, {length:.0f}s, {c.get('views') or 0} views): "
            f"start {at(0):.0f}%{' (rewatched)' if at(0) > 100 else ''}, 3s {at(min(0.99, 3 / max(length, 3))):.0f}%, "
            f"middle {at(0.5):.0f}%, end {at(0.97):.0f}% | biggest drop -{size * 100:.0f} pts at {t0:.0f}-{t1:.0f}s "
            f"while: \"{said_at(c, (t0 + t1) / 2)}\""
            + (f" | vs similar Shorts {vs:.2f} ({'better' if vs > 0.55 else 'worse' if vs < 0.45 else 'about the same'})"
               if vs is not None else ""))


def table(limit: int = 15) -> str:
    rows = db.q("""SELECT id, title, channel, views, start, "end", cuts, transcript, retention_curve FROM clips
                   WHERE retention_curve IS NOT NULL ORDER BY published_at DESC LIMIT ?""", (limit,))
    lines = [s for s in (summarize(dict(r)) for r in rows) if s]
    return "\n".join(lines)
