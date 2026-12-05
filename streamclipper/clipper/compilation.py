"""Weekly "Best of" compilation: the week's top clips as one landscape countdown video (#N -> #1).

Built from the original 16:9 recordings when they're still on disk (sharper, fills the screen), otherwise from
the vertical Short centred over a blurred background. Intro and outro cards, a rank/streamer label on each
clip, and a description with timestamps + streamer credits. Goes to the Clips tab for your approval.
"""

import json
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import db, editor, publisher, schedule
from .config import DATA_DIR, has_youtube

W, H = 1920, 1080
COMP_DIR = DATA_DIR / "compilations"
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
ENC = ["-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p", "-r", "30",
       "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]


def _ffmpeg(args: list[str], cwd: Path) -> None:
    r = schedule.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True,
                     cwd=cwd)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr[-600:]}")


def pick_clips(days: int = 7, n: int = 10) -> list[dict]:
    """Top clips of the last `days`: by views when published, otherwise by critic score."""
    rows = db.q("""SELECT * FROM clips WHERE status IN ('ready','draft','scheduled','published') AND detected_at > ?""",
                (time.time() - days * 86400,))
    rows = [db.clip_row(r) for r in rows]
    usable = []
    for r in rows:
        src_ok = r.get("source_path") and Path(r["source_path"]).exists() and r.get("end")
        out_ok = r.get("output_path") and Path(r["output_path"]).exists()
        if src_ok or out_ok:
            usable.append(r)

    def rank(r):
        score = (r.get("scores") or {}).get("overall") if isinstance(r.get("scores"), dict) else None
        return (r.get("views") or 0, score or 0)

    usable.sort(key=rank, reverse=True)
    return usable[:n]


