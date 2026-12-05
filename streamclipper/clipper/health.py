"""Health alerts: notices when something needs you, shows it on the dashboard (and Slack), clears it when fixed.

Other modules report outcomes with failure(key, message) / ok(key); every 5 minutes check() also looks at
the drive, disk space, chat connection, recorders, YouTube sign-in, stuck or failing clips.
"""

import asyncio
import os
import time

from . import db
from .config import DATA_DIR, has_youtube

_fail: dict[str, tuple[float, str]] = {}
_ok: dict[str, float] = {}
_chat_down_since: float | None = None
_last_youtube_check = 0.0
startup_problems: list[str] = []


def failure(key: str, message: str) -> None:
    _fail[key] = (time.time(), message)


def ok(key: str) -> None:
    _ok[key] = time.time()


def _reported(key: str, window: float = 2 * 3600) -> str | None:
    """A reported failure that's recent and hasn't been followed by a success."""
    f = _fail.get(key)
    if f and time.time() - f[0] < window and f[0] > _ok.get(key, 0):
        return f[1]
    return None


def _problems(monitor) -> dict[str, tuple[str, str]]:
    global _chat_down_since
    cfg = db.get_settings()
    out: dict[str, tuple[str, str]] = {}

    # drive / disk
    try:
        probe = DATA_DIR / ".health"
        probe.write_text(str(time.time()))
        probe.unlink()
    except OSError:
        out["drive"] = ("error", f"Can't write to the storage folder ({DATA_DIR}). Is the drive plugged in?")
    try:
        import shutil

        free = shutil.disk_usage(DATA_DIR).free / 1e9
        min_free = float(cfg["min_free_gb"]) or 20
        if free < max(5, min_free / 2):
            out["disk"] = ("error", f"Only {free:.1f} GB free on the storage drive - recording may stop. "
                                    "Free some space or lower 'keep' days in Settings.")
        elif free < min_free:
            out["disk"] = ("warn", f"{free:.1f} GB free on the storage drive (below {min_free:g} GB).")
    except OSError:
        pass

    for p in startup_problems:
        out[f"startup:{p[:40]}"] = ("error", p)

    from . import schedule

    watching = schedule.watching_allowed(cfg)
    streamers = [s for s in db.list_streamers() if s["enabled"]]
    if monitor and watching and any(s["platform"] == "twitch" for s in streamers):
        if not monitor.irc_connected:
            _chat_down_since = _chat_down_since or time.time()
            if time.time() - _chat_down_since > 600:
                out["chat"] = ("error", "Twitch chat has been disconnected for over 10 minutes - no moments are "
                                        "being detected. Check the internet connection.")
        else:
            _chat_down_since = None
        for s in streamers:
            st = monitor.states.get(s["channel"])
            rec = monitor.recorders.get(s["channel"])
            if st and st.live is True and rec and rec.running and not rec.keeping_up():
                out[f"lag:{s['channel']}"] = ("warn", f"Recording {s['channel']} is falling behind the live stream, so "
                                                      "clips will have jumps. The internet connection or the drive "
                                                      "may be too slow - try fewer streamers at once.")
            if st and st.live is True and rec and rec.failures >= 3 and not rec.running:
                out[f"rec:{s['channel']}"] = ("warn", f"{s['channel']} is live but recording keeps failing "
                                                      f"({rec.failures} tries). Check streamlink / the log.")

    for key, label in (("claude", "Claude"), ("youtube", "YouTube"), ("twitch", "Twitch API"), ("tiktok", "TikTok")):
        msg = _reported(key)
        if msg:
            out[key] = ("error", f"{label}: {msg}")

    stuck = db.one("SELECT COUNT(*) AS n FROM clips WHERE status='processing' AND updated_at < ?",
                   (time.time() - 45 * 60,))["n"]
    if stuck:
        out["stuck"] = ("warn", f"{stuck} clip(s) have been processing for over 45 minutes.")
    last = db.q("SELECT status FROM clips WHERE status IN ('ready','scheduled','published','rejected','failed') "
                "ORDER BY id DESC LIMIT 5")
    if len(last) == 5 and all(r["status"] == "failed" for r in last):
        out["failing"] = ("error", "The last 5 clips all failed - open the Clips tab and check the errors.")
    return out


async def _check_youtube() -> None:
    global _last_youtube_check
    if not has_youtube() or time.time() - _last_youtube_check < 3600:
        return
    _last_youtube_check = time.time()
    from . import publisher

    try:
        await asyncio.to_thread(publisher._access_token)
        ok("youtube")
    except Exception as exc:  # noqa: BLE001
        hint = " Run: .venv/bin/python mac/youtube_auth.py" if "invalid_grant" in repr(exc) else ""
        failure("youtube", f"sign-in failed ({str(exc)[:120]}).{hint}")


async def check(monitor) -> dict:
    await _check_youtube()
    problems = _problems(monitor)
    now = time.time()
    from .notify import slack

    active = {r["key"]: r for r in db.q("SELECT * FROM alerts WHERE active=1")}
    for key, (level, msg) in problems.items():
        if key in active:
            db.ex("UPDATE alerts SET last_seen=?, level=?, message=? WHERE key=?", (now, level, msg, key))
        else:
            db.ex("INSERT INTO alerts(key, level, message, first_seen, last_seen, active) VALUES(?,?,?,?,?,1) "
                  "ON CONFLICT(key) DO UPDATE SET level=excluded.level, message=excluded.message, "
                  "first_seen=excluded.first_seen, last_seen=excluded.last_seen, active=1", (key, level, msg, now, now))
            db.log(f"ALERT: {msg}", "error" if level == "error" else "warn")
            await slack(f":rotating_light: StreamClipper: {msg}")
    for key, row in active.items():
        if key not in problems:
            db.ex("UPDATE alerts SET active=0 WHERE key=?", (key,))
            db.log(f"resolved: {row['message']}")
            await slack(f":white_check_mark: StreamClipper resolved: {row['message']}")
    return problems


def active() -> list[dict]:
    return db.q("SELECT key, level, message, first_seen FROM alerts WHERE active=1 ORDER BY level='error' DESC, first_seen")


async def loop(monitor) -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await check(monitor)
        except Exception as exc:  # noqa: BLE001
            db.log(f"health check failed: {exc!r:.200}", "warn")
        await asyncio.sleep(300)
