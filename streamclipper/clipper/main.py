"""Dashboard + API. Run: uvicorn clipper.main:app --port 8000"""

import asyncio
import base64
import difflib
import json
import secrets
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile, Form
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import compilation, db, decisions, discovery, drafts, editor, health, learner, schedule, timing, twitch_clips
from .config import ROOT, env, has_anthropic, has_twitch_api, has_youtube
from .monitor import Monitor
from .pipeline import Pipeline

pipeline = Pipeline()
monitor = Monitor(pipeline.on_spike)
pipeline.monitor = monitor


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.seed_rules()
    from .editor import missing_ffmpeg_features

    missing = missing_ffmpeg_features()
    if missing:
        db.log("ffmpeg is missing features clips need: " + ", ".join(missing)
               + " - reinstall it with `brew reinstall ffmpeg`", "error")
        health.startup_problems.append("ffmpeg is missing features clips need: " + ", ".join(missing)
                                       + " - reinstall it with `brew reinstall ffmpeg`")
    # a re-cut cut off by a restart keeps its previous version (don't send it back through the AI pipeline)
    db.ex("UPDATE clips SET status='ready', stage=NULL, error='re-cut was interrupted by a restart - try again' "
          "WHERE status='processing' AND stage LIKE 're-cutting%' AND output_path IS NOT NULL")
    # edits cut off by a restart go back in the queue (their recording is on disk); captures can't resume
    db.ex("UPDATE clips SET status='queued', stage='re-queued after restart' "
          "WHERE status='processing' AND source_path IS NOT NULL")
    db.ex("UPDATE clips SET status='failed', stage=NULL, error='interrupted by restart' "
          "WHERE status IN ('recording','processing')")
    monitor.start()
    learn_task = asyncio.create_task(learner.loop())
    queue_task = asyncio.create_task(pipeline.worker())
    clips_task = asyncio.create_task(twitch_clips.loop(pipeline))
    discovery_task = asyncio.create_task(discovery.loop(monitor))
    health_task = asyncio.create_task(health.loop(monitor))
    drafts_task = asyncio.create_task(drafts.loop(pipeline))
    db.log("streamclipper started")
    yield
    learn_task.cancel()
    queue_task.cancel()
    clips_task.cancel()
    discovery_task.cancel()
    health_task.cancel()
    drafts_task.cancel()
    await monitor.stop()


app = FastAPI(title="StreamClipper", lifespan=lifespan)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    password = env("DASHBOARD_PASSWORD")
    if password:
        header = request.headers.get("authorization", "")
        ok = False
        if header.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(given, password)
            except ValueError:
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="streamclipper"'})
    return await call_next(request)


# ---------------- status ----------------

@app.get("/api/status")
def status():
    from . import tiktok as _tt

    cfg_flags = {"anthropic": has_anthropic(), "twitch_api": has_twitch_api(), "youtube": has_youtube(),
                 "tiktok": _tt.configured(),
                 "slack": bool(env("SLACK_WEBHOOK_URL")), "discord": bool(env("DISCORD_WEBHOOK_URL")), "chat_connected": monitor.irc_connected}
    now = time.time()
    window = float(db.setting("spike_window_sec"))
    scores = {s["id"]: s for s in learner.source_scores()}
    streamers = []
    for s in db.list_streamers():
        st = monitor.state(s["channel"])
        n60, _ = st.rate(60, now)
        nw, kw = st.rate(window, now)
        rec = monitor.recorders.get(s["channel"])
        streamers.append({**s, "live": st.live, "category": st.category, "stream_title": st.title,
                          "viewers": st.viewers, "msgs_per_min": n60, "spike_ratio":
                          round((nw / window) / max(st.baseline, 0.01), 1) if st.baseline else None,
                          "recording": bool(rec and rec.running), "last_spike": st.last_spike or None,
                          "stats": scores.get(s["id"])})
    counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) AS n FROM clips GROUP BY status")}
    cfg = db.get_settings()
    allowed, reason = schedule.editing_state(cfg)
    return {"integrations": cfg_flags, "streamers": streamers, "counts": counts, "spend": spend(),
            "alerts": health.active(),
            "pause": {"mode": cfg["pause_mode"], "editing_allowed": allowed, "reason": reason,
                      "work_hours": cfg["work_hours"], "pause_hours": cfg["pause_hours"],
                      "work_hours_label": schedule.fmt_hours(cfg["work_hours"], cfg),
                      "pause_hours_label": schedule.fmt_hours(cfg["pause_hours"], cfg),
                      "timezone": str(schedule.tz(cfg)), "tz_label": schedule.tz_label(cfg),
                      "now_label": schedule.fmt_minutes(schedule.now_local(cfg).hour * 60
                                                        + schedule.now_local(cfg).minute),
                      "scheduled_pause": schedule.in_pause_hours(cfg), "queued": counts.get("queued", 0),
                      "editing_now": len(pipeline.active)}}


