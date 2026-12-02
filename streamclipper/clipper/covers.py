"""cover: a thumbnail image for each Short, set on YouTube once the video has finished processing.

The cover is only the thumbnail (channel page, search, subscriptions, suggested videos). It's never part of
the video. Built from the punchline frame in the same layout as the edit, with the hook text, the streamer's
name and a gradient border so your videos stand out on the channel page. No AI credits.
"""

import asyncio
import time
from pathlib import Path

from . import db, editor, publisher, schedule
from .config import has_youtube

W, H = editor.W, editor.H
MAX_BYTES = 2_000_000  # stay under YouTube's older 2 MB thumbnail limit to be safe
WAIT_MIN = 40  # how long to wait for YouTube's processing after an upload


def _colours(spec: str) -> list[tuple]:
    parts = [p.strip() for p in str(spec or "").replace(" ", ",").split(",") if p.strip()]
    return [editor._hex(p, None) for p in parts if editor._hex(p, None)]


def _frame(clip: dict, folder: Path) -> Path | None:
    """The punchline moment in the clip's layout (cam on top / blurred fill), without captions."""
    out = folder / "cover_frame.png"
    trig = clip.get("trigger") or {}
    start, end = float(clip.get("start") or 0), float(clip.get("end") or 0)
    punch = trig.get("punch_at")
    t = punch if punch is not None and start <= punch <= end else start + max(0.0, (end - start) * 0.4)
    src = Path(clip["source_path"]) if clip.get("source_path") else None
    streamer = db.get_streamer(clip["streamer_id"]) if clip.get("streamer_id") else None
    cam = (streamer or {}).get("cam")
    if src and src.exists():
        if cam:
            cx, cy, cw, ch = (cam[k] for k in ("x", "y", "w", "h"))
            graph = (f"[0:v]split[s1][s2];"
                     f"[s1]crop=iw*{cw}:ih*{ch}:iw*{cx}:ih*{cy},scale={W}:{editor.CAM_H}:force_original_aspect_ratio=increase,"
                     f"crop={W}:{editor.CAM_H},setsar=1[cam];"
                     f"[s2]crop=ih*{W}/{editor.GAME_H}:ih,scale={W}:{editor.GAME_H},setsar=1[game];"
                     f"[cam][game]vstack=inputs=2[v]")
        else:
            graph = (f"[0:v]split[a][b];"
                     f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:3,eq=brightness=-0.15[bg];"
                     f"[b]scale={W}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v]")
        cmd = ["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
               "-filter_complex", graph, "-map", "[v]", out.name]
    elif clip.get("output_path") and Path(clip["output_path"]).exists():  # recording cleaned up: use the edit
        cmd = ["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{max(0.0, t - start):.2f}", "-i",
               str(Path(clip["output_path"])), "-frames:v", "1", "-vf", f"scale={W}:{H}", out.name]
    else:
        return None
    r = schedule.run(cmd, cwd=folder, capture_output=True, text=True, timeout=120)
    return out if r.returncode == 0 and out.exists() else None


def _wrap(draw, text: str, size: int, max_w: int) -> list[str]:
    font = editor._font(size)
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and draw.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return lines + ([cur] if cur else [])


