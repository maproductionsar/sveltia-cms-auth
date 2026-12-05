"""edit-clip: renders a 1080x1920 Short in the house style.

- cam layout (streamer cam on top, gameplay below) when a cam region is set for the streamer,
  otherwise blurred-fill layout (full frame in the middle, blurred copy behind)
- word-by-word captions, hook text in the first 2 seconds
- punch-in zoom + optional sound effect on the punchline
- constant 30 fps, loudness normalised, never freezes (re-encoded, timestamps regenerated)
"""

import random
from pathlib import Path

from . import db, schedule
from .config import ROOT, SFX_DIR

W, H = 1080, 1920
CAM_H = 640
GAME_H = H - CAM_H


# ---------- captions ----------
# Drawn with Pillow and laid over the video with ffmpeg's core `overlay` filter, so they work with any
# ffmpeg build (Homebrew's ffmpeg ships without libass, i.e. without the `subtitles` filter).

YELLOW, WHITE, BLACK = (255, 240, 0, 255), (255, 255, 255, 255), (0, 0, 0, 255)


def _hex(value: str, default: tuple) -> tuple:
    v = str(value or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    try:
        return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16), 255)
    except (ValueError, IndexError):
        return default


def brand() -> dict:
    cfg = db.get_settings()
    logo = None
    if cfg["logo_file"]:
        p = Path(cfg["logo_file"])
        p = p if p.is_absolute() else ROOT / p
        logo = p if p.exists() else None
    return {"handle": cfg["channel_handle"].strip(), "watermark": bool(cfg["watermark"]),
            "pos": cfg["watermark_position"], "text": _hex(cfg["caption_color"], WHITE),
            "hi": _hex(cfg["caption_highlight"], YELLOW), "em": _hex(cfg["caption_emphasis"], (61, 255, 110, 255)),
            "pop": bool(cfg["caption_pop"]), "end_card": bool(cfg["end_card"]),
            "end_text": cfg["end_card_text"].strip(), "end_sec": max(0.0, min(3.0, float(cfg["end_card_sec"]))),
            "logo": logo}


def end_card_seconds() -> float:
    b = brand()
    return b["end_sec"] if b["end_card"] else 0.0


_logo_cache: dict = {}


def _logo(path: Path, size: int):
    from PIL import Image, ImageDraw

    key = (str(path), size)
    if key not in _logo_cache:
        img = Image.open(path).convert("RGBA").resize((size, size))
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        img.putalpha(Image.composite(img.getchannel("A"), mask, mask))
        _logo_cache[key] = img
    return _logo_cache[key]


def _draw_watermark(img, b: dict) -> None:
    from PIL import ImageDraw

    if not b["watermark"] or not (b["handle"] or b["logo"]):
        return
    draw = ImageDraw.Draw(img)
    font = _font(36)
    tw = draw.textlength(b["handle"], font=font) if b["handle"] else 0
    ls = 64 if b["logo"] else 0
    width = ls + (12 if ls and tw else 0) + tw
    right = "right" in b["pos"]
    bottom = "bottom" in b["pos"]
    x = W - 40 - width if right else 40
    y = H - 40 - ls - 20 if bottom else 50
    if b["logo"]:
        img.alpha_composite(_logo(b["logo"], ls), (int(x), int(y)))
    if b["handle"]:
        draw.text((x + ls + (12 if ls else 0), y + (ls or 44) / 2), b["handle"], font=font, anchor="lm",
                  fill=(255, 255, 255, 215), stroke_width=3, stroke_fill=(0, 0, 0, 170))


