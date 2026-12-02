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


# ---------- "luxe" style: metallic gold frame, gold lettering, vignette ----------
# Colours come from your brand's highlight colour (Settings -> Branding), so covers match the channel's yellow.
GOLD_STOPS = [(0.0, (255, 240, 90)), (0.5, (255, 226, 0)), (1.0, (232, 190, 0))]
TEXT_GOLD = [(0.0, (255, 250, 200)), (1.0, (255, 232, 40))]


def _mix(c, other, k):
    return tuple(int(round(c[i] + (other[i] - c[i]) * k)) for i in range(3))


def _theme(hi) -> None:
    """Frame: a gentle shift around the brand colour. Text: pale tint -> brand colour (barely-there gradient)."""
    global GOLD_STOPS, TEXT_GOLD
    base = tuple(hi[:3])
    GOLD_STOPS = [(0.0, _mix(base, (255, 255, 255), 0.30)), (0.5, base), (1.0, _mix(base, (0, 0, 0), 0.12))]
    TEXT_GOLD = [(0.0, _mix(base, (255, 255, 255), 0.70)), (1.0, _mix(base, (255, 255, 255), 0.08))]


def _ramp(stops, t):
    import numpy as np

    xs = [s for s, _ in stops]
    return np.stack([np.interp(t, xs, [c[i] for _, c in stops]) for i in range(3)], axis=-1)


def _metal(w: int, h: int, stops=None, diagonal: bool = True):
    """A smooth gradient image (diagonal by default)."""
    import numpy as np
    from PIL import Image

    stops = stops or GOLD_STOPS
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    t = ((xx / w) * 0.55 + (yy / h) * 0.45) if diagonal else yy / h
    rgb = _ramp(stops, np.clip(t, 0, 1)).astype(np.uint8)
    return Image.fromarray(rgb, "RGB").convert("RGBA")


def _vignette(img, strength: int = 90):
    import numpy as np
    from PIL import Image

    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    d = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2) / 1.42
    a = (np.clip((d - 0.45) / 0.55, 0, 1) ** 1.6 * strength).astype(np.uint8)
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shade.putalpha(Image.fromarray(a, "L"))
    img.alpha_composite(shade)


def _gold_text(img, lines: list[str], top: int, size: int, line_h: int) -> None:
    """Gold-gradient lettering with a dark edge and a soft drop shadow."""
    from PIL import Image, ImageDraw, ImageFilter

    font = editor._font(size)
    stroke = max(3, size // 26)
    mask = Image.new("L", (W, H), 0)
    edge = Image.new("L", (W, H), 0)
    md, ed = ImageDraw.Draw(mask), ImageDraw.Draw(edge)
    for i, ln in enumerate(lines):
        y = top + i * line_h + line_h // 2
        x = (W - md.textlength(ln, font=font)) / 2
        md.text((x, y), ln, font=font, anchor="lm", fill=255)
        ed.text((x, y), ln, font=font, anchor="lm", fill=255, stroke_width=stroke, stroke_fill=255)
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shadow.putalpha(edge.filter(ImageFilter.GaussianBlur(14)).point(lambda v: int(v * 0.55)))
    img.alpha_composite(shadow, (0, 8))
    img.paste(Image.new("RGBA", (W, H), (20, 16, 10, 255)), (0, 0), edge)  # thin dark edge for legibility
    gold = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    for i in range(len(lines)):  # each line gets its own top-light -> bottom-dark gold sweep
        y0 = top + i * line_h + line_h // 2 - size // 2
        gold.paste(_metal(W, size, TEXT_GOLD, diagonal=False), (0, y0))
    img.paste(gold, (0, 0), mask)


def _luxe_tag(img, name: str) -> None:
    from PIL import ImageDraw

    draw = ImageDraw.Draw(img)
    label = name.upper()
    font = editor._font(38)
    tw = draw.textlength(label, font=font)
    x0, y0, h = 74, 92, 82
    draw.rounded_rectangle([x0, y0, x0 + tw + 64, y0 + h], radius=h // 2, fill=(10, 10, 10, 170))
    ring = _metal(int(tw + 64), h)
    from PIL import Image

    m = Image.new("L", ring.size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, ring.width - 1, h - 1], radius=h // 2, outline=255, width=2)
    img.paste(ring, (x0, y0), m)
    tm = Image.new("L", ring.size, 0)
    ImageDraw.Draw(tm).text((32, h // 2), label, font=font, anchor="lm", fill=255)
    img.paste(_metal(ring.width, h, TEXT_GOLD, diagonal=False), (x0, y0), tm)


def _luxe_border(img, width: int = 64) -> None:
    """A brand-colour edge that fades to transparent toward the middle - a soft glow instead of a hard frame."""
    import numpy as np
    from PIL import Image

    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    # distance in from a rounded-corner frame, so the fade curves around the corners (no diagonal seams)
    r = width * 0.9
    qx = np.abs(xx - (W - 1) / 2) - ((W - 1) / 2 - r)
    qy = np.abs(yy - (H - 1) / 2) - ((H - 1) / 2 - r)
    outside = np.sqrt(np.maximum(qx, 0) ** 2 + np.maximum(qy, 0) ** 2) + np.minimum(np.maximum(qx, qy), 0) - r
    d = np.maximum(-outside, 0)
    a = (np.clip(1 - d / width, 0, 1) ** 1.8 * 255).astype(np.uint8)
    glow = _metal(W, H)
    glow.putalpha(Image.fromarray(a, "L"))
    img.alpha_composite(glow)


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
    luxe = cfg.get("cover_style", "luxe") == "luxe"
    if luxe:
        _theme(b["hi"])
        _vignette(img)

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
        if luxe:
            _gold_text(img, lines, top, size, line_h)
        else:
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
    if name and luxe:
        _luxe_tag(img, name)
    elif name:
        draw = ImageDraw.Draw(img)
        font = editor._font(56)
        tw = draw.textlength(name, font=font)
        x0, y0 = 70, 90
        draw.rounded_rectangle([x0, y0, x0 + tw + 60, y0 + 92], radius=46, fill=(0, 0, 0, 190))
        draw.text((x0 + 30, y0 + 46), name, font=font, anchor="lm", fill=b["hi"])

    # gradient border
    cols = _colours(cfg.get("cover_border", ""))
    if luxe:
        _luxe_border(img)
    elif cols:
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