def _card(text_lines: list[tuple[str, int, tuple]], path: Path) -> None:
    from PIL import Image, ImageDraw

    b = editor.brand()
    img = Image.new("RGB", (W, H), (14, 15, 19))
    draw = ImageDraw.Draw(img)
    y = H // 2 - 40 * len(text_lines)
    if b["logo"]:
        logo = editor._logo(b["logo"], 220)
        img.paste(logo, (W // 2 - 110, y - 260), logo)
    for text, size, colour in text_lines:
        font = editor._font(size)
        draw.text((W // 2, y), text, font=font, fill=colour, anchor="mm", stroke_width=max(2, size // 14),
                  stroke_fill=(0, 0, 0))
        y += int(size * 1.35)
    img.save(path)


def _label(rank: int, clip: dict, path: Path, watermark: bool = True) -> None:
    from PIL import Image, ImageDraw

    b = editor.brand()
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    badge = f"#{rank}"
    name = clip.get("channel") or ""
    title = (clip.get("title") or "")[:70]
    draw.rounded_rectangle((50, H - 250, 50 + 170, H - 80), radius=24, fill=b["hi"])
    draw.text((50 + 85, H - 165), badge, font=editor._font(96), fill=(0, 0, 0, 255), anchor="mm")
    draw.text((250, H - 205), name, font=editor._font(56), fill=(255, 255, 255, 255), anchor="lm",
              stroke_width=5, stroke_fill=(0, 0, 0, 255))
    draw.text((250, H - 130), title, font=editor._font(40), fill=(255, 255, 255, 230), anchor="lm",
              stroke_width=4, stroke_fill=(0, 0, 0, 255))
    if watermark and b["watermark"] and b["handle"]:
        draw.text((W - 50, 50), b["handle"], font=editor._font(34), fill=(255, 255, 255, 200), anchor="ra",
                  stroke_width=3, stroke_fill=(0, 0, 0, 160))
    img.save(path)


def _still(card: Path, seconds: float, out: Path, work: Path) -> None:
    _ffmpeg(["-loop", "1", "-t", f"{seconds}", "-i", card.name, "-f", "lavfi", "-t", f"{seconds}", "-i",
             "anullsrc=r=48000:cl=stereo", "-vf", "fps=30,format=yuv420p", "-shortest", *ENC, out.name], work)


def _segment(rank: int, clip: dict, out: Path, work: Path) -> float:
    label = work / f"label{rank}.png"
    src = Path(clip["source_path"]) if clip.get("source_path") else None
    from_source = bool(src and src.exists() and clip.get("end"))
    _label(rank, clip, label, watermark=from_source)  # the vertical Short already carries its own watermark
    if from_source:
        start, dur = float(clip["start"] or 0), float(clip["end"]) - float(clip["start"] or 0)
        inputs = ["-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(src.resolve())]
        vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1[base];")
    else:  # fall back to the vertical Short over a blurred copy of itself
        short = Path(clip["output_path"]).resolve()
        dur = max(1.0, float(clip["end"] or 0) - float(clip["start"] or 0)) if clip.get("end") else None
        inputs = ["-i", str(short)] if not dur else ["-t", f"{dur:.2f}", "-i", str(short)]
        vf = (f"[0:v]split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:3,"
              f"eq=brightness=-0.2[bg];[b]scale=-2:{H}[fg];[bg][fg]overlay=(W-w)/2:0,setsar=1[base];")
    vf += "[base][1:v]overlay=0:0:enable='lt(t,4.5)',fps=30,format=yuv420p[v]"
    _ffmpeg([*inputs, "-i", label.name, "-filter_complex", vf + ";[0:a]aresample=48000,loudnorm=I=-14:TP=-1.5[a]",
             "-map", "[v]", "-map", "[a]", *ENC, out.name], work)
    from .moments import probe_duration

    return probe_duration(out)


def _ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def build(days: int = 7, n: int | None = None) -> int:
    """Build a compilation; returns its id. Runs in a worker thread (slow)."""
    n = n or int(db.setting("compilation_size"))
    clips = pick_clips(days, n)
    if len(clips) < 3:
        # don't retry every hour for the rest of the week
        db.ex("INSERT INTO settings(key, value) VALUES('_comp_skip', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (schedule.now_local().strftime("%G-W%V"),))
        raise RuntimeError(f"only {len(clips)} usable clip(s) from the last {days} days - need at least 3")
    now = schedule.now_local()
    label = f"{(now - timedelta(days=days)).strftime('%b %-d')}–{now.strftime('%b %-d')}"
    cid = db.ex("INSERT INTO compilations(created, week, status, clip_ids, title) VALUES(?,?,?,?,?)",
                (time.time(), now.strftime("%G-W%V"), "building", json.dumps([c["id"] for c in clips]), ""))
    work = COMP_DIR / str(cid)
    work.mkdir(parents=True, exist_ok=True)
    try:
        b = editor.brand()
        k = len(clips)
        _card([(f"TOP {k} STREAMER MOMENTS", 110, b["hi"]), (f"THIS WEEK · {label.upper()}", 56, (255, 255, 255))],
              work / "intro.png")
        _still(work / "intro.png", 2.5, work / "s000.mp4", work)
        parts, chapters, t = ["s000.mp4"], [("0:00", "Intro")], 2.5
        ordered = list(reversed(clips))  # countdown: #k first, #1 last
        for i, clip in enumerate(ordered):
            rank = k - i
            seg = work / f"s{i + 1:03d}.mp4"
            d = _segment(rank, clip, seg, work)
            parts.append(seg.name)
            chapters.append((_ts(t), f"#{rank} {clip.get('channel')} - {clip.get('title') or 'moment'}"))
            t += d
        _card([(b["end_text"].upper() or "FOLLOW FOR MORE", 96, b["hi"]), (b["handle"], 56, (255, 255, 255)),
               ("New moments every day", 44, (200, 200, 200))], work / "outro.png")
        _still(work / "outro.png", 3.0, work / "s999.mp4", work)
        parts.append("s999.mp4")
        (work / "list.txt").write_text("".join(f"file '{p}'\n" for p in parts))
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "-movflags", "+faststart",
                 "compilation.mp4"], work)
        streamers = sorted({c.get("channel") for c in clips if c.get("channel")})
        title = f"Top {k} Streamer Moments This Week ({label})"
        desc = (f"The {k} best streamer moments from {label}, counted down.\n\n"
                + "\n".join(f"{ts} {txt}" for ts, txt in chapters)
                + "\n\nStreamers featured (go follow them!):\n"
                + "\n".join(f"- {s}: https://twitch.tv/{s}" for s in streamers)
                + f"\n\nNew moments every day on {b['handle'] or 'this channel'}.\n#streamer #twitch #gaming")
        from .safety import remove

        for p in work.glob("s*.mp4"):
            remove(p)
        db.ex("UPDATE compilations SET status='ready', path=?, title=?, description=?, duration=? WHERE id=?",
              (str(work / "compilation.mp4"), title, desc, t + 3.0, cid))
        db.log(f"weekly compilation #{cid} ready: {title}")
        return cid
    except Exception as exc:
        db.ex("UPDATE compilations SET status='failed', error=? WHERE id=?", (str(exc)[:1000], cid))
        raise


def due() -> bool:
    """True when this week's compilation should be built now (ET)."""
    cfg = db.get_settings()
    if not cfg["compilation_enabled"]:
        return False
    now = schedule.now_local(cfg)
    week = now.strftime("%G-W%V")
    if db.one("SELECT id FROM compilations WHERE week=? AND status != 'failed'", (week,)):
        return False
    skip = db.one("SELECT value FROM settings WHERE key='_comp_skip'")
    if skip and skip["value"] == week:
        return False
    day = DAYS.index(cfg["compilation_day"].strip().lower()) if cfg["compilation_day"].strip().lower() in DAYS else 6
    hour = parse_time(cfg["compilation_time"])
    return now.weekday() > day or (now.weekday() == day and now.hour * 60 + now.minute >= hour)


def parse_time(text: str) -> int:
    """'6 PM' / '6:30pm' / '18:00' -> minutes after midnight."""
    t = str(text).strip().lower().replace(" ", "")
    pm, am = t.endswith("pm"), t.endswith("am")
    t = t.rstrip("apm")
    h, _, m = t.partition(":")
    h, m = int(h or 0), int(m or 0)
    if pm and h < 12:
        h += 12
    if am and h == 12:
        h = 0
    return (h % 24) * 60 + m


def publish(comp_id: int, now: bool = False) -> str:
    c = db.one("SELECT * FROM compilations WHERE id=?", (comp_id,))
    if not c or c["status"] != "ready":
        raise RuntimeError("only a ready compilation can be published")
    if not has_youtube():
        raise RuntimeError("YouTube is not configured - download it instead")
    publish_at = None if now else publisher.next_slot()
    vid = publisher.upload_video(Path(c["path"]), c["title"], c["description"],
                                 ["streamer moments", "twitch", "best of", "compilation"], publish_at)
    db.ex("UPDATE compilations SET status=?, youtube_id=?, publish_at=? WHERE id=?",
          ("scheduled" if publish_at else "published", vid, publish_at or time.time(), comp_id))
    db.log(f"weekly compilation #{comp_id} uploaded to YouTube ({vid})")
    return vid


def delete(comp_id: int) -> None:
    from .safety import remove

    remove(COMP_DIR / str(int(comp_id)))
    db.ex("DELETE FROM compilations WHERE id=?", (comp_id,))