def _end_card(b: dict):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (W, H), (0, 0, 0, 185))
    draw = ImageDraw.Draw(img)
    y = H // 2 - 220
    if b["logo"]:
        img.alpha_composite(_logo(b["logo"], 300), (W // 2 - 150, y - 150))
        y += 230
    if b["end_text"]:
        _draw_line(draw, [(b["end_text"].upper(), b["hi"])], y, 84, 7)
        y += 110
    if b["handle"]:
        _draw_line(draw, [(b["handle"], b["text"])], y, 56, 5)
    return img
FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/ariblk.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]
_fonts: dict = {}


def _font(size: int):
    from PIL import ImageFont

    if size not in _fonts:
        for path in FONT_CANDIDATES:
            if Path(path).exists():
                try:
                    _fonts[size] = ImageFont.truetype(path, size)
                    break
                except OSError:
                    continue
        else:
            _fonts[size] = ImageFont.load_default(size=size)
    return _fonts[size]


def caption_groups(words: list[dict], start: float, end: float) -> list[list[int]]:
    """The on-screen caption lines: indexes into `words`, up to 3 words each, split at punctuation."""
    groups, cur = [], []
    for i, w in enumerate(words):
        if not (w["e"] > start and w["s"] < end and w["w"]):
            continue
        cur.append(i)
        if len(cur) == 3 or w["w"].endswith((".", "?", "!", ",")):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def caption_fixes() -> dict:
    """Spelling fixes you've taught it (e.g. 'hutch mf' names Whisper gets wrong), applied to every clip."""
    import json

    row = db.one("SELECT value FROM settings WHERE key='_caption_fixes'")
    try:
        return json.loads(row["value"]) if row else {}
    except ValueError:
        return {}


def apply_fixes(words: list[dict]) -> list[dict]:
    fixes = caption_fixes()
    if not fixes:
        return words
    out = []
    for w in words:
        key = _norm(w["w"])
        if key in fixes:
            tail = w["w"][len(w["w"].rstrip(".,!?;:")):]  # keep the original punctuation
            w = {**w, "w": fixes[key] + tail}
        out.append(w)
    return out


def caption_events(words: list[dict], start: float, end: float) -> list[tuple[float, float, list[tuple[str, tuple]]]]:
    """Word groups of up to 3, current word highlighted: [(t0, t1, [(word, colour), ...]), ...]."""
    groups = [[words[i] for i in g] for g in caption_groups(words, start, end)]
    events = []
    for g in groups:
        for i, w in enumerate(g):
            t0 = max(0.0, w["s"] - start)
            t1 = max(t0 + 0.05, (g[i + 1]["s"] if i + 1 < len(g) else w["e"] + 0.15) - start)
            events.append((t0, t1, [(x["w"].upper(), YELLOW if j == i else WHITE) for j, x in enumerate(g)]))
    # Only one caption on screen at a time: Whisper's word times often overlap slightly, so end each
    # caption the moment the next one starts (otherwise two lines get drawn on top of each other).
    events.sort(key=lambda e: e[0])
    fixed = []
    for k, (t0, t1, runs) in enumerate(events):
        if k + 1 < len(events):
            t1 = min(t1, events[k + 1][0])
        if t1 - t0 >= 0.02:
            fixed.append((t0, t1, runs))
    return fixed


def _draw_line(draw, runs: list[tuple], y: int, size: int, stroke: int) -> None:
    """runs: (text, colour) or (text, colour, scale) - scale > 1 makes that word bigger (the "pop")."""
    runs = [(r[0], r[1], r[2] if len(r) > 2 else 1.0) for r in runs]
    fonts = [_font(max(10, int(size * s))) for _, _, s in runs]
    space = draw.textlength(" ", font=_font(size))
    widths = [draw.textlength(t, font=f) for (t, _, _), f in zip(runs, fonts)]
    total = sum(widths) + space * (len(runs) - 1)
    if total > W - 100 and size > 40:  # shrink long lines to fit
        return _draw_line(draw, runs, y, int(size * (W - 100) / total), stroke)
    x = (W - total) / 2
    for (text, colour, s), w, f in zip(runs, widths, fonts):
        draw.text((x, y), text, font=f, fill=colour, anchor="lm", stroke_width=max(1, round(stroke * s)), stroke_fill=BLACK)
        x += w + space


POP = ((0.07, 1.22), (0.14, 1.1))  # (seconds into the word, scale): a quick pop, then back to normal size


def _norm(word: str) -> str:
    return "".join(ch for ch in word.lower() if ch.isalnum())


def styled_events(words: list[dict], start: float, end: float, b: dict, emphasis=None) -> list:
    """caption_events with brand colours, AI-picked key words in the emphasis colour, and the pop split in."""
    keys = {_norm(w) for w in (emphasis or []) if _norm(w)}
    out = []
    for t0, t1, runs in caption_events(words, start, end):
        cur = next((i for i, (_, c) in enumerate(runs) if c == YELLOW), None)

        def paint(scale_cur: float, runs=runs, cur=cur):
            res = []
            for i, (t, c) in enumerate(runs):
                key = _norm(t) in keys
                colour = b["hi"] if i == cur else (b["em"] if key else b["text"])
                scale = scale_cur if i == cur else (1.06 if key else 1.0)
                if i == cur and key:
                    colour, scale = b["em"], scale * 1.06  # a key word stays its colour while spoken, just bigger
                res.append((t, colour, scale))
            return res

        if b.get("pop") and cur is not None and t1 - t0 > 0.18:
            prev = t0
            for until, scale in POP:
                out.append((prev, t0 + until, paint(scale)))
                prev = t0 + until
            out.append((prev, t1, paint(1.0)))
        else:
            out.append((t0, t1, paint(1.0)))
    return out


def write_caption_track(folder: Path, words: list[dict], start: float, end: float, hook: str,
                        caption_y: int, branded: bool = True, emphasis: list[str] | None = None) -> Path:
    """Writes one transparent PNG per caption change (plus watermark and end card) and an ffconcat list."""
    from PIL import Image, ImageDraw

    b = brand()
    if not branded:  # e.g. TikTok, whose guidelines forbid watermarks / promotional end cards
        b = {**b, "watermark": False, "end_card": False}
    dur = end - start
    ec = b["end_sec"] if b["end_card"] else 0.0
    events = [(t0, min(t1, dur), runs, "cap") for t0, t1, runs in styled_events(words, start, end, b, emphasis) if t0 < dur]
    if hook:
        events.append((0.0, min(2.2, dur), [(hook.upper(), b["hi"])], "hook"))
    if ec:
        events.append((dur, dur + ec, [], "end"))
    total = dur + ec
    cuts = sorted({0.0, total, *(e[0] for e in events), *(e[1] for e in events)})
    capdir = folder / "captions"
    capdir.mkdir(exist_ok=True)
    from .safety import remove

    for old in capdir.glob("*.png"):
        remove(old)
    lines = ["ffconcat version 1.0"]
    frame = 0
    for ta, tb in zip(cuts, cuts[1:]):
        if tb - ta < 0.01:
            continue
        mid = (ta + tb) / 2
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        active = [e for e in events if e[0] <= mid < e[1]]
        if any(e[3] == "end" for e in active):
            img = _end_card(b)
            draw = ImageDraw.Draw(img)
        else:
            _draw_watermark(img, b)
            draw = ImageDraw.Draw(img)
        for t0, t1, runs, kind in active:
            if kind == "hook":
                _draw_line(draw, runs, 160, 72, 6)
        caps = [e for e in active if e[3] == "cap"]
        if caps:  # belt and braces: never more than one caption line
            _draw_line(draw, max(caps, key=lambda e: e[0])[2], caption_y, 86, 7)
        name = f"c{frame:04d}.png"
        img.save(capdir / name, optimize=False, compress_level=1)
        lines += [f"file 'captions/{name}'", f"duration {tb - ta:.3f}"]
        frame += 1
    if frame == 0:
        Image.new("RGBA", (W, H), (0, 0, 0, 0)).save(capdir / "c0000.png")
        lines += ["file 'captions/c0000.png'", f"duration {total:.3f}"]
        frame = 1
    lines.append(lines[-2])  # concat demuxer needs the last file repeated to honour its duration
    track = folder / "captions.ffconcat"
    track.write_text("\n".join(lines) + "\n")
    return track


REQUIRED_FILTERS = ("overlay", "vstack", "boxblur", "eq", "crop", "scale", "split", "fps", "format", "setsar",
                    "tpad", "apad", "null",
                    "loudnorm", "amix", "adelay", "aresample", "freezedetect", "blackdetect", "silencedetect")


def missing_ffmpeg_features() -> list[str]:
    import subprocess

    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        return ["ffmpeg (not installed)"]
    have = {line.split()[1] for line in out.splitlines() if len(line.split()) > 2}
    missing = [f for f in REQUIRED_FILTERS if f not in have]
    for codec in ("libx264", "aac"):
        if f" {codec} " not in enc:
            missing.append(f"{codec} encoder")
    return missing


def remap_words(words: list[dict], keep: list[list[float]]) -> list[dict]:
    """Caption words after cutting: words in removed parts go, the rest move to their new time."""
    out, offset = [], 0.0
    for a, b in keep:
        for w in words:
            mid = (w["s"] + w["e"]) / 2
            if a <= mid < b:
                out.append({**w, "s": round(offset + max(0.0, w["s"] - a), 2),
                            "e": round(offset + min(b - a, w["e"] - a), 2)})
        offset += b - a
    return out


def remap_time(t: float | None, keep: list[list[float]]) -> float | None:
    if t is None:
        return None
    offset = 0.0
    for a, b in keep:
        if a <= t < b:
            return offset + (t - a)
        offset += b - a
    return None  # the moment was cut out


def join_parts(source: Path, keep: list[list[float]], out: Path) -> Path:
    """One video made of the kept parts of the recording, in order (frame-accurate, re-encoded fast)."""
    source, out = Path(source).resolve(), Path(out).resolve()
    graph, labels = [], []
    for i, (a, b) in enumerate(keep):
        graph.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}];"
                     f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}];")
        labels.append(f"[v{i}][a{i}]")
    graph.append("".join(labels) + f"concat=n={len(keep)}:v=1:a=1[v][a]")
    r = schedule.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-filter_complex",
                      "".join(graph), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast",
                      "-crf", "16", "-c:a", "aac", "-b:a", "192k", out.name], cwd=out.parent,
                     capture_output=True, text=True, timeout=1200)
    if r.returncode != 0:
        raise RuntimeError(f"joining the parts failed: {r.stderr[-400:]}")
    return out


