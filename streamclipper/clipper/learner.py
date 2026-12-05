"""Learns + reports, hourly: marks scheduled clips as live (and posts the comment), refreshes stats,
scores sources (which streamers are worth tracking), derives new house rules, posts a Slack status."""

import asyncio
import time

from pydantic import BaseModel, Field

from . import ai, compilation, db, decisions, publisher, storage, title_tests
from .config import has_youtube
from .notify import slack


class Lessons(BaseModel):
    rules: list[str] = Field(description="0-3 NEW short, actionable editing/selection rules backed by the data")
    retire: list[str] = Field(description="Existing rules (exact text) the data now contradicts; usually empty")


def source_scores() -> list[dict]:
    """Per-streamer performance: avg views, avg retention, clip yield."""
    return db.q("""
        SELECT s.id, s.channel,
               COUNT(c.id) AS clips,
               SUM(c.status IN ('ready','scheduled','published')) AS passed,
               SUM(c.status = 'published') AS published,
               ROUND(AVG(c.views), 0) AS avg_views,
               ROUND(AVG(c.retention), 1) AS avg_retention
        FROM streamers s LEFT JOIN clips c ON c.streamer_id = s.id
        GROUP BY s.id ORDER BY avg_views DESC NULLS LAST, passed DESC""")


async def tick(force: bool = False) -> None:
    now = time.time()
    # 1) scheduled -> published, then post the comment
    for c in db.q("SELECT * FROM clips WHERE status='scheduled' AND publish_at <= ?", (now,)):
        db.update_clip(c["id"], status="published", published_at=c["publish_at"])
        if has_youtube() and c["youtube_id"]:
            try:
                text = ((c["comment"] or "").strip() if db.setting("ai_comment") else "") or db.setting("pinned_comment")
                if text:
                    await asyncio.to_thread(publisher.post_comment, c["youtube_id"], text[:500])
            except Exception as exc:  # noqa: BLE001
                db.log(f"comment on clip #{c['id']} failed: {exc!r}", "warn")

    # 1b) covers still waiting on YouTube's processing (e.g. after a restart)
    from . import covers

    try:
        await covers.retry_pending()
    except Exception as exc:  # noqa: BLE001
        db.log(f"cover retry failed: {exc!r}", "warn")

    # 2) refresh stats
    published = db.q("SELECT id, youtube_id FROM clips WHERE status='published' AND youtube_id IS NOT NULL")
    if has_youtube() and published:
        try:
            stats = await asyncio.to_thread(publisher.fetch_stats, [c["youtube_id"] for c in published])
            for c in published:
                s = stats.get(c["youtube_id"])
                if s:
                    db.update_clip(c["id"], views=s.get("views"), likes=s.get("likes"), retention=s.get("retention"))
        except Exception as exc:  # noqa: BLE001
            db.log(f"stats refresh failed: {exc!r}", "warn")

    # 2b) title tests (swap underperformers, judge earlier swaps)
    try:
        for note in await asyncio.to_thread(title_tests.tick):
            db.log(note)
    except Exception as exc:  # noqa: BLE001
        db.log(f"title testing failed: {exc!r:.200}", "warn")

    # 2c) TikTok: has the clip waiting in your inbox been posted yet?
    from . import tiktok

    if tiktok.configured():
        for c in db.q("SELECT id, tiktok_publish_id FROM clips WHERE tiktok_publish_id IS NOT NULL "
                      "AND tiktok_status IN ('PROCESSING_UPLOAD','SEND_TO_USER_INBOX') AND tiktok_at > ? LIMIT 25",
                      (now - 14 * 86400,)):
            try:
                st = await asyncio.to_thread(tiktok.status, c["tiktok_publish_id"])
                if st.get("status"):
                    db.update_clip(c["id"], tiktok_status=st["status"])
            except Exception as exc:  # noqa: BLE001
                db.log(f"TikTok status check failed: {exc!r:.150}", "warn")
                break

    # 2d) drop-off curves: where viewers swipe away
    from . import dropoff

    new_curves = 0
    if has_youtube():
        try:
            new_curves = await asyncio.to_thread(dropoff.refresh)
        except Exception as exc:  # noqa: BLE001
            db.log(f"drop-off curves failed: {exc!r:.200}", "warn")

    # 3) learn new rules from what performed
    rows = db.q("""SELECT channel, category, title, hook, start, "end", views, retention, likes, published_at
                   FROM clips WHERE views IS NOT NULL AND published_at < ? ORDER BY published_at DESC LIMIT 60""",
                (now - 6 * 3600,))
    # Only spend credits when there's new data: a clip passed the 6-hour mark since the last run.
    newest = max((r["published_at"] for r in rows), default=None)
    last = db.one("SELECT value FROM settings WHERE key='_learner_newest'")
    has_new = newest is not None and (force or not last or float(last["value"]) < newest or new_curves > 0)
    if ai.available() and len(rows) >= 6 and has_new:
        table = "\n".join(
            f"{r['channel']} | {r['category'] or '-'} | {r['end'] - r['start']:.0f}s | views {r['views']} | "
            f"retention {r['retention'] or '?'}% | likes {r['likes']} | hook {r['hook']!r} | {r['title']!r}"
            for r in rows)
        current = db.active_rules()
        drops = dropoff.table()
        try:
            lessons = await asyncio.to_thread(
                ai.ask,
                "You analyse YouTube Shorts performance for a livestream-clips channel and distil short, "
                "actionable rules for the editor. Only propose rules the numbers clearly support. "
                "The drop-off lines show where viewers swipe away in each Short and what was being said then: "
                "look for patterns across several clips (slow openings, long setups, quiet stretches, endings that "
                "drag) - one clip is not a pattern.",
                [{"type": "text", "text": f"Current rules:\n" + "\n".join(f"- {r}" for r in current)
                  + f"\n\nRecent clips (streamer | category | length | stats | hook | title):\n{table}"
                  + (f"\n\nWhere viewers drop off (share still watching at points in each Short; over 100% = "
                     f"rewatching):\n{drops}" if drops else "")}],
                Lessons, "high", "learner")
            for r in lessons.rules:
                if r not in current:
                    db.ex("INSERT INTO rules(text, source, active, created_at) VALUES(?, 'learned', 1, ?)", (r, now))
                    db.log(f"learned rule: {r}")
            for r in lessons.retire:
                db.ex("UPDATE rules SET active=0 WHERE text=? AND source='learned'", (r,))
            db.ex("INSERT INTO settings(key, value) VALUES('_learner_newest', ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(newest),))
        except Exception as exc:  # noqa: BLE001
            db.log(f"learning step failed: {exc!r}", "warn")

    # 3b) learn from your decisions (only when a batch of new ones has piled up)
    if decisions.lessons_due(force):
        try:
            await asyncio.to_thread(decisions.learn, force)
        except Exception as exc:  # noqa: BLE001
            db.log(f"learning from your decisions failed: {exc!r:.200}", "warn")

    # 3c) weekly Best-of compilation
    if compilation.due():
        try:
            cid = await asyncio.to_thread(compilation.build)
            await slack(f":tv: Weekly Best-of compilation #{cid} is ready for review in StreamClipper.")
        except Exception as exc:  # noqa: BLE001
            db.log(f"weekly compilation not built: {exc}", "warn")

    # 3c2) weekly report
    from . import report

    if report.due():
        try:
            await report.send()
        except Exception as exc:  # noqa: BLE001
            db.log(f"weekly report failed: {exc!r:.200}", "warn")

    # 3d) storage cleanup
    try:
        await asyncio.to_thread(storage.cleanup)
    except Exception as exc:  # noqa: BLE001
        db.log(f"storage cleanup failed: {exc!r:.200}", "warn")

    # 4) hourly report
    last_hour = db.one("""SELECT COUNT(*) AS spikes,
                              SUM(status IN ('ready','scheduled','published')) AS passed,
                              SUM(status='rejected') AS rejected, SUM(status='failed') AS failed
                          FROM clips WHERE detected_at > ?""", (now - 3600,))
    top = [s for s in source_scores() if s["avg_views"]][:3]
    await slack(
        f":bar_chart: Hourly: {last_hour['spikes'] or 0} spikes, {last_hour['passed'] or 0} clips passed, "
        f"{last_hour['rejected'] or 0} rejected, {last_hour['failed'] or 0} failed."
        + (" Top sources: " + ", ".join(f"{s['channel']} ({int(s['avg_views'])} avg views)" for s in top) if top else ""))


async def loop() -> None:
    await asyncio.sleep(30)
    while True:
        try:
            await tick()
        except Exception as exc:  # noqa: BLE001
            db.log(f"hourly learner failed: {exc!r}", "error")
        await asyncio.sleep(3600)
