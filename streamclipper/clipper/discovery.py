"""Streamer discovery: suggests streamers worth tracking. Twitch API only - no AI credits.

Every few hours it looks at who's live in the categories that matter to you (where your published clips do
best, what your tracked streamers play, your default categories - or Twitch's top games as a fallback) and
remembers each candidate across scans. Suggestions are ranked by audience size, how often they show up,
whether they're rising right now, and how well that category performs for your channel.
"""

import asyncio
import math
import time

from . import db, schedule, twitch
from .config import has_twitch_api

SCAN_EVERY = 3 * 3600


def _categories(monitor) -> list[str]:
    cats: list[str] = []
    for r in db.q("""SELECT category, AVG(views) AS v FROM clips WHERE category IS NOT NULL AND views IS NOT NULL
                     GROUP BY category ORDER BY v DESC LIMIT 5"""):
        cats.append(r["category"])
    for s in db.list_streamers():
        cats.extend(s["categories"])
        st = monitor.states.get(s["channel"]) if monitor else None
        if st and st.category:
            cats.append(st.category)
    cats.extend(c.strip() for c in str(db.setting("global_categories")).split(",") if c.strip())
    seen, out = set(), []
    for c in cats:
        if c and c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
    return out[:10]


def _category_weights() -> dict[str, float]:
    rows = db.q("SELECT category, AVG(views) AS v FROM clips WHERE category IS NOT NULL AND views IS NOT NULL "
                "GROUP BY category")
    if not rows:
        return {}
    top = max(r["v"] or 0 for r in rows) or 1
    return {r["category"].lower(): 1 + (r["v"] or 0) / top for r in rows}


async def scan(monitor=None) -> int:
    """Returns how many candidates were seen."""
    cfg = db.get_settings()
    if not has_twitch_api():
        raise RuntimeError("Twitch API keys are needed for discovery")
    cats = _categories(monitor)
    game_ids: list[tuple[str, str]] = []
    if cats:
        data = (await twitch.helix("games", [("name", c) for c in cats])).get("data", [])
        game_ids = [(g["id"], g["name"]) for g in data]
    if not game_ids:  # nothing to go on yet: use what's big on Twitch right now
        data = (await twitch.helix("games/top", {"first": "6"})).get("data", [])
        game_ids = [(g["id"], g["name"]) for g in data]
    tracked = {s["channel"].lower() for s in db.list_streamers()}
    lang = str(cfg["discovery_language"]).strip().lower()
    lo, hi = int(cfg["discovery_min_viewers"]), int(cfg["discovery_max_viewers"])
    seen = 0
    now = time.time()
    for gid, gname in game_ids:
        params = [("game_id", gid), ("first", "100")] + ([("language", lang)] if lang else [])
        for s in (await twitch.helix("streams", params)).get("data", []):
            login, viewers = s["user_login"].lower(), int(s.get("viewer_count", 0))
            if login in tracked or viewers < lo or (hi and viewers > hi):
                continue
            seen += 1
            row = db.one("SELECT * FROM discovered WHERE login=?", (login,))
            if row:
                n = row["times_seen"] + 1
                db.ex("""UPDATE discovered SET display_name=?, category=?, last_viewers=?, max_viewers=MAX(max_viewers, ?),
                         avg_viewers=?, times_seen=?, last_seen=?, sample_title=? WHERE login=?""",
                      (s["user_name"], gname, viewers, viewers, (row["avg_viewers"] * row["times_seen"] + viewers) / n,
                       n, now, s.get("title", "")[:140], login))
            else:
                db.ex("""INSERT INTO discovered(login, display_name, category, last_viewers, max_viewers, avg_viewers,
                         times_seen, first_seen, last_seen, dismissed, sample_title) VALUES(?,?,?,?,?,?,1,?,?,0,?)""",
                      (login, s["user_name"], gname, viewers, viewers, viewers, now, now, s.get("title", "")[:140]))
    return seen


def suggestions(limit: int = 12) -> list[dict]:
    tracked = {s["channel"].lower() for s in db.list_streamers()}
    weights = _category_weights()
    rows = [r for r in db.q("SELECT * FROM discovered WHERE dismissed=0 AND last_seen > ?",
                            (time.time() - 14 * 86400,)) if r["login"] not in tracked]
    for r in rows:
        # the average already includes the latest reading, so 1.3x it means a big jump vs before
        rising = r["times_seen"] >= 2 and r["last_viewers"] > 1.3 * r["avg_viewers"]
        r["rising"] = rising
        r["score"] = round(math.log10(max(10, r["avg_viewers"])) * (1 + math.log2(r["times_seen"]))
                           * weights.get((r["category"] or "").lower(), 1.0) * (1.3 if rising else 1.0), 2)
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows[:limit]


async def loop(monitor) -> None:
    await asyncio.sleep(120)
    while True:
        try:
            if db.setting("discovery_enabled") and has_twitch_api() and schedule.watching_allowed():
                n = await scan(monitor)
                db.log(f"streamer discovery: looked at {n} live streamers")
        except Exception as exc:  # noqa: BLE001
            db.log(f"streamer discovery failed: {exc!r:.200}", "warn")
        await asyncio.sleep(SCAN_EVERY)