def render(source: Path, out: Path, start: float, end: float, cam: dict | None, words: list[dict],
           punch_at: float | None, hook: str = "", branded: bool = True, emphasis: list[str] | None = None) -> Path:
    source, out = Path(source).resolve(), Path(out).resolve()  # ffmpeg runs with cwd=out.parent
    dur = round(end - start, 2)
    p = (punch_at - start) if punch_at is not None else None
    zoom = f"if(between(t,{p:.2f},{p + 1.6:.2f}),1.18,1)" if p is not None else "1"
    if cam:
        cx, cy, cw, ch = (cam[k] for k in ("x", "y", "w", "h"))
        video = (
            f"[0:v]crop=iw*{cw}:ih*{ch}:iw*{cx}:ih*{cy},scale={W}:{CAM_H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{CAM_H},setsar=1[cam];"
            f"[0:v]crop=ih*{W}/{GAME_H}:ih,scale={W}:{GAME_H},"
            f"scale=w='{W}*{zoom}':h='{GAME_H}*{zoom}':eval=frame,crop={W}:{GAME_H},setsar=1[game];"
            f"[cam][game]vstack=inputs=2[stk];"
        )
        caption_y = CAM_H + 140
    else:
        video = (
            f"[0:v]split[a][b];"
            f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:3,eq=brightness=-0.15[bg];"
            f"[b]scale={W}:-2,scale=w='{W}*{zoom}':h='ih*{zoom}':eval=frame,crop={W}:ih*{W}/iw[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[stk];"
        )
        caption_y = int(H * 0.72)
    out.parent.mkdir(parents=True, exist_ok=True)
    # The caption track is referenced relative to the clip folder (ffmpeg runs there), so paths with
    # spaces/colons/quotes such as "/Volumes/T7 Blue/..." never reach ffmpeg's filter parser.
    words = apply_fixes(words)
    track = write_caption_track(out.parent, words, start, end, hook, caption_y, branded, emphasis)
    ec = end_card_seconds() if branded else 0.0
    hold = f"[stk]tpad=stop_mode=clone:stop_duration={ec:.2f}[stk2];" if ec else "[stk]null[stk2];"
    video += (hold + "[1:v]format=rgba[caps];[stk2][caps]overlay=0:0:format=auto:eof_action=repeat,"
              "fps=30,format=yuv420p[v]")

    inputs = ["-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(source),
              "-f", "concat", "-safe", "0", "-i", track.name]
    sfx = [f for f in SFX_DIR.glob("*") if f.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a")]
    if sfx and p is not None:
        inputs += ["-i", str(random.choice(sfx).resolve())]
        delay = int(max(0.0, p) * 1000)
        audio = (f"[0:a]aresample=48000[a0];[2:a]aresample=48000,volume=0.7,adelay={delay}|{delay}[a1];"
                 f"[a0][a1]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5,apad=pad_dur={ec:.2f}[aout]")
    else:
        audio = f"[0:a]aresample=48000,loudnorm=I=-14:TP=-1.5,apad=pad_dur={ec:.2f}[aout]"

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-fflags", "+genpts", *inputs,
           "-filter_complex", f"{video};{audio}", "-map", "[v]", "-map", "[aout]",
           "-t", f"{dur + ec:.2f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-g", "60",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", str(out)]
    r = schedule.run(cmd, capture_output=True, text=True, cwd=out.parent)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr[-800:]}")
    return out
