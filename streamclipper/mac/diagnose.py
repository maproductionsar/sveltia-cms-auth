"""Health report for StreamClipper - safe to paste into a chat.

    .venv/bin/python mac/diagnose.py

Prints what's running, settings that decide how many clips you get, streamers, today's clips and why
moments were dropped, recent activity and alerts. Keys, tokens, passwords and web addresses are never
printed (secret settings are skipped and URLs are blanked out).
"""

import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SECRETISH = re.compile(r"(https?://\S+|(?=[A-Za-z_\-]*\d)[A-Za-z0-9_\-]{32,}|(?i:(token|key|secret|password)\s*[=:]\s*\S+))")


def clean(text) -> str:
    return SECRETISH.sub("[hidden]", str(text if text is not None else ""))[:220]


def ts(t) -> str:
    return time.strftime("%a %-I:%M %p", time.localtime(t)) if t else "-"


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> None:
    try:
        from clipper.config import DATA_DIR, DB_PATH
    except SystemExit as exc:  # the drive isn't mounted
        print(f"!! {exc}")
        return
    section("App")
    try:
        commit = subprocess.run(["git", "log", "-1", "--format=%h %cr: %s"], cwd=ROOT, capture_output=True,
                                text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        commit = "?"
    print("code version:", commit)
    try:
        agent = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
        line = next((ln for ln in agent.splitlines() if "streamclipper" in ln.lower()), "")
        pid = line.split()[0] if line else ""
        print("background service:", "RUNNING (pid %s)" % pid if pid and pid != "-" else "NOT RUNNING" if line else "not installed")
    except Exception:  # noqa: BLE001
        print("background service: (couldn't check)")
    try:
        import urllib.error
        import urllib.request

        urllib.request.urlopen("http://127.0.0.1:8000/", timeout=5)
        print("dashboard: answering")
    except urllib.error.HTTPError as exc:
        print("dashboard: answering" if exc.code == 401 else f"dashboard: HTTP {exc.code}")
    except Exception as exc:  # noqa: BLE001
        print("dashboard: NOT answering -", type(exc).__name__)
    du = shutil.disk_usage(DATA_DIR)
    print(f"drive free: {du.free / 1e9:.0f} GB of {du.total / 1e9:.0f} GB")

    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    q = lambda sql, a=(): db.execute(sql, a).fetchall()  # noqa: E731

    section("Settings that decide how many clips you get")
    from clipper.config import DEFAULT_SETTINGS

    saved = {r["key"]: r["value"] for r in q("SELECT key, value FROM settings") if not r["key"].startswith("_")}
    for k in ("pause_mode", "pause_hours", "work_hours", "spike_multiplier", "min_messages", "min_score",
              "min_predicted_score", "ai_quick_check", "max_attempts", "auto_publish", "global_categories",
              "twitch_clips", "twitch_clip_min_views", "low_priority", "max_parallel_jobs"):
        if k in DEFAULT_SETTINGS:
            v = json.loads(saved[k]) if k in saved else DEFAULT_SETTINGS[k]
            print(f"  {k}: {v!r}{'' if k in saved else '  (default)'}")

    section("Streamers")
    for s in q("SELECT channel, enabled, sensitivity, categories FROM streamers ORDER BY channel"):
        cats = ", ".join(json.loads(s["categories"] or "[]")) or "any"
        print(f"  {s['channel']}: {'on' if s['enabled'] else 'OFF'} · sensitivity {s['sensitivity']}x · categories: {cats}")

    day = time.time() - 86400
    section("Clips in the last 24 hours")
    rows = q("SELECT id, channel, status, stage, error, scores, detected_at FROM clips WHERE detected_at > ? ORDER BY id", (day,))
    print("  by status:", dict(Counter(r["status"] for r in rows)) or "none")
    for r in rows[-40:]:
        sc = json.loads(r["scores"] or "{}") if r["scores"] else {}
        score = sc.get("overall")
        print(f"  #{r['id']} {ts(r['detected_at'])} {r['channel']}: {r['status']}"
              f"{' (' + r['stage'] + ')' if r['stage'] else ''}{f' · {score}/10' if score is not None else ''}"
              f"{' · ' + clean(r['error']) if r['error'] else ''}")
    last = q("SELECT MAX(detected_at) AS t FROM clips")[0]["t"]
    print("  newest moment ever detected:", ts(last))

    section("Alerts")
    al = q("SELECT level, message, last_seen FROM alerts WHERE active=1")
    print("\n".join(f"  [{a['level']}] {clean(a['message'])} (last {ts(a['last_seen'])})" for a in al) or "  none")

    section("Activity in the last 24 hours (newest last)")
    ev = q("SELECT ts, level, channel, message FROM events WHERE ts > ? ORDER BY id DESC LIMIT 60", (day,))
    kinds = Counter(re.sub(r"#\d+|\d+(\.\d+)?", "N", clean(e["message"]))[:60] for e in ev)
    for e in reversed(ev):
        print(f"  {ts(e['ts'])} [{e['level']}]{' ' + e['channel'] if e['channel'] else ''}: {clean(e['message'])}")
    print("  most common:", "; ".join(f"{k} x{n}" for k, n in kinds.most_common(5)))

    section("Service log (last 25 lines)")
    log = Path.home() / "Library/Logs/StreamClipper/streamclipper.log"
    if log.exists():
        lines = log.read_text(errors="ignore").splitlines()[-25:]
        print("\n".join("  " + clean(ln) for ln in lines))
    else:
        print("  (no log file)")


if __name__ == "__main__":
    main()
