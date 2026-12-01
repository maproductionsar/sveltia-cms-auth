"""edit-clip: renders a 1080x1920 Short in the house style.

- cam layout (streamer cam on top, gameplay below) when a cam region is set for the streamer,
  otherwise blurred-fill layout (full frame in the middle, blurred copy behind)
- word-by-word captions, hook text in the first 2 seconds
- punch-in zoom + optional sound effect on the punchline
- constant 30 fps, loudness normalised, never freezes (re-encoded, timestamps regenerated)
"""

import random
from pathlib import Path

from . import schedule
from .config import SFX_DIR

W, H = 1080, 1920
CAM_H = 640
GAME_H = H - CAM_H


def _ass_time(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def build_ass(words: list[dict], start: float, end: float, hook: str, caption_y: int) -> str:
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,DejaVu Sans,86,&H00FFFFFF,&H0000FFFF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,7,3,5,60,60,0,1
Style: Hook,DejaVu Sans,72,&H0000F0FF,&H0000F0FF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,6,3,8,60,60,120,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    if hook:
        lines.append(f"Dialogue: 1,{_ass_time(0)},{_ass_time(2.2)},Hook,,0,0,0,,{{\\fad(0,250)}}{_esc(hook.upper())}")
    clip_words = [w for w in words if w["e"] > start and w["s"] < end and w["w"]]
    # groups of up to 3 words, current word highlighted
    groups, cur = [], []
    for w in clip_words:
        cur.append(w)
        if len(cur) == 3 or w["w"].endswith((".", "?", "!", ",")):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    for g in groups:
        for i, w in enumerate(g):
            s = w["s"] - start
            e = (g[i + 1]["s"] if i + 1 < len(g) else w["e"] + 0.15) - start
            text = " ".join(
                (f"{{\\c&H0000F0FF&}}{_esc(x['w'].upper())}{{\\c&H00FFFFFF&}}" if j == i else _esc(x["w"].upper()))
                for j, x in enumerate(g)
            )
            lines.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Cap,,0,0,0,,{{\\pos({W // 2},{caption_y})}}{text}")
    return head + "\n".join(lines) + "\n"


def render(source: Path, out: Path, start: float, end: float, cam: dict | None, words: list[dict],
           punch_at: float | None, hook: str = "") -> Path:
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
    ass = out.with_suffix(".ass")
    ass.write_text(build_ass(words, start, end, hook, caption_y))
    # Reference the captions by bare file name and run ffmpeg from that folder: filter arguments are
    # parsed by ffmpeg itself, and paths with spaces/colons/quotes (e.g. "/Volumes/T7 Blue/...")
    # break that parsing on some ffmpeg versions.
    video += f"[stk]subtitles=filename={ass.name},fps=30,format=yuv420p[v]"

    inputs = ["-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", str(source)]
    sfx = [f for f in SFX_DIR.glob("*") if f.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a")]
    if sfx and p is not None:
        inputs += ["-i", str(random.choice(sfx).resolve())]
        delay = int(max(0.0, p) * 1000)
        audio = (f"[0:a]aresample=48000[a0];[1:a]aresample=48000,volume=0.7,adelay={delay}|{delay}[a1];"
                 f"[a0][a1]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5[aout]")
    else:
        audio = "[0:a]aresample=48000,loudnorm=I=-14:TP=-1.5[aout]"

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-fflags", "+genpts", *inputs,
           "-filter_complex", f"{video};{audio}", "-map", "[v]", "-map", "[aout]",
           "-t", f"{dur:.2f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-g", "60",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", str(out)]
    r = schedule.run(cmd, capture_output=True, text=True, cwd=out.parent)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr[-800:]}")
    return out