def spend() -> dict:
    """AI cost from recorded token usage (USD)."""
    lt = time.localtime()
    day0 = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    month0 = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    today = db.one("SELECT COALESCE(SUM(cost),0) AS c, COUNT(*) AS n FROM ai_usage WHERE ts >= ?", (day0,))
    month = db.one("SELECT COALESCE(SUM(cost),0) AS c FROM ai_usage WHERE ts >= ?", (month0,))
    per_clip = db.one("SELECT AVG(c) AS c FROM (SELECT SUM(cost) AS c FROM ai_usage WHERE clip_id IS NOT NULL "
                      "AND ts >= ? GROUP BY clip_id)", (time.time() - 7 * 86400,))
    by_step = {r["step"]: round(r["c"] or 0, 4) for r in db.q(
        "SELECT step, SUM(cost) AS c FROM ai_usage WHERE ts >= ? GROUP BY step", (month0,))}
    return {"today": round(today["c"], 4), "calls_today": today["n"], "month": round(month["c"], 4),
            "avg_per_clip_7d": round(per_clip["c"], 4) if per_clip and per_clip["c"] else None,
            "by_step_month": by_step}


@app.get("/api/spend")
def get_spend():
    return spend()


# ---------------- streamers ----------------

class StreamerIn(BaseModel):
    channel: str
    platform: str = "twitch"
    display_name: str | None = None
    categories: list[str] = Field(default_factory=list)
    sensitivity: float = 1.0
    cam: dict | None = None
    enabled: bool = True
    notes: str | None = None


def _clean_channel(raw: str) -> str:
    ch = raw.strip().rstrip("/").split("/")[-1].lstrip("@#").lower()
    if not ch or not all(c.isalnum() or c in "_-." for c in ch) or not any(c.isalnum() for c in ch) \
            or ch.startswith("."):
        raise HTTPException(400, "invalid channel name")
    return ch


def _check_cam(cam: dict | None) -> str | None:
    if not cam:
        return None
    try:
        vals = {k: float(cam[k]) for k in ("x", "y", "w", "h")}
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "cam needs numeric x, y, w, h (fractions 0-1)")
    if not all(0 <= v <= 1 for v in vals.values()) or vals["w"] <= 0 or vals["h"] <= 0:
        raise HTTPException(400, "cam values must be fractions between 0 and 1")
    return json.dumps(vals)


@app.get("/api/streamers")
def list_streamers():
    return db.list_streamers()


@app.post("/api/streamers")
async def add_streamer(body: StreamerIn):
    ch = _clean_channel(body.channel)
    if body.platform not in ("twitch", "kick", "youtube"):
        raise HTTPException(400, "platform must be twitch, kick or youtube")
    if db.one("SELECT id FROM streamers WHERE platform=? AND channel=?", (body.platform, ch)):
        raise HTTPException(409, f"{ch} is already being tracked")
    sid = db.ex("INSERT INTO streamers(platform, channel, display_name, enabled, categories, sensitivity, cam, notes, "
                "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (body.platform, ch, body.display_name or ch, int(body.enabled),
                 json.dumps([c.strip() for c in body.categories if c.strip()]), body.sensitivity,
                 _check_cam(body.cam), body.notes, time.time()))
    db.log("now tracking", channel=ch)
    await monitor.sync()
    return db.get_streamer(sid)


