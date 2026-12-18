"""Title testing: give underperforming Shorts a second chance with an alternative title.

Every clip gets an alternative title from the same Claude call that picks the moment (no extra cost).
About a day after a Short goes live, if it has fewer than 70% of the views your typical day-old Short has,
its title is swapped to the alternative. A day later the swap is judged: Shorts normally get fewer views on
day two than day one, so the new title is kept if day two reached at least KEEP_RATIO of day one's views -
otherwise the original title comes back. Results are kept so you can see what worked.
"""

import time

from . import db, publisher
from .config import has_youtube

SWAP_AFTER = 24 * 3600
JUDGE_AFTER = 24 * 3600
UNDER = 0.7  # swap when views < 70% of the typical day-old Short
KEEP_RATIO = 0.6  # keep the new title if day 2 got >= 60% of day 1's views (typical decay is steeper)
MIN_PEERS = 5


def _typical_views() -> float | None:
    rows = sorted(r["views"] for r in db.q(
        "SELECT views FROM clips WHERE status='published' AND views IS NOT NULL AND published_at < ?",
        (time.time() - SWAP_AFTER,)))
    if len(rows) < MIN_PEERS:
        return None
    return rows[len(rows) // 2]


def tick() -> list[str]:
    """Run hourly after stats are refreshed. Returns log lines."""
    if not db.setting("title_testing") or not has_youtube():
        return []
    notes = []
    now = time.time()
    typical = _typical_views()
    # 1) judge swaps that have run a day
    for t in db.q("SELECT * FROM title_tests WHERE status='swapped' AND swapped_at < ?", (now - JUDGE_AFTER,)):
        clip = db.get_clip(t["clip_id"])
        if not clip or clip.get("views") is None:
            continue
        day1 = max(1, t["views_at_swap"])
        day2 = clip["views"] - t["views_at_swap"]
        if day2 >= KEEP_RATIO * day1:
            db.ex("UPDATE title_tests SET status='kept', views_after=?, judged_at=? WHERE id=?",
                  (clip["views"], now, t["id"]))
            notes.append(f"title test on clip #{clip['id']}: keeping {t['new_title']!r} "
                         f"(+{day2} views on day 2 vs {day1} on day 1)")
        else:
            publisher.update_title(t["youtube_id"], t["old_title"])
            db.update_clip(clip["id"], title=t["old_title"])
            db.ex("UPDATE title_tests SET status='reverted', views_after=?, judged_at=? WHERE id=?",
                  (clip["views"], now, t["id"]))
            notes.append(f"title test on clip #{clip['id']}: reverted to {t['old_title']!r} "
                         f"(only +{day2} views on day 2 vs {day1} on day 1)")
    # 2) start new swaps for underperformers
    if typical is None:
        return notes
    rows = db.q("""SELECT * FROM clips WHERE status='published' AND youtube_id IS NOT NULL AND alt_title IS NOT NULL
                   AND alt_title != '' AND views IS NOT NULL AND published_at BETWEEN ? AND ?
                   AND id NOT IN (SELECT clip_id FROM title_tests)""",
                (now - 3 * SWAP_AFTER, now - SWAP_AFTER))
    for clip in rows:
        if clip["views"] >= UNDER * typical or clip["alt_title"].strip() == (clip["title"] or "").strip():
            continue
        publisher.update_title(clip["youtube_id"], clip["alt_title"])
        db.ex("INSERT INTO title_tests(clip_id, youtube_id, old_title, new_title, swapped_at, views_at_swap, status) "
              "VALUES(?,?,?,?,?,?, 'swapped')",
              (clip["id"], clip["youtube_id"], clip["title"], clip["alt_title"], now, clip["views"]))
        db.update_clip(clip["id"], title=clip["alt_title"])
        notes.append(f"title test on clip #{clip['id']}: {clip['views']} views vs typical {int(typical)} - "
                     f"trying {clip['alt_title']!r}")
    return notes


def summary() -> dict:
    rows = db.q("SELECT status, COUNT(*) AS n FROM title_tests GROUP BY status")
    return {r["status"]: r["n"] for r in rows}
