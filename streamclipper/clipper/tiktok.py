"""TikTok: send clips to your TikTok inbox (Content Posting API, "upload" flow, video.upload scope).

You get a notification in the TikTok app, open it, add a sound / caption and post. (Direct posting from an
unaudited app forces private-only posts on a private account, and TikTok's audit is for apps with a wide
audience, so the inbox flow is the practical one for a personal tool.)

TikTok's sharing guidelines forbid adding brand names, logos or watermarks to content shared through the
API, so the TikTok version is rendered without the watermark and end card.

Docs used: developers.tiktok.com - content-posting-api-reference-upload-video, media-transfer-guide,
get-video-status, login-kit-desktop, oauth-get/refresh-a-user-access-token, content-sharing-guidelines.
"""

import math
import time
from pathlib import Path

import httpx

from . import db
from .config import env

API = "https://open.tiktokapis.com"
_access: tuple[str, float] | None = None
MB = 1024 * 1024


def configured() -> bool:
    return bool(env("TIKTOK_CLIENT_KEY") and env("TIKTOK_CLIENT_SECRET") and _refresh_token())


class TikTokError(RuntimeError):
    pass


def _kv(key: str) -> str | None:
    row = db.one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else None


def _set_kv(key: str, value: str) -> None:
    db.ex("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
          (key, value))


def _refresh_token() -> str | None:
    """Refresh tokens rotate on every refresh, so the newest one lives in the database; a fresh sign-in
    (mac/tiktok_auth.py writes .env) wins if it's newer."""
    env_tok, env_at = env("TIKTOK_REFRESH_TOKEN"), float(env("TIKTOK_TOKEN_SAVED_AT") or 0)
    db_tok, db_at = _kv("_tiktok_refresh"), float(_kv("_tiktok_refresh_at") or 0)
    if db_tok and db_at >= env_at:
        return db_tok
    return env_tok or db_tok


HINTS = {
    "spam_risk_too_many_pending_share": "your TikTok inbox is full - TikTok only allows a few unposted clips waiting "
                                        "at once. Post or delete the drafts in the TikTok app, then send again. "
                                        "Automatic sends pause for 12 hours.",
    "spam_risk_too_many_posts": "TikTok's daily posting limit for this account is reached - try again tomorrow.",
    "spam_risk_user_banned_from_posting": "TikTok has blocked this account from posting for now.",
    "rate_limit_exceeded": "too many requests to TikTok - try again in a minute.",
}
FULL_CODES = ("spam_risk_too_many_pending_share", "spam_risk_too_many_posts")


def blocked_until() -> float:
    row = db.one("SELECT value FROM settings WHERE key='_tiktok_blocked_until'")
    return float(row["value"]) if row else 0.0


def _block(hours: float) -> None:
    db.ex("INSERT INTO settings(key, value) VALUES('_tiktok_blocked_until', ?) "
          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(time.time() + hours * 3600),))


def _check(r: httpx.Response, what: str) -> dict:
    try:
        body = r.json()
    except ValueError:
        body = {}
    err = body.get("error") if isinstance(body, dict) else None
    code = err.get("code") if isinstance(err, dict) else err
    if r.status_code >= 400 or (code and code != "ok"):
        msg = (err.get("message") if isinstance(err, dict) else body.get("error_description")) or r.text[:200]
        from . import health

        if code in ("access_token_invalid", "invalid_grant", "scope_not_authorized", "invalid_client"):
            health.failure("tiktok", f"{msg} - run: .venv/bin/python mac/tiktok_auth.py")
        if code in FULL_CODES:
            _block(12)
        raise TikTokError(f"{what} failed ({r.status_code} {code or ''}): {HINTS.get(code) or msg}")
    return body


def access_token() -> str:
    global _access
    if _access and _access[1] > time.time() + 120:
        return _access[0]
    tok = _refresh_token()
    if not tok:
        raise TikTokError("TikTok isn't connected - run: .venv/bin/python mac/tiktok_auth.py")
    r = httpx.post(f"{API}/v2/oauth/token/", timeout=30, headers={"Content-Type": "application/x-www-form-urlencoded"},
                   data={"client_key": env("TIKTOK_CLIENT_KEY"), "client_secret": env("TIKTOK_CLIENT_SECRET"),
                         "grant_type": "refresh_token", "refresh_token": tok})
    body = _check(r, "TikTok sign-in refresh")
    _set_kv("_tiktok_refresh", body["refresh_token"])  # rotated: the old one stops working now
    _set_kv("_tiktok_refresh_at", str(time.time()))
    _access = (body["access_token"], time.time() + int(body.get("expires_in", 7200)))
    from . import health

    health.ok("tiktok")
    return _access[0]


def chunk_plan(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) per TikTok's rules: <5 MB whole; 5-64 MB may be one chunk;
    larger files in 10 MB chunks with the remainder merged into the last (total = floor(size / chunk))."""
    if size <= 64 * MB:
        return size, 1
    chunk = 10 * MB
    return chunk, max(1, math.floor(size / chunk))


def upload_to_inbox(path: Path) -> str:
    """Uploads a video to the user's TikTok inbox. Returns the publish_id."""
    path = Path(path)
    size = path.stat().st_size
    chunk, count = chunk_plan(size)
    headers = {"Authorization": f"Bearer {access_token()}", "Content-Type": "application/json; charset=UTF-8"}
    r = httpx.post(f"{API}/v2/post/publish/inbox/video/init/", headers=headers, timeout=30,
                   json={"source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk,
                                         "total_chunk_count": count}})
    data = _check(r, "TikTok upload start")["data"]
    upload_url, publish_id = data["upload_url"], data["publish_id"]
    with path.open("rb") as f, httpx.Client(timeout=600) as c:
        for i in range(count):
            first = i * chunk
            last = size - 1 if i == count - 1 else first + chunk - 1  # final chunk takes the trailing bytes
            f.seek(first)
            part = f.read(last - first + 1)
            for attempt in range(3):
                put = c.put(upload_url, content=part, headers={
                    "Content-Type": "video/mp4", "Content-Length": str(len(part)),
                    "Content-Range": f"bytes {first}-{last}/{size}"})
                if put.status_code in (201, 206):
                    break
                if put.status_code < 500 or attempt == 2:
                    raise TikTokError(f"TikTok upload (chunk {i + 1}/{count}) failed: HTTP {put.status_code} "
                                      f"{put.text[:200]}")
                time.sleep(2 * (attempt + 1))
    return publish_id


def status(publish_id: str) -> dict:
    r = httpx.post(f"{API}/v2/post/publish/status/fetch/", timeout=30, json={"publish_id": publish_id},
                   headers={"Authorization": f"Bearer {access_token()}", "Content-Type": "application/json; charset=UTF-8"})
    return _check(r, "TikTok status check").get("data", {})


def caption(clip: dict) -> str:
    """Suggested caption to paste in TikTok (the inbox flow has no caption field; you type it in the app)."""
    tags = " ".join(t for t in (clip.get("description") or "").split() if t.startswith("#"))[:150]
    who = clip.get("channel") or ""
    return f"{clip.get('title') or ''} 🎮 (via {who} on Twitch) {tags or '#gaming #streamer #fyp'}".strip()
