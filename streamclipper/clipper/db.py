"""Tiny SQLite layer (stdlib only)."""

import json
import sqlite3
import threading
import time
from typing import Any

from .config import DB_PATH, DEFAULT_SETTINGS

_lock = threading.RLock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode=WAL")

SCHEMA = """
CREATE TABLE IF NOT EXISTS streamers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL DEFAULT 'twitch',
  channel TEXT NOT NULL,
  display_name TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  categories TEXT NOT NULL DEFAULT '[]',     -- JSON list; empty = any category
  sensitivity REAL NOT NULL DEFAULT 1.0,     -- >1 = more clips, <1 = fewer
  cam TEXT,                                  -- JSON {x,y,w,h} as fractions of the frame, null = no cam layout
  notes TEXT,
  created_at REAL NOT NULL,
  UNIQUE(platform, channel)
);
CREATE TABLE IF NOT EXISTS clips (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  streamer_id INTEGER,
  channel TEXT,
  status TEXT NOT NULL,            -- detected, recording, processing, ready, scheduled, published, rejected, failed
  stage TEXT,
  detected_at REAL NOT NULL,
  category TEXT,
  trigger TEXT,                    -- JSON: chat sample + stats
  source_path TEXT,
  start REAL, "end" REAL,
  transcript TEXT,
  title TEXT, description TEXT, hook TEXT,
  output_path TEXT,
  scores TEXT, fixes TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  youtube_id TEXT, publish_at REAL, published_at REAL,
  views INTEGER, retention REAL, likes INTEGER,
  error TEXT,
  made_at REAL,                    -- when the reel (video) was rendered
  alt_title TEXT,                  -- alternative title for title testing
  starred INTEGER NOT NULL DEFAULT 0,
  tiktok_publish_id TEXT, tiktok_status TEXT, tiktok_at REAL,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, level TEXT NOT NULL, channel TEXT, message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'learned',
  active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts (
  key TEXT PRIMARY KEY, level TEXT, message TEXT, first_seen REAL, last_seen REAL, active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS discovered (
  login TEXT PRIMARY KEY, display_name TEXT, category TEXT,
  last_viewers INTEGER, max_viewers INTEGER, avg_viewers REAL, times_seen INTEGER,
  first_seen REAL, last_seen REAL, dismissed INTEGER NOT NULL DEFAULT 0, sample_title TEXT
);
CREATE TABLE IF NOT EXISTS title_tests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  clip_id INTEGER UNIQUE, youtube_id TEXT, old_title TEXT, new_title TEXT,
  swapped_at REAL, views_at_swap INTEGER, views_after INTEGER, judged_at REAL,
  status TEXT NOT NULL                -- swapped | kept | reverted
);
CREATE TABLE IF NOT EXISTS compilations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created REAL NOT NULL, week TEXT, status TEXT NOT NULL,   -- building | ready | scheduled | published | failed
  clip_ids TEXT, title TEXT, description TEXT, path TEXT, duration REAL,
  youtube_id TEXT, publish_at REAL, error TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, clip_id INTEGER, channel TEXT,
  action TEXT NOT NULL,          -- approve | reject | force | retitle
  score REAL, detail TEXT, used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS twitch_clip_seen (
  clip_id TEXT PRIMARY KEY, channel TEXT, ts REAL NOT NULL, views INTEGER, outcome TEXT
);
CREATE TABLE IF NOT EXISTS timing_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, clip_id INTEGER, channel TEXT,
  start_target REAL NOT NULL,  -- total start offset you wanted (negative = earlier)
  end_target REAL NOT NULL,    -- total end offset you wanted (positive = later)
  adjusted INTEGER NOT NULL    -- 1 = you re-cut it, 0 = you published it as-is
);
CREATE TABLE IF NOT EXISTS ai_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, clip_id INTEGER, step TEXT NOT NULL, model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
  cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  cost REAL                                  -- USD, NULL if the model's price is unknown
);
"""