@app.patch("/api/streamers/{sid}")
async def update_streamer(sid: int, body: dict):
    s = db.get_streamer(sid)
    if not s:
        raise HTTPException(404)
    fields: dict = {}
    if "display_name" in body:
        fields["display_name"] = body["display_name"]
    if "enabled" in body:
        fields["enabled"] = int(bool(body["enabled"]))
    if "categories" in body:
        fields["categories"] = json.dumps([c.strip() for c in body["categories"] if c.strip()])
    if "sensitivity" in body:
        fields["sensitivity"] = float(body["sensitivity"])
    if "cam" in body:
        fields["cam"] = _check_cam(body["cam"])
    if "notes" in body:
        fields["notes"] = body["notes"]
    if fields:
        db.ex(f"UPDATE streamers SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), sid))
    await monitor.sync()
    return db.get_streamer(sid)


@app.delete("/api/streamers/{sid}")
async def delete_streamer(sid: int):
    s = db.get_streamer(sid)
    if not s:
        raise HTTPException(404)
    db.ex("DELETE FROM streamers WHERE id=?", (sid,))
    await monitor.sync()
    db.log("stopped tracking", channel=s["channel"])
    return {"ok": True}


@app.post("/api/streamers/{sid}/clip-now")
async def clip_now(sid: int):
    s = db.get_streamer(sid)
    if not s:
        raise HTTPException(404)
    return {"clip_id": await pipeline.clip_now(s)}


@app.get("/api/streamers/{sid}/frame")
def streamer_frame(sid: int):
    """Latest frame from the buffer - used by the dashboard to draw the cam box."""
    s = db.get_streamer(sid)
    rec = monitor.recorders.get(s["channel"]) if s else None
    segs = rec.segments() if rec else []
    if len(segs) < 2:
        raise HTTPException(404, "no recent video - the streamer needs to be live and recording")
    from .ai import frame_jpeg

    data = frame_jpeg(segs[-2][1], 0.5, width=960)
    if not data:
        raise HTTPException(404)
    return Response(data, media_type="image/jpeg")


@app.post("/api/brand/logo")
async def upload_logo(file: UploadFile):
    """Upload a square PNG/JPG logo for the watermark and end card."""
    from PIL import Image

    from .config import DATA_DIR

    dest = DATA_DIR / "brand" / "logo.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = await file.read()
    try:
        import io

        img = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "that file isn't an image")
    side = min(img.size)
    img = img.crop(((img.width - side) // 2, (img.height - side) // 2,
                    (img.width + side) // 2, (img.height + side) // 2)).resize((600, 600))
    img.save(dest)
    from . import editor

    editor._logo_cache.clear()
    db.update_settings({"logo_file": str(dest)})
    return {"logo_file": str(dest)}


@app.get("/api/brand/preview")
def brand_preview():
    """A still showing the current captions, watermark and end card side by side."""
    import io

    from PIL import Image, ImageDraw

    from . import editor

    b = editor.brand()
    frame = Image.new("RGBA", (editor.W, editor.H), (40, 44, 56, 255))
    editor._draw_watermark(frame, b)
    d = ImageDraw.Draw(frame)
    editor._draw_line(d, [("NO", b["em"], 1.06), ("WAY", b["hi"], 1.22 if b["pop"] else 1.0), ("CHAT", b["text"])],
                      int(editor.H * 0.72), 86, 7)
    editor._draw_line(d, [("WAIT FOR IT", b["hi"])], 160, 72, 6)
    end = Image.alpha_composite(Image.new("RGBA", (editor.W, editor.H), (40, 44, 56, 255)), editor._end_card(b))
    sheet = Image.new("RGB", (editor.W * 2 + 40, editor.H), (14, 15, 19))
    sheet.paste(frame.convert("RGB"), (0, 0))
    if b["end_card"]:
        sheet.paste(end.convert("RGB"), (editor.W + 40, 0))
    sheet = sheet.resize((sheet.width // 3, sheet.height // 3))
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


@app.post("/api/upload")
async def upload(file: UploadFile, streamer_id: int = Form(...)):
    """Run the pipeline on a video file (e.g. a VOD you downloaded) - handy for testing the editor."""
    s = db.get_streamer(streamer_id)
    if not s:
        raise HTTPException(404, "streamer not found")
    suffix = Path(file.filename or "x.mp4").suffix or ".mp4"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        while chunk := await file.read(1 << 20):
            tmp.write(chunk)
    return {"clip_id": await pipeline.from_file(s, Path(tmp.name))}


# ---------------- clips ----------------

CLIP_COLS = ("*, (SELECT SUM(cost) FROM ai_usage u WHERE u.clip_id = clips.id) AS ai_cost, "
             "(SELECT status || '|' || new_title || '|' || old_title FROM title_tests t WHERE t.clip_id = clips.id) "
             "AS title_test")


@app.get("/api/clips")
def list_clips(status: str | None = None, limit: int = 100, min_score: float | None = None,
               sort: str = "newest"):
    """sort: newest | oldest | score (highest critic score first; unscored clips last)."""
    where, params = [], []
    if status:
        where.append("status=?")
        params.append(status)
    if min_score is not None:
        where.append("CAST(json_extract(scores, '$.overall') AS REAL) >= ?")
        params.append(min_score)
    order = {
        "score": "json_extract(scores, '$.overall') IS NULL, CAST(json_extract(scores, '$.overall') AS REAL) DESC, id DESC",
        "oldest": "id ASC",
    }.get(sort, "id DESC")
    sql = f"SELECT {CLIP_COLS} FROM clips {('WHERE ' + ' AND '.join(where)) if where else ''} ORDER BY {order} LIMIT ?"
    rows = db.q(sql, (*params, limit))
    out = []
    for r in rows:
        r = db.clip_row(r)
        r.pop("transcript", None)
        out.append(r)
    return out


@app.get("/api/clips/{cid}")
def get_clip(cid: int):
    c = db.get_clip(cid)
    if not c:
        raise HTTPException(404)
    return c


@app.get("/api/clips/{cid}/video")
def clip_video(cid: int):
    c = db.get_clip(cid)
    if not c or not c.get("output_path") or not Path(c["output_path"]).exists():
        raise HTTPException(404)
    return FileResponse(c["output_path"], media_type="video/mp4", filename=f"clip-{cid}.mp4")


@app.get("/api/clips/{cid}/cover")
def clip_cover(cid: int, fresh: bool = False):
    """The cover (YouTube thumbnail) for a clip; built on first request."""
    from . import covers

    c = db.get_clip(cid)
    if not c:
        raise HTTPException(404)
    path = Path(c["cover_path"]) if c.get("cover_path") else None
    if fresh or not path or not path.exists():
        path = covers.make(c)
    if not path:
        raise HTTPException(404, "no video left to make a cover from")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/clips/{cid}/cover")
async def set_cover(cid: int):
    """Rebuild the cover and set it on YouTube now (or as soon as YouTube finishes processing)."""
    from . import covers

    c = db.get_clip(cid)
    if not c or not c.get("youtube_id"):
        raise HTTPException(400, "the clip isn't on YouTube yet - its cover is set automatically after upload")
    if not has_youtube():
        raise HTTPException(400, "YouTube is not configured")
    asyncio.create_task(covers.apply(cid, wait_min=20))
    return {"ok": True}


@app.patch("/api/clips/{cid}")
def edit_clip(cid: int, body: dict):
    allowed = {k: v for k, v in body.items() if k in ("title", "description", "comment")}
    before = db.get_clip(cid)
    if before and "title" in allowed and (allowed["title"] or "").strip() and allowed["title"] != before.get("title"):
        decisions.record(before, "retitle", {"old": before.get("title"), "new": allowed["title"]})
    db.update_clip(cid, **allowed)
    return db.get_clip(cid)


@app.post("/api/clips/{cid}/approve")
async def approve(cid: int, now: bool = False, at: float | None = None, delay_minutes: float | None = None):
    """Schedule a clip. Default = the app picks the best slot; delay_minutes = that long from now; at = exact epoch time."""
    c = db.get_clip(cid)
    if not c or c["status"] not in ("ready", "draft"):
        raise HTTPException(400, "only clips in Ready or Drafts can be published")
    if not has_youtube():
        raise HTTPException(400, "YouTube is not configured - download the clip instead")
    target = None
    if not now and delay_minutes is not None:
        if delay_minutes <= 0 or delay_minutes > 60 * 24 * 180:
            raise HTTPException(400, "pick a delay between a few minutes and 180 days")
        target = time.time() + delay_minutes * 60
    elif not now and at is not None:
        if at < time.time() - 60 or at > time.time() + 86400 * 180:
            raise HTTPException(400, "pick a time in the future (within 180 days)")
        target = at
    trig = dict(c.get("trigger") or {})
    trig["want_at"] = target  # remembered in case YouTube's limit parks it in Drafts
    db.update_clip(cid, trigger=trig)
    try:
        await pipeline.publish(cid, now=now, at=target)
    except Exception as exc:  # noqa: BLE001
        if drafts.is_limit_error(exc):  # YouTube's upload limit: park it in Drafts, it uploads when the limit lifts
            drafts.block(str(exc))
            db.update_clip(cid, status="draft", stage=None,
                           error="YouTube upload limit reached - saved to Drafts, will upload automatically")
            return {**db.get_clip(cid), "drafted": True}
        raise HTTPException(502, str(exc))
    timing.record_approval(c)  # published as-is = the timing was right
    decisions.record(c, "approve")
    return db.get_clip(cid)


@app.post("/api/clips/{cid}/tiktok")
async def send_tiktok(cid: int):
    from . import tiktok

    c = db.get_clip(cid)
    if not c or not (c.get("output_path") or c.get("source_path")):
        raise HTTPException(400, "this clip has no video")
    if not tiktok.configured():
        raise HTTPException(400, "TikTok isn't connected - see the README (mac/tiktok_auth.py)")
    if c.get("tiktok_status") in ("rendering", "uploading", "PROCESSING_UPLOAD"):
        raise HTTPException(409, "already sending this clip to TikTok")
    db.update_clip(cid, tiktok_status="queued")
    asyncio.create_task(pipeline.send_to_tiktok(cid))
    return {"ok": True, "caption": tiktok.caption(c)}


@app.get("/api/clips/{cid}/tiktok-caption")
def tiktok_caption(cid: int):
    from . import tiktok

    c = db.get_clip(cid)
    if not c:
        raise HTTPException(404)
    return {"caption": tiktok.caption(c)}


@app.post("/api/clips/{cid}/draft")
def save_draft(cid: int):
    c = db.get_clip(cid)
    if not c or c["status"] != "ready" or not c.get("output_path"):
        raise HTTPException(400, "only Ready clips with a video can be saved to Drafts")
    db.update_clip(cid, status="draft", error=None)
    return {"ok": True}


@app.post("/api/clips/{cid}/undraft")
def undraft(cid: int):
    c = db.get_clip(cid)
    if not c or c["status"] != "draft":
        raise HTTPException(400, "that clip isn't a draft")
    db.update_clip(cid, status="ready", error=None)
    return {"ok": True}


@app.post("/api/clips/{cid}/star")
def star(cid: int, body: dict):
    if not db.get_clip(cid):
        raise HTTPException(404)
    db.update_clip(cid, starred=int(bool(body.get("starred"))))
    return {"ok": True}


@app.get("/api/drafts")
def get_drafts():
    return drafts.state()


@app.post("/api/drafts/upload-now")
async def drafts_upload_now():
    if not has_youtube():
        raise HTTPException(400, "YouTube is not configured")
    n = await drafts.tick(pipeline, force=True)
    return {"uploaded": n, **drafts.state()}


@app.post("/api/clips/{cid}/reject")
def reject(cid: int):
    c = db.get_clip(cid)
    if c and c["status"] != "rejected":
        decisions.record(c, "reject")
    db.update_clip(cid, status="rejected", error="rejected by you")
    return {"ok": True}


@app.post("/api/clips/{cid}/retry")
async def retry(cid: int):
    c = db.get_clip(cid)
    if not c or not c.get("source_path") or not Path(c["source_path"]).exists():
        raise HTTPException(400, "no source recording to retry from")
    trig = c.get("trigger") or {}
    from .moments import probe_duration

    offset = trig.get("offset")
    if offset is None:
        offset = max(0.0, probe_duration(Path(c["source_path"])) - float(db.setting("post_spike_sec")))
    db.update_clip(cid, error=None, attempts=0, trigger={**trig, "force": False})
    await pipeline.process(cid, float(offset))
    return {"ok": True}


@app.get("/api/clips/{cid}/timing")
def clip_timing(cid: int):
    c = db.get_clip(cid)
    if not c or not c.get("source_path") or not Path(c["source_path"]).exists():
        raise HTTPException(404, "the original recording for this clip is gone")
    from .moments import probe_duration

    return {"start": c["start"], "end": c["end"], "cuts": c.get("cuts"),
            "source_duration": probe_duration(Path(c["source_path"]))}


def _source(cid: int) -> Path:
    c = db.get_clip(cid)
    if not c or not c.get("source_path") or not Path(c["source_path"]).exists():
        raise HTTPException(404, "the original recording for this clip is gone")
    return Path(c["source_path"])


@app.get("/api/clips/{cid}/source")
def clip_source(cid: int):
    """The full original recording, for the timeline editor's preview."""
    return FileResponse(_source(cid), media_type="video/mp4")


@app.get("/api/clips/{cid}/filmstrip")
def clip_filmstrip(cid: int):
    """A strip of thumbnails across the whole recording (made once, then cached in the clip folder)."""
    src = _source(cid)
    out = src.parent / "filmstrip.jpg"
    if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
        from .moments import probe_duration

        n = 16
        dur = max(1.0, probe_duration(src))
        schedule.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src.name, "-vf",
                      f"fps={n / dur:.5f},scale=160:90:force_original_aspect_ratio=increase,crop=160:90,tile={n}x1",
                      "-frames:v", "1", "-q:v", "5", out.name], cwd=src.parent, timeout=180)
        if not out.exists():
            raise HTTPException(500, "couldn't make the filmstrip")
    return FileResponse(out, media_type="image/jpeg")


@app.get("/api/clips/{cid}/loudness")
def clip_loudness(cid: int):
    """Loudness per second (0-1), so fights and big moments stand out on the timeline."""
    from .moments import loudness_per_sec, probe_duration

    src = _source(cid)
    cache = src.parent / "loudness.json"
    if cache.exists() and cache.stat().st_mtime >= src.stat().st_mtime:
        return json.loads(cache.read_text())
    per = loudness_per_sec(src)
    dur = int(probe_duration(src)) + 1
    raw = [per.get(s, -70.0) for s in range(dur)]
    lo_v, hi_v = -50.0, max([v for v in raw if v > -70] or [-10.0])
    vals = [round(min(1.0, max(0.0, (v - lo_v) / max(1.0, hi_v - lo_v))), 3) for v in raw]
    data = {"per_sec": vals}
    cache.write_text(json.dumps(data))
    return data


class RecutIn(BaseModel):
    start: float
    end: float
    keep: list[list[float]] | None = None  # parts to keep, when you've cut pieces out of the middle


@app.post("/api/clips/{cid}/recut")
async def recut(cid: int, body: RecutIn):
    c = db.get_clip(cid)
    if not c or not c.get("source_path") or not Path(c["source_path"]).exists():
        raise HTTPException(400, "the original recording for this clip is gone")
    if c["status"] in ("processing", "recording", "queued"):
        raise HTTPException(409, "this clip is busy - try again when it's finished")
    if c["status"] in ("scheduled", "published"):
        raise HTTPException(400, "this clip is already on YouTube; re-cutting it here won't change the upload")
    from .moments import probe_duration

    dur = probe_duration(Path(c["source_path"]))
    start, end = max(0.0, body.start), min(dur, body.end)
    if end - start < 2:
        raise HTTPException(400, "a clip needs to be at least 2 seconds long")
    keep = None
    if body.keep:
        keep = sorted([round(max(start, a), 2), round(min(end, b), 2)] for a, b in body.keep if b - a >= 0.2)
        keep = [k for k in keep if k[1] - k[0] >= 0.2]
        if any(keep[i][0] < keep[i - 1][1] - 0.01 for i in range(1, len(keep))):
            raise HTTPException(400, "the parts overlap")
        if sum(b - a for a, b in keep) < 2:
            raise HTTPException(400, "keep at least 2 seconds")
        if len(keep) <= 1:
            keep = None
        else:
            start, end = keep[0][0], keep[-1][1]
    prev_status = c["status"]
    timing.record_adjustment(c, round(start, 2), round(end, 2))  # learn from it (no AI)
    db.update_clip(cid, status="processing", stage="re-cutting with your timing", error=None)

    async def run() -> None:
        try:
            await asyncio.to_thread(pipeline.recut_sync, cid, round(start, 2), round(end, 2), keep)
            if prev_status == "draft":
                db.update_clip(cid, status="draft")  # a re-cut draft stays in Drafts
        except Exception as exc:  # noqa: BLE001 - keep the previous version
            db.update_clip(cid, status=prev_status, stage=None, error=f"re-cut failed: {str(exc)[:500]}")

    asyncio.create_task(run())
    return {"ok": True}


def _editable_transcript(c: dict | None) -> dict:
    if not c:
        raise HTTPException(404)
    tr = c.get("transcript") if isinstance(c.get("transcript"), dict) else None
    if not tr or not tr.get("words"):
        raise HTTPException(400, "this clip has no captions (no speech was transcribed)")
    return tr


@app.get("/api/clips/{cid}/captions")
def get_captions(cid: int):
    c = db.get_clip(cid)
    tr = _editable_transcript(c)
    words = editor.apply_fixes(tr["words"])  # show what's actually on screen
    groups = editor.caption_groups(words, float(c["start"] or 0), float(c["end"] or 0))
    if c.get("cuts"):  # hide lines from parts you cut out
        inside = lambda w: any(a <= (w["s"] + w["e"]) / 2 < b for a, b in c["cuts"])  # noqa: E731
        groups = [g for g in groups if any(inside(words[i]) for i in g)]
    return {"groups": [{"id": ",".join(map(str, g)), "text": " ".join(words[i]["w"] for i in g)} for g in groups],
            "hook": c.get("hook") or "", "fixes": editor.caption_fixes()}


class CaptionsIn(BaseModel):
    groups: list[dict]
    hook: str | None = None
    remember: bool = True


@app.post("/api/clips/{cid}/captions")
async def save_captions(cid: int, body: CaptionsIn):
    """Your corrected caption lines replace the transcript words (timing is kept); then re-render. No AI."""
    c = db.get_clip(cid)
    tr = _editable_transcript(c)
    if c["status"] in ("processing", "recording", "queued"):
        raise HTTPException(409, "this clip is busy - try again when it's finished")
    if c["status"] in ("scheduled", "published"):
        raise HTTPException(400, "this clip is already on YouTube; editing it here won't change the upload")
    if not c.get("source_path") or not Path(c["source_path"]).exists():
        raise HTTPException(400, "the original recording for this clip is gone")
    words = [dict(w) for w in editor.apply_fixes(tr["words"])]
    fixes = editor.caption_fixes()
    learned = {}
    edits = []
    for g in body.groups:
        try:
            idx = [int(x) for x in str(g.get("id", "")).split(",") if x != ""]
        except ValueError:
            continue
        if not idx or any(i < 0 or i >= len(words) for i in idx):
            continue
        new = " ".join(str(g.get("text") or "").split())[:200]
        old = " ".join(words[i]["w"] for i in idx)
        if new != old:
            edits.append((idx, new))
    for idx, new in sorted(edits, key=lambda e: e[0][0], reverse=True):  # back to front keeps indexes valid
        olds = [words[i] for i in idx]
        tokens = new.split()
        if body.remember and len(tokens) == len(olds):
            for o, n in zip(olds, tokens):
                ko, kn = editor._norm(o["w"]), editor._norm(n)
                # only real spelling fixes: 3+ letters, and the new word resembles the old one
                # (so fixing a line like "f just said" -> "HutchMF just said" doesn't turn every "f" into a name)
                if ko and kn and ko != kn and len(ko) >= 3 and difflib.SequenceMatcher(None, ko, kn).ratio() >= 0.5:
                    learned[ko] = n.rstrip(".,!?;:")
        s, e = olds[0]["s"], olds[-1]["e"]
        total = sum(max(1, len(t)) for t in tokens) or 1
        repl, t = [], s
        for tok in tokens:  # spread the line's time across the new words by length
            d = (e - s) * max(1, len(tok)) / total
            repl.append({"w": tok, "s": round(t, 2), "e": round(t + d, 2)})
            t += d
        words[idx[0]:idx[-1] + 1] = repl
    if learned:
        fixes.update(learned)
        db.ex("INSERT INTO settings(key, value) VALUES('_caption_fixes', ?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(fixes),))
    changes = {"transcript": {**tr, "words": words}}
    if body.hook is not None:
        changes["hook"] = " ".join(body.hook.split())[:80]
    if not edits and changes.get("hook", c.get("hook")) == c.get("hook"):
        return {"ok": True, "changed": 0}
    prev_status = c["status"]
    db.update_clip(cid, **changes, status="processing", stage="re-rendering with your captions", error=None)
    start, end = float(c["start"] or 0), float(c["end"] or 0)

    async def run() -> None:
        try:
            await asyncio.to_thread(pipeline.recut_sync, cid, start, end)
            if prev_status != "ready":
                db.update_clip(cid, status=prev_status)  # a draft stays a draft, etc.
            db.log(f"clip #{cid}: captions edited by you ({len(edits)} line(s))", channel=c["channel"])
        except Exception as exc:  # noqa: BLE001
            db.update_clip(cid, status=prev_status, stage=None, error=f"caption re-render failed: {str(exc)[:500]}")

    asyncio.create_task(run())
    return {"ok": True, "changed": len(edits), "learned": learned}


@app.delete("/api/caption-fixes/{word}")
def forget_caption_fix(word: str):
    fixes = editor.caption_fixes()
    fixes.pop(word, None)
    db.ex("INSERT INTO settings(key, value) VALUES('_caption_fixes', ?) "
          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(fixes),))
    return {"fixes": fixes}


@app.get("/api/calendar")
def calendar(start: float, end: float):
    """Everything with a go-live time between start and end: scheduled + published Shorts, and drafts
    waiting with a time you picked."""
    items = []
    for c in db.q("""SELECT id, title, channel, status, publish_at, published_at, youtube_id, views, cover_path,
                            tiktok_status FROM clips
                     WHERE youtube_id IS NOT NULL AND COALESCE(published_at, publish_at) BETWEEN ? AND ?""",
                  (start, end)):
        items.append({**c, "time": c["published_at"] or c["publish_at"],
                      "has_cover": bool(c["cover_path"] and Path(c["cover_path"]).exists())})
    for c in db.q("SELECT id, title, channel, status, trigger, cover_path FROM clips WHERE status='draft'"):
        want = (json.loads(c["trigger"] or "{}") or {}).get("want_at")
        if want and start <= want <= end:
            items.append({"id": c["id"], "title": c["title"], "channel": c["channel"], "status": "draft",
                          "time": want, "has_cover": False})
    waiting = db.one("SELECT COUNT(*) n FROM clips WHERE status='draft'")["n"]
    nxt = db.one("SELECT id, title, publish_at FROM clips WHERE status='scheduled' AND publish_at > ? "
                 "ORDER BY publish_at LIMIT 1", (time.time(),))
    return {"items": sorted(items, key=lambda i: i["time"]), "drafts_waiting": waiting, "next": nxt}


@app.get("/api/report/weekly")
def weekly_report_preview():
    from . import report

    return {"text": report.build()}


@app.post("/api/report/weekly")
async def weekly_report_send():
    from . import report

    if not (env("DISCORD_WEBHOOK_URL") or env("SLACK_WEBHOOK_URL")):
        raise HTTPException(400, "Discord/Slack isn't connected - add DISCORD_WEBHOOK_URL to .env")
    return {"text": await report.send(mark_week=False)}


@app.post("/api/clips/{cid}/force")
async def force_through(cid: int):
    """Push a rejected/failed clip to Ready, overriding the critic and the 'not clip-worthy' decision."""
    c = db.get_clip(cid)
    if not c:
        raise HTTPException(404)
    if c["status"] not in ("rejected", "failed"):
        raise HTTPException(400, "only rejected or failed clips can be forced through")
    decisions.record(c, "force")
    if c.get("output_path") and Path(c["output_path"]).exists():
        db.update_clip(cid, status="ready", stage=None, error=None)
        db.log(f"clip #{cid} approved by you despite the critic", channel=c["channel"])
        return {"ok": True, "rerendered": False}
    if not c.get("source_path") or not Path(c["source_path"]).exists():
        raise HTTPException(400, "no recording left for this clip to render from")
    trig = c.get("trigger") or {}
    offset = trig.get("offset")
    if offset is None:
        from .moments import probe_duration

        offset = max(0.0, probe_duration(Path(c["source_path"])) - float(db.setting("post_spike_sec")))
    db.update_clip(cid, error=None, attempts=0, trigger={**trig, "force": True})
    await pipeline.process(cid, float(offset))
    return {"ok": True, "rerendered": True}


@app.delete("/api/clips/{cid}")
def delete_clip(cid: int):
    c = db.get_clip(cid)
    if not c:
        raise HTTPException(404)
    import shutil

    from .config import CLIPS_DIR

    from .safety import remove

    remove(CLIPS_DIR / str(int(cid)))
    db.ex("DELETE FROM clips WHERE id=?", (cid,))
    return {"ok": True}


# ---------------- settings, rules, events ----------------

@app.get("/api/settings")
def get_settings():
    return db.get_settings()


@app.put("/api/settings")
def put_settings(body: dict):
    if "pause_mode" in body and body["pause_mode"] not in schedule.PAUSE_MODES:
        raise HTTPException(400, f"pause_mode must be one of {', '.join(schedule.PAUSE_MODES)}")
    if "watermark_position" in body and body["watermark_position"] not in (
            "top-left", "top-right", "bottom-left", "bottom-right"):
        raise HTTPException(400, "watermark position must be top-left, top-right, bottom-left or bottom-right")
    if "compilation_day" in body and str(body["compilation_day"]).strip().lower() not in compilation.DAYS:
        raise HTTPException(400, "compilation day must be a day of the week, e.g. Sunday")
    if "compilation_time" in body:
        try:
            compilation.parse_time(body["compilation_time"])
        except ValueError:
            raise HTTPException(400, "compilation time should look like 6 PM or 6:30 PM")
    for key in ("work_hours", "pause_hours"):
        if key in body:
            schedule.parse_hours(body[key])  # raises ValueError -> 400 with a readable message
    if "timezone" in body:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(str(body["timezone"]))
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(400, f"unknown time zone {body['timezone']!r}")
    old = db.setting("pause_mode")
    out = db.update_settings(body)
    if out["pause_mode"] != old:
        db.log({"running": "resumed", "editing": "editing paused (still recording)",
                "all": "paused everything"}[out["pause_mode"]])
    return out


@app.get("/api/rules")
def rules():
    return db.q("SELECT * FROM rules ORDER BY active DESC, id DESC")


@app.post("/api/rules")
def add_rule(body: dict):
    text = str(body.get("text", "")).strip()
    if not text:
        raise HTTPException(400, "empty rule")
    rid = db.ex("INSERT INTO rules(text, source, active, created_at) VALUES(?, 'manual', 1, ?)", (text, time.time()))
    return db.one("SELECT * FROM rules WHERE id=?", (rid,))


@app.patch("/api/rules/{rid}")
def toggle_rule(rid: int, body: dict):
    db.ex("UPDATE rules SET active=? WHERE id=?", (int(bool(body.get("active"))), rid))
    return {"ok": True}


@app.delete("/api/rules/{rid}")
def delete_rule(rid: int):
    db.ex("DELETE FROM rules WHERE id=?", (rid,))
    return {"ok": True}


@app.get("/api/events")
def events(limit: int = 200):
    return db.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/api/timing-learning")
def timing_learning():
    return timing.overview()


@app.delete("/api/timing-learning")
def reset_timing_learning():
    db.ex("DELETE FROM timing_samples")
    db.log("timing learning reset")
    return timing.overview()


@app.get("/api/decisions")
def decisions_summary():
    return decisions.summary()


@app.get("/api/posting-times")
def posting_times():
    from . import posting

    s = posting.stats()
    s["labels"] = [schedule.fmt_minutes(h * 60) for h in s["hours"]]
    s["tz_label"] = schedule.tz_label()
    s["enabled"] = bool(db.setting("smart_posting"))
    return s


@app.get("/api/discovery")
def get_discovery():
    from .config import has_twitch_api

    return {"enabled": bool(db.setting("discovery_enabled")), "twitch_api": has_twitch_api(),
            "suggestions": discovery.suggestions()}


@app.post("/api/discovery/scan")
async def scan_discovery():
    try:
        n = await discovery.scan(monitor)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))
    return {"seen": n, "suggestions": discovery.suggestions()}


