"""publish: YouTube Data API upload + scheduling, comment posting, and stats for the learner.

Instagram Reels and TikTok need app review from Meta/TikTok before their APIs allow posting, so for now
clips can be downloaded from the dashboard for those platforms.
"""

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import db
from .config import env, has_youtube

_token: tuple[str, float] | None = None

HINTS = {
    "uploadLimitExceeded": "YouTube's daily upload limit for this channel is reached. Try again tomorrow; verifying "
                           "the channel (youtube.com/verify) raises the limit.",
    "quotaExceeded": "the YouTube API's daily quota for your Google Cloud project is used up. It resets at midnight "
                     "Pacific time.",
    "invalidTitle": "YouTube rejected the title. Edit the title and try again.",
    "invalidDescription": "YouTube rejected the description.",
    "invalidTags": "YouTube rejected the tags.",
    "invalidPublishAt": "YouTube rejected the scheduled time. Try Post now, or schedule again.",
    "youtubeSignupRequired": "this Google account has no YouTube channel yet. Create one, then run "
                             "mac/youtube_auth.py again.",
    "forbidden": "this account isn't allowed to upload to the channel. Re-run mac/youtube_auth.py and choose the "
                 "StreamerGamingMoments channel.",
    "insufficientPermissions": "the sign-in is missing upload permission. Re-run mac/youtube_auth.py.",
    "invalid_grant": "the YouTube sign-in expired. Run: .venv/bin/python mac/youtube_auth.py",
    "accessNotConfigured": "the YouTube Data API isn't enabled in your Google Cloud project.",
}


class YouTubeError(RuntimeError):
    pass


def _check(r: httpx.Response, what: str) -> None:
    """Raise with YouTube's own explanation (reason + message) instead of a bare '400 Bad Request'."""
    if r.status_code < 400:
        return
    reason, message = "", r.text[:300]
    try:
        err = r.json().get("error", {})
        if isinstance(err, str):  # OAuth token endpoint: {"error": "invalid_grant", ...}
            reason, message = err, r.json().get("error_description", err)
        else:
            first = (err.get("errors") or [{}])[0]
            reason = first.get("reason") or err.get("status", "")
            message = err.get("message") or first.get("message") or message
    except ValueError:
        pass
    hint = HINTS.get(reason)
    raise YouTubeError(f"{what} failed ({r.status_code} {reason}): {hint or message}")


def clean_text(text: str, limit_bytes: int) -> str:
    """YouTube rejects '<' and '>' in titles/descriptions and counts limits in bytes."""
    text = (text or "").replace("<", "‹").replace(">", "›").strip()
    raw = text.encode("utf-8")[:limit_bytes]
    return raw.decode("utf-8", errors="ignore")


def clean_tags(tags: list[str]) -> list[str]:
    out, total = [], 0
    for t in tags:
        t = "".join(ch for ch in (t or "") if ch not in "<>,\"").strip()[:30]
        if not t or t.lower() in (x.lower() for x in out):
            continue
        cost = len(t) + (2 if " " in t else 0) + 1  # YouTube counts quotes around tags with spaces + separators
        if total + cost > 450:
            break
        out.append(t)
        total += cost
    return out


def _access_token() -> str:
    global _token
    if _token and _token[1] > time.time() + 60:
        return _token[0]
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "client_id": env("YOUTUBE_CLIENT_ID"), "client_secret": env("YOUTUBE_CLIENT_SECRET"),
        "refresh_token": env("YOUTUBE_REFRESH_TOKEN"), "grant_type": "refresh_token"}, timeout=30)
    _check(r, "YouTube sign-in")
    data = r.json()
    _token = (data["access_token"], time.time() + data.get("expires_in", 3600))
    return _token[0]


def _auth() -> dict:
    return {"Authorization": f"Bearer {_access_token()}"}


def next_slot() -> float:
    gap = float(db.setting("schedule_gap_min")) * 60
    last = db.one("SELECT MAX(publish_at) AS t FROM clips WHERE status IN ('scheduled','published')")
    base = max(time.time() + 300, (last["t"] or 0) + gap)
    from .posting import next_slot as best_slot

    return best_slot(base)