def make(clip: dict) -> Path | None:
    """Build cover.jpg in the clip's folder. Returns its path, or None if there's no video to take it from."""
    from PIL import Image, ImageDraw

    from .config import CLIPS_DIR

    cfg = db.get_settings()
    b = editor.brand()
    folder = CLIPS_DIR / str(clip["id"])
    folder.mkdir(parents=True, exist_ok=True)
    frame = _frame(clip, folder)
    if not frame:
        return None
    img = Image.open(frame).convert("RGBA").resize((W, H))

    # text: the hook (fallback: title), huge, on a soft dark band so it reads at thumbnail size
    text = (clip.get("hook") or clip.get("title") or "").upper().replace("#SHORTS", "").strip()
    if text:
        draw = ImageDraw.Draw(img)
        size = 150
        lines = _wrap(draw, text, size, W - 140)
        while (len(lines) > 3 or any(draw.textlength(ln, font=editor._font(size)) > W - 140 for ln in lines)) and size > 70:
            size -= 10
            lines = _wrap(draw, text, size, W - 140)
        lines = lines[:3]
        line_h = int(size * 1.08)
        cam = (db.get_streamer(clip["streamer_id"]) or {}).get("cam") if clip.get("streamer_id") else None
        # just below the cam (never over the streamer's face), or upper-middle for full-frame clips
        top = editor.CAM_H + 70 if cam else int(H * 0.40) - len(lines) * line_h // 2
        band = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        bd = ImageDraw.Draw(band)
        for i in reversed(range(60)):  # feathered band: widest + faintest first, darkest in the middle
            bd.rectangle([0, top - 40 - i, W, top + len(lines) * line_h + 40 + i], fill=(0, 0, 0, int(140 * (1 - i / 60))))
        img.alpha_composite(band)
        draw = ImageDraw.Draw(img)
        for i, ln in enumerate(lines):
            colour = b["hi"] if i % 2 == 0 else b["text"]
            editor._draw_line(draw, [(ln, colour)], top + i * line_h + line_h // 2, size, max(6, size // 11))

    # streamer name tag, top-left (YouTube puts the view count bottom-left on the Shorts tab)
    name = ""
    if clip.get("streamer_id"):
        s = db.get_streamer(clip["streamer_id"]) or {}
        name = s.get("display_name") or s.get("channel") or ""
    name = name or clip.get("channel") or ""
    if name:
        draw = ImageDraw.Draw(img)
        font = editor._font(56)
        tw = draw.textlength(name, font=font)
        x0, y0 = 70, 90
        draw.rounded_rectangle([x0, y0, x0 + tw + 60, y0 + 92], radius=46, fill=(0, 0, 0, 190))
        draw.text((x0 + 30, y0 + 46), name, font=font, anchor="lm", fill=b["hi"])

    # gradient border
    cols = _colours(cfg.get("cover_border", ""))
    if cols:
        c1, c2 = cols[0], cols[-1]
        grad = Image.linear_gradient("L").resize((W, H))  # top colour -> bottom colour
        border = Image.composite(Image.new("RGBA", (W, H), c2), Image.new("RGBA", (W, H), c1), grad)
        thick = 34
        mask = Image.new("L", (W, H), 255)
        ImageDraw.Draw(mask).rounded_rectangle([thick, thick, W - thick, H - thick], radius=40, fill=0)
        img.paste(border, (0, 0), mask)

    out = folder / "cover.jpg"
    rgb = img.convert("RGB")
    for q in (92, 85, 78, 70, 60):
        rgb.save(out, "JPEG", quality=q, optimize=True)
        if out.stat().st_size <= MAX_BYTES:
            break
    db.update_clip(clip["id"], cover_path=str(out))
    return out


def try_set(cid: int) -> str:
    """One attempt: returns 'set', 'waiting' (YouTube still processing) or raises."""
    clip = db.get_clip(cid)
    if not clip or not clip.get("youtube_id"):
        raise RuntimeError("clip isn't on YouTube")
    state = publisher.processing_status(clip["youtube_id"])
    if state == "failed":
        raise RuntimeError("YouTube failed to process the video")
    if state != "succeeded":
        return "waiting"
    path = make(clip)
    if not path:
        raise RuntimeError("no video left to make a cover from")
    publisher.set_thumbnail(clip["youtube_id"], path)
    db.update_clip(cid, thumb_status="set")
    db.log(f"clip #{cid}: cover set on YouTube", channel=clip["channel"])
    return "set"


async def apply(cid: int, wait_min: int = WAIT_MIN) -> None:
    """After an upload: wait for YouTube to finish processing, then set the cover."""
    db.update_clip(cid, thumb_status="pending")
    deadline = time.time() + wait_min * 60
    while True:
        try:
            if await asyncio.to_thread(try_set, cid) == "set":
                return
        except Exception as exc:  # noqa: BLE001
            db.update_clip(cid, thumb_status=f"failed: {str(exc)[:240]}")
            db.log(f"clip #{cid}: cover not set: {exc}", "warn")
            return
        if time.time() > deadline:
            return  # stays 'pending': the hourly pass tries again
        await asyncio.sleep(60)


async def retry_pending() -> None:
    """Hourly: covers still waiting (e.g. the app restarted mid-wait)."""
    if not has_youtube():
        return
    for c in db.q("SELECT id FROM clips WHERE thumb_status='pending' AND youtube_id IS NOT NULL LIMIT 10"):
        try:
            await asyncio.to_thread(try_set, c["id"])
        except Exception as exc:  # noqa: BLE001
            db.update_clip(c["id"], thumb_status=f"failed: {str(exc)[:240]}")