@app.post("/api/discovery/{login}/dismiss")
def dismiss_discovery(login: str):
    db.ex("UPDATE discovered SET dismissed=1 WHERE login=?", (login.lower(),))
    return {"ok": True}


@app.get("/api/storage")
async def get_storage():
    from . import storage

    return await asyncio.to_thread(storage.usage)


@app.post("/api/storage/cleanup")
async def run_cleanup():
    from . import storage

    return await asyncio.to_thread(storage.cleanup)


# ---- sign back in from the dashboard (YouTube / TikTok) ----
SIGNIN = {"youtube": ("youtube_auth.py", ("YOUTUBE_REFRESH_TOKEN",)),
          "tiktok": ("tiktok_auth.py", ("TIKTOK_REFRESH_TOKEN", "TIKTOK_OPEN_ID", "TIKTOK_TOKEN_SAVED_AT"))}
_signin: dict = {}  # which -> {"proc", "started", "log", "applied"}


@app.post("/api/signin/{which}")
def signin_start(which: str):
    """Run the same sign-in script as Terminal would: a Google/TikTok window opens on the Mac."""
    if which not in SIGNIN:
        raise HTTPException(404)
    cur = _signin.get(which)
    if cur and cur["proc"].poll() is None:
        return {"state": "running"}
    import subprocess
    import sys

    from .config import DATA_DIR

    log = DATA_DIR / f"{which}_signin.log"
    proc = subprocess.Popen([sys.executable, str(ROOT / "mac" / SIGNIN[which][0])], cwd=ROOT,
                            stdout=log.open("w"), stderr=subprocess.STDOUT)
    _signin[which] = {"proc": proc, "started": time.time(), "log": log, "applied": False}
    return {"state": "running"}


