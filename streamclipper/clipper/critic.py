"""quality-gate (technical checks) + virality-critic (independent score from a reviewer that did not edit the clip)."""

import json
import re
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

from . import ai, db, schedule


def quality_gate(path: Path, expected: float, content: float | None = None) -> list[str]:
    """Returns a list of problems; empty list = pass. `content` = seconds of real footage (excludes the end card,
    which is a deliberate still frame and would otherwise count as a freeze)."""
    issues: list[str] = []
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True)
    try:
        info = json.loads(r.stdout)
    except json.JSONDecodeError:
        return ["file is unreadable"]
    streams = info.get("streams", [])
    v = next((s for s in streams if s["codec_type"] == "video"), None)
    if not v:
        issues.append("no video stream")
    elif (v.get("width"), v.get("height")) != (1080, 1920):
        issues.append(f"wrong resolution {v.get('width')}x{v.get('height')}")
    if not any(s["codec_type"] == "audio" for s in streams):
        issues.append("no audio stream")
    dur = float(info.get("format", {}).get("duration", 0))
    if abs(dur - expected) > 0.6:
        issues.append(f"duration {dur:.1f}s, expected {expected:.1f}s")

    limit = ["-t", f"{content:.2f}"] if content else []
    log = schedule.run(["ffmpeg", "-hide_banner", *limit, "-i", str(path), "-vf", "freezedetect=n=0.002:d=1.2,blackdetect=d=0.6",
                          "-af", "silencedetect=noise=-45dB:d=3", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    if "freeze_start" in log:
        issues.append("video freezes for over a second")
    if re.search(r"black_start:0(\.0+)?\b", log):
        issues.append("opens on a black frame")
    if "silence_start" in log:
        issues.append("3+ seconds of silence")
    return issues


class Critique(BaseModel):
    hook: float = Field(ge=0, le=10, description="Does the first 1-2 seconds stop the scroll?")
    retention: float = Field(ge=0, le=10, description="Will viewers watch to the end / rewatch?")
    shareability: float = Field(ge=0, le=10, description="Would someone send this to a friend or comment?")
    cut_quality: float = Field(ge=0, le=10, description="Clean cuts, no mid-sentence starts/ends, captions readable")
    overall: float = Field(ge=0, le=10)
    summary: str = Field(description="One or two sentences")
    fixes: list[str] = Field(description="Concrete fixes if it should be re-cut; empty if good")
    start_shift: float = Field(description="Seconds to move the start (negative = earlier, positive = later); 0 to keep")
    end_shift: float = Field(description="Seconds to move the end; 0 to keep")
    better_title: str = Field(description="Improved title, or empty string to keep")


SYSTEM = """You are an independent virality critic for YouTube Shorts / TikTok / Reels made from livestream clips. \
You did NOT edit this clip; be blunt and calibrated. 7+ means you'd confidently publish. \
Score hook, retention, shareability and cut quality from the frames and transcript. If it should be re-cut, \
give concrete fixes and how many seconds to shift the start/end.
House rules learned from our own analytics:
{rules}"""


def score(path: Path, clip: dict, transcript: str, duration: float, streamer_name: str,
          frames: int = 5) -> Critique:
    if not ai.available():
        ratio = float((clip.get("trigger") or {}).get("ratio") or 3)
        s = round(min(9.0, 5 + ratio / 3), 1)
        if (clip.get("trigger") or {}).get("manual"):
            s = max(s, 7.5)  # you asked for this clip - let it through to your review queue
        return Critique(hook=s, retention=s, shareability=s, cut_quality=7, overall=s,
                        summary="Heuristic score from chat spike strength (no ANTHROPIC_API_KEY).",
                        fixes=[], start_shift=0, end_shift=0, better_title="")
    # the opening matters most (the hook), then spread the rest across the clip, ending near the end
    head = [0.0] if frames <= 3 else [0.0, 0.8][:max(1, frames - 1)]  # 3 frames: opening, middle, end
    rest = max(1, frames - len(head))
    times = head + [min(duration - 0.3, 1.5 + (duration - 1.8) * (i + 1) / rest) for i in range(rest)]
    rules = "\n".join(f"- {r}" for r in db.active_rules()) or "- (none yet)"
    content = [
        {"type": "text", "text": (
            f"Streamer: {streamer_name}. Title: {clip.get('title')!r}. On-screen hook: {clip.get('hook')!r}.\n"
            f"Length: {duration:.1f}s. Transcript of the clip:\n{transcript or '(no speech)'}\n")},
        *ai.frames_content(path, times, width=360),
    ]
    effort = "low" if db.setting("critic_low_effort") else "medium"
    return ai.ask(SYSTEM.format(rules=rules), content, Critique, effort=effort, step="critic",
                  clip_id=clip.get("id"))