with _lock:
    _conn.executescript(SCHEMA)
    # migrations for databases created by older versions
    _cols = {r[1] for r in _conn.execute("PRAGMA table_info(clips)").fetchall()}
    # one-time: critic frames 5 -> 3 (the Settings page stores every field, so the new default alone
    # wouldn't reach existing installs); if you change it back afterwards, that sticks
    if not _conn.execute("SELECT 1 FROM settings WHERE key='_migr_critic_frames_3'").fetchone():
        _conn.execute("UPDATE settings SET value='3' WHERE key='critic_frames' AND value='5'")
        _conn.execute("INSERT INTO settings(key, value) VALUES('_migr_critic_frames_3', '1')")
    # one-time: end card off (it breaks the Shorts loop); turning it back on afterwards sticks
    if not _conn.execute("SELECT 1 FROM settings WHERE key='_migr_end_card_off'").fetchone():
        _conn.execute("UPDATE settings SET value='false' WHERE key='end_card'")
        _conn.execute("INSERT INTO settings(key, value) VALUES('_migr_end_card_off', '1')")
    if "made_at" not in _cols:
        _conn.execute("ALTER TABLE clips ADD COLUMN made_at REAL")
        _conn.execute("UPDATE clips SET made_at = updated_at WHERE output_path IS NOT NULL")
    if "alt_title" not in _cols:
        _conn.execute("ALTER TABLE clips ADD COLUMN alt_title TEXT")
    for _col in ("tiktok_publish_id TEXT", "tiktok_status TEXT", "tiktok_at REAL", "comment TEXT", "cover_path TEXT", "thumb_status TEXT", "cuts TEXT", "retention_curve TEXT", "curve_at REAL"):
        if _col.split()[0] not in _cols:
            _conn.execute(f"ALTER TABLE clips ADD COLUMN {_col}")
    if "starred" not in _cols:
        _conn.execute("ALTER TABLE clips ADD COLUMN starred INTEGER NOT NULL DEFAULT 0")
    _conn.commit()


def q(sql: str, params: tuple | list = ()) -> list[dict]:
    with _lock:
        return [dict(r) for r in _conn.execute(sql, params).fetchall()]


def one(sql: str, params: tuple | list = ()) -> dict | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def ex(sql: str, params: tuple | list = ()) -> int:
    with _lock:
        cur = _conn.execute(sql, params)
        _conn.commit()
        return cur.lastrowid


# ---------- settings ----------

def get_settings() -> dict[str, Any]:
    out = dict(DEFAULT_SETTINGS)
    for row in q("SELECT key, value FROM settings"):
        if row["key"] in out:
            out[row["key"]] = json.loads(row["value"])
    return out


def setting(key: str) -> Any:
    return get_settings()[key]


def update_settings(values: dict[str, Any]) -> dict[str, Any]:
    for key, value in values.items():
        if key not in DEFAULT_SETTINGS:
            continue
        default = DEFAULT_SETTINGS[key]
        if isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int):
            value = int(value)
        elif isinstance(default, float):
            value = float(value)
        else:
            value = str(value)
        ex("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
           (key, json.dumps(value)))
    return get_settings()


# ---------- streamers ----------

def _streamer_row(r: dict) -> dict:
    r["categories"] = json.loads(r["categories"] or "[]")
    r["cam"] = json.loads(r["cam"]) if r.get("cam") else None
    r["enabled"] = bool(r["enabled"])
    return r


def list_streamers() -> list[dict]:
    return [_streamer_row(r) for r in q("SELECT * FROM streamers ORDER BY channel")]


def get_streamer(sid: int) -> dict | None:
    r = one("SELECT * FROM streamers WHERE id=?", (sid,))
    return _streamer_row(r) if r else None


# ---------- clips ----------

JSON_CLIP_FIELDS = ("trigger", "transcript", "scores", "fixes", "cuts", "retention_curve")


def clip_row(r: dict) -> dict:
    for f in JSON_CLIP_FIELDS:
        if r.get(f):
            try:
                r[f] = json.loads(r[f])
            except (TypeError, ValueError):
                pass
    return r


def get_clip(cid: int) -> dict | None:
    r = one("SELECT * FROM clips WHERE id=?", (cid,))
    return clip_row(r) if r else None


def update_clip(cid: int, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = time.time()
    cols, vals = [], []
    for k, v in fields.items():
        if k in JSON_CLIP_FIELDS and v is not None and not isinstance(v, str):
            v = json.dumps(v)
        cols.append(f'"{k}"=?')
        vals.append(v)
    ex(f"UPDATE clips SET {', '.join(cols)} WHERE id=?", (*vals, cid))


# ---------- events / rules ----------

def log(message: str, level: str = "info", channel: str | None = None) -> None:
    ex("INSERT INTO events(ts, level, channel, message) VALUES(?,?,?,?)", (time.time(), level, channel, message))
    print(f"[{level}] {('#' + channel + ' ') if channel else ''}{message}", flush=True)


def active_rules() -> list[str]:
    return [r["text"] for r in q("SELECT text FROM rules WHERE active=1 ORDER BY id")]


def seed_rules() -> None:
    if one("SELECT id FROM rules LIMIT 1"):
        return
    for text in (
        "The first frame must already be the setup or the punchline - no slow intros.",
        "7 to 12 seconds usually wins; only go longer if the story needs it.",
        "No streamer reaction, no clip - the reaction is the payoff.",
        "Never cut mid-sentence; end right after the laugh or reaction peaks.",
    ):
        ex("INSERT INTO rules(text, source, active, created_at) VALUES(?, 'seed', 1, ?)", (text, time.time()))