@app.get("/api/signin/{which}")
async def signin_status(which: str):
    cur = _signin.get(which)
    if which not in SIGNIN or not cur:
        return {"state": "idle"}
    rc = cur["proc"].poll()
    if rc is None:
        if time.time() - cur["started"] > 600:  # nobody clicked Allow
            cur["proc"].kill()
            return {"state": "failed", "detail": "the sign-in window wasn't finished within 10 minutes - try again"}
        return {"state": "running"}
    if rc != 0:
        tail = cur["log"].read_text(errors="ignore")[-300:] if cur["log"].exists() else ""
        return {"state": "failed", "detail": tail.strip().splitlines()[-1] if tail.strip() else "sign-in failed"}
    if not cur["applied"]:  # use the new sign-in right away - no restart
        from . import config, publisher, tiktok

        config.reload_env(*SIGNIN[which][1])
        if which == "youtube":
            publisher._token = None
            health._last_youtube_check = 0.0
        else:
            tiktok._access = None
        health.ok(which)
        await health.check(monitor)
        cur["applied"] = True
        db.log(f"{which} sign-in renewed from the dashboard")
    return {"state": "done"}


@app.post("/api/health/check")
async def health_check_now():
    await health.check(monitor)
    return health.active()


@app.get("/api/compilations")
def list_compilations():
    rows = db.q("SELECT * FROM compilations ORDER BY id DESC LIMIT 10")
    for r in rows:
        r["clip_ids"] = json.loads(r["clip_ids"] or "[]")
    return rows


