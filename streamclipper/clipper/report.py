"""Weekly report to Discord/Slack: what got posted, how it did, what the AI cost, and which streamers earn
their place. Plain numbers from the app's own data - no AI credits."""

import time

from . import compilation, db, schedule
from .notify import slack

DAY = 86400


def _window(end: float, days: int = 7) -> tuple[float, float]:
    return end - days * DAY, end


def _money(x: float | None) -> str:
    return f"${x or 0:.2f}"


def build(now: float | None = None) -> str:
    now = now or time.time()
    a, b = _window(now)
    pa, pb = _window(a)  # the week before, for comparison
    cfg = db.get_settings()
    tz = schedule.tz(cfg)
    from datetime import datetime

    span = f"{datetime.fromtimestamp(a, tz):%b %-d} - {datetime.fromtimestamp(b, tz):%b %-d}"

    def posted(lo, hi):
        return db.q("SELECT id, channel, title, youtube_id, views, likes, retention, publish_at FROM clips "
                    "WHERE youtube_id IS NOT NULL AND publish_at BETWEEN ? AND ? ORDER BY views DESC", (lo, hi))

    this, prev = posted(a, b), posted(pa, pb)
    views = sum(c["views"] or 0 for c in this)
    avg = views / len(this) if this else 0
    prev_avg = (sum(c["views"] or 0 for c in prev) / len(prev)) if prev else 0
    spend = db.one("SELECT SUM(cost) s FROM ai_usage WHERE ts BETWEEN ? AND ?", (a, b))["s"] or 0
    prev_spend = db.one("SELECT SUM(cost) s FROM ai_usage WHERE ts BETWEEN ? AND ?", (pa, pb))["s"] or 0
    tiktok = db.one("SELECT COUNT(*) n FROM clips WHERE tiktok_at BETWEEN ? AND ?", (a, b))["n"]
    moments = db.one("""SELECT COUNT(*) n, SUM(status IN ('ready','draft','scheduled','published')) kept,
                              SUM(status='rejected' AND error LIKE 'predicted%') predicted,
                              SUM(status='rejected' AND error LIKE 'not clip-worthy%') unworthy,
                              SUM(status='rejected' AND error LIKE 'below the score%') critic,
                              SUM(status='rejected' AND error LIKE 'rejected by you%') you
                       FROM clips WHERE detected_at BETWEEN ? AND ?""", (a, b))
    forced = db.one("SELECT COUNT(*) n FROM decisions WHERE action='force' AND ts BETWEEN ? AND ?", (a, b))["n"]
    limit_days = db.one("SELECT COUNT(DISTINCT date(ts, 'unixepoch', 'localtime')) n FROM events "
                        "WHERE message LIKE '%uploadLimitExceeded%' AND ts BETWEEN ? AND ?", (a, b))["n"]

    def trend(new, old, money=False):
        if not old:
            return ""
        pct = (new - old) / old * 100
        return f" ({'+' if pct >= 0 else ''}{pct:.0f}% vs last week)"

    lines = [f":bar_chart: *Weekly report* - {span}", ""]
    lines.append(f"*Posted:* {len(this)} Shorts to YouTube" + (f", {tiktok} sent to TikTok" if tiktok else ""))
    if this:
        lines.append(f"*Views so far:* {views:,} total - {avg:,.0f} per Short{trend(avg, prev_avg)}")
        lines.append("*Top clips:*")
        for i, c in enumerate(this[:3], 1):
            link = f"https://youtube.com/shorts/{c['youtube_id']}"
            lines.append(f"  {i}. {c['title']} ({c['channel']}) - {c['views'] or 0:,} views - {link}")
    kept = moments["kept"] or 0
    lines += ["", f"*Moments caught:* {moments['n'] or 0} - {kept} became clips"
              + (f" ({100 * kept / moments['n']:.0f}%)" if moments["n"] else "")]
    rej = [(moments["unworthy"], "not clip-worthy"), (moments["predicted"], "predicted too weak"),
           (moments["critic"], "below your critic score"), (moments["you"], "rejected by you")]
    rej = [f"{n} {why}" for n, why in rej if n]
    if rej:
        lines.append("  Dropped: " + ", ".join(rej) + (f" - you forced {forced} through" if forced else ""))
    lines += ["", f"*AI spend:* {_money(spend)} ({_money(spend / 7)}/day){trend(spend, prev_spend, True)}"
              + (f" - {_money(spend / len(this))} per posted Short" if this else "")]

    # streamers: who earns their place
    rows = db.q("""SELECT c.channel, COUNT(*) moments,
                          SUM(c.status IN ('ready','draft','scheduled','published')) kept,
                          IFNULL(SUM((SELECT SUM(cost) FROM ai_usage u WHERE u.clip_id = c.id)), 0) spend
                   FROM clips c WHERE c.detected_at BETWEEN ? AND ? GROUP BY c.channel ORDER BY moments DESC""", (a, b))
    vbys = {}
    for c in this:
        vbys.setdefault(c["channel"], []).append(c["views"] or 0)
    if rows:
        lines += ["", "*Streamers:*"]
        for r in rows[:8]:
            v = vbys.get(r["channel"], [])
            avgv = f"{sum(v) / len(v):,.0f} avg views" if v else "nothing posted"
            lines.append(f"  {r['channel']}: {r['moments']} moments, {r['kept'] or 0} clips, {avgv}, AI {_money(r['spend'])}")
        weak = [r for r in rows if r["moments"] >= 15 and not (r["kept"] or 0)]
        if weak:
            lines.append("  Worth a look: " + ", ".join(f"{r['channel']} ({r['moments']} moments, no clips, "
                                                         f"{_money(r['spend'])})" for r in weak))
    if limit_days:
        lines += ["", f"YouTube's upload limit blocked uploads on {limit_days} day(s) - extra clips waited in Drafts."]
    return "\n".join(lines)


def due() -> bool:
    cfg = db.get_settings()
    if not cfg.get("weekly_report", True):
        return False
    now = schedule.now_local(cfg)
    week = now.strftime("%G-W%V")
    sent = db.one("SELECT value FROM settings WHERE key='_report_week'")
    if sent and sent["value"] == week:
        return False
    days = compilation.DAYS
    d = str(cfg.get("weekly_report_day", "Sunday")).strip().lower()
    day = days.index(d) if d in days else 6
    at = compilation.parse_time(cfg.get("weekly_report_time", "7 PM"))
    return now.weekday() > day or (now.weekday() == day and now.hour * 60 + now.minute >= at)


async def send(mark_week: bool = True) -> str:
    text = build()
    await slack(text)
    if mark_week:
        week = schedule.now_local().strftime("%G-W%V")
        db.ex("INSERT INTO settings(key, value) VALUES('_report_week', ?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (week,))
    db.log("weekly report sent")
    return text