def upload_video(path: Path, title: str, description: str, tags: list[str], publish_at: float | None,
                 category: str = "20") -> str:
    """Resumable upload to YouTube. publish_at = schedule (private until then); None = public now."""
    if not has_youtube():
        raise RuntimeError("YouTube credentials not configured")
    status: dict = {"privacyStatus": "public", "selfDeclaredMadeForKids": False}
    if publish_at:
        status = {"privacyStatus": "private", "selfDeclaredMadeForKids": False,
                  "publishAt": datetime.fromtimestamp(publish_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    title = clean_text(title, 100) or "Stream moment"
    meta = {"snippet": {"title": title, "description": clean_text(description, 4900), "categoryId": category,
                        "tags": clean_tags(tags)},
            "status": status}
    path = Path(path)
    with httpx.Client(timeout=1800) as c:
        init = c.post("https://www.googleapis.com/upload/youtube/v3/videos",
                      params={"uploadType": "resumable", "part": "snippet,status"},
                      headers={**_auth(), "Content-Type": "application/json; charset=UTF-8",
                               "X-Upload-Content-Type": "video/mp4",
                               "X-Upload-Content-Length": str(path.stat().st_size)},
                      content=json.dumps(meta))
        _check(init, "YouTube upload")
        put = c.put(init.headers["Location"], content=path.read_bytes(),
                    headers={**_auth(), "Content-Type": "video/mp4"})
        _check(put, "YouTube upload (sending the video)")
        return put.json()["id"]


def upload_youtube(clip: dict, publish_at: float | None) -> str:
    title = (clip["title"] or "Stream moment")[:95]
    if "#shorts" not in title.lower() and len(title) < 88:
        title += " #shorts"
    return upload_video(Path(clip["output_path"]), title, clip.get("description") or "",
                        ["shorts", "stream", "clips", clip.get("channel") or ""], publish_at)


def processing_status(video_id: str) -> str:
    """'processing', 'succeeded', 'failed' or 'terminated' - a thumbnail can only be set once it's 'succeeded'."""
    r = httpx.get("https://www.googleapis.com/youtube/v3/videos", headers=_auth(), timeout=30,
                  params={"part": "processingDetails,status", "id": video_id})
    _check(r, "YouTube processing check")
    items = r.json().get("items", [])
    if not items:
        return "processing"  # not visible to the API yet
    details = items[0].get("processingDetails") or {}
    state = details.get("processingStatus")
    if not state:  # some videos don't report processingDetails; uploadStatus 'processed' means done
        state = "succeeded" if (items[0].get("status") or {}).get("uploadStatus") == "processed" else "processing"
    return state


def set_thumbnail(video_id: str, path: Path) -> None:
    data = Path(path).read_bytes()
    r = httpx.post("https://www.googleapis.com/upload/youtube/v3/thumbnails/set", params={"videoId": video_id},
                   headers={**_auth(), "Content-Type": "image/jpeg"}, content=data, timeout=120)
    if r.status_code == 403:
        try:
            reason = (r.json().get("error", {}).get("errors") or [{}])[0].get("reason", "")
        except ValueError:
            reason = ""
        if "rateLimit" in reason or "RateLimit" in reason:
            raise YouTubeError("YouTube cover upload: too many thumbnails set recently - try again later")
        raise YouTubeError("YouTube won't take custom covers for this channel yet. Verify the channel at "
                           "youtube.com/verify (phone number), then use 'Set cover' on the clip.")
    _check(r, "YouTube cover upload")


def update_title(video_id: str, title: str) -> None:
    """Change a video's title, keeping the rest of its snippet (YouTube requires the whole snippet)."""
    r = httpx.get("https://www.googleapis.com/youtube/v3/videos", headers=_auth(), timeout=30,
                  params={"part": "snippet", "id": video_id})
    _check(r, "YouTube title lookup")
    items = r.json().get("items", [])
    if not items:
        raise RuntimeError(f"video {video_id} not found")
    snip = items[0]["snippet"]
    if "#shorts" not in title.lower() and len(title) < 88:
        title += " #shorts"
    body = {"id": video_id, "snippet": {"title": clean_text(title, 100), "description": snip.get("description", ""),
                                        "categoryId": snip.get("categoryId", "20"), "tags": snip.get("tags", [])}}
    r = httpx.put("https://www.googleapis.com/youtube/v3/videos", headers=_auth(), timeout=30,
                  params={"part": "snippet"}, json=body)
    _check(r, "YouTube title update")


def post_comment(video_id: str, text: str) -> None:
    """Note: the YouTube API cannot pin comments - pin it from YouTube Studio if you want it on top."""
    r = httpx.post("https://www.googleapis.com/youtube/v3/commentThreads", params={"part": "snippet"},
                   headers=_auth(), timeout=30,
                   json={"snippet": {"videoId": video_id, "topLevelComment": {"snippet": {"textOriginal": text}}}})
    _check(r, "YouTube comment")


def retention_curve(video_id: str) -> list[list[float]] | None:
    """Audience retention across the video: 100 points of [position 0-1, share still watching, vs similar Shorts].
    None when YouTube has no curve yet (too few views)."""
    r = httpx.get("https://youtubeanalytics.googleapis.com/v2/reports", headers=_auth(), timeout=30, params={
        "ids": "channel==MINE", "startDate": "2020-01-01", "endDate": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "metrics": "audienceWatchRatio,relativeRetentionPerformance", "dimensions": "elapsedVideoTimeRatio",
        "filters": f"video=={video_id}"})
    _check(r, "YouTube retention curve")
    rows = r.json().get("rows") or []
    return [[round(float(x), 4) if x is not None else None for x in row] for row in rows] or None


def fetch_stats(video_ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(video_ids), 50):
        r = httpx.get("https://www.googleapis.com/youtube/v3/videos", headers=_auth(), timeout=30,
                      params={"part": "statistics,status", "id": ",".join(video_ids[i:i + 50])})
        _check(r, "YouTube stats")
        for item in r.json().get("items", []):
            st = item.get("statistics", {})
            out[item["id"]] = {"views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
                               "privacy": item["status"]["privacyStatus"]}
    # retention (average % viewed) - needs the yt-analytics.readonly scope; skipped if not granted
    for vid in video_ids:
        try:
            r = httpx.get("https://youtubeanalytics.googleapis.com/v2/reports", headers=_auth(), timeout=30, params={
                "ids": "channel==MINE", "startDate": "2020-01-01",
                "endDate": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "metrics": "averageViewPercentage", "filters": f"video=={vid}"})
            if r.status_code == 200 and r.json().get("rows"):
                out.setdefault(vid, {})["retention"] = float(r.json()["rows"][0][0])
        except httpx.HTTPError:
            break
    return out