@app.post("/api/compilations/build")
async def build_compilation(days: int = 7):
    if db.one("SELECT id FROM compilations WHERE status='building'"):
        raise HTTPException(409, "a compilation is already being built")
    if len(compilation.pick_clips(days)) < 3:
        raise HTTPException(400, "need at least 3 good clips from the last week to build a compilation")

    async def run():
        try:
            await asyncio.to_thread(compilation.build, days)
        except Exception as exc:  # noqa: BLE001
            db.log(f"compilation failed: {exc}", "error")

    asyncio.create_task(run())
    return {"ok": True}


@app.get("/api/compilations/{comp_id}/video")
def compilation_video(comp_id: int):
    c = db.one("SELECT path FROM compilations WHERE id=?", (comp_id,))
    if not c or not c["path"] or not Path(c["path"]).exists():
        raise HTTPException(404)
    return FileResponse(c["path"], media_type="video/mp4", filename=f"best-of-{comp_id}.mp4")


@app.post("/api/compilations/{comp_id}/approve")
async def approve_compilation(comp_id: int, now: bool = False):
    try:
        await asyncio.to_thread(compilation.publish, comp_id, now)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))
    return {"ok": True}


@app.delete("/api/compilations/{comp_id}")
def delete_compilation(comp_id: int):
    compilation.delete(comp_id)
    return {"ok": True}


@app.post("/api/learn-now")
async def learn_now():
    await learner.tick(force=True)
    return {"ok": True}


@app.exception_handler(ValueError)
async def value_error(_req: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
