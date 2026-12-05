"""find-moments: transcribe the buffered recording and pick the clippable moment."""

import json
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

from . import ai, db, schedule
from .config import WHISPER_MODEL

_whisper = None


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True)
    try:
        return float(json.loads(r.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError):
        return 0.0


def load_audio(path: Path):
    """16 kHz mono float32 audio via ffmpeg.

    We decode ourselves instead of letting faster-whisper use PyAV: newer PyAV releases dropped an
    argument faster-whisper passes ("open() got an unexpected keyword argument 'metadata_errors'").
    """
    import numpy as np

    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1",
                        "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"could not read audio: {r.stderr.decode(errors='ignore')[-300:]}")
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def transcribe(path: Path) -> dict:
    """Returns {"segments": [{s,e,text}], "words": [{w,s,e}]} - empty if faster-whisper is not installed."""
    global _whisper
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        db.log("faster-whisper not installed: skipping transcription (captions disabled)", "warn")
        return {"segments": [], "words": []}
    segments, words = [], []
    try:
        if _whisper is None:
            _whisper = WhisperModel(WHISPER_MODEL, device="auto", compute_type="auto",
                                    cpu_threads=schedule.whisper_threads())
        segs, _info = _whisper.transcribe(load_audio(path), word_timestamps=True, vad_filter=True)
        for seg in segs:
            segments.append({"s": round(seg.start, 2), "e": round(seg.end, 2), "text": seg.text.strip()})
            for w in seg.words or []:
                words.append({"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)})
    except Exception as exc:  # noqa: BLE001 - e.g. model download blocked/offline: carry on without captions
        db.log(f"transcription failed ({exc!r:.200}); continuing without captions", "warn")
        return {"segments": [], "words": []}
    return {"segments": segments, "words": words}


def loudness_per_sec(source: Path, lo: float = 0.0, hi: float = 1e6) -> dict[int, float]:
    """Momentary loudness (LUFS) for each second of the recording between lo and hi. Plain ffmpeg."""
    import re

    try:
        r = schedule.run(["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{lo:.2f}", "-t", f"{max(1.0, hi - lo):.2f}",
                          "-i", str(source), "-vn", "-af", "ebur128=metadata=1,ametadata=print:key=lavfi.r128.M",
                          "-f", "null", "-"], capture_output=True, text=True, timeout=120)
    except Exception:  # noqa: BLE001
        return {}
    per_sec: dict[int, float] = {}
    pts = None
    for line in r.stderr.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            pts = float(m.group(1))
            continue
        m = re.search(r"lavfi\.r128\.M=(-?[\d.]+)", line)
        if m and pts is not None:
            sec = int(lo + pts)
            per_sec[sec] = max(per_sec.get(sec, -120.0), float(m.group(1)))
    return per_sec


def audio_activity(source: Path, lo: float, hi: float) -> tuple[str, list[float]]:
    """Per-second loudness of the recording -> where the loud action is (gunfire, explosions, crashes, yelling).
    Returns (a short text timeline for the AI, the loudest moments). Plain ffmpeg, no AI credits."""
    import statistics

    per_sec = loudness_per_sec(source, lo, hi)
    vals = [v for v in per_sec.values() if v > -70]
    if len(vals) < 5:
        return "", []
    base = statistics.median(vals)
    level = {s: (2 if v >= base + 10 else 1 if v >= base + 5 else 0) for s, v in per_sec.items()}
    ranges, cur = [], None
    for s in sorted(level):
        if level[s] and cur and s == cur[1] + 1:
            cur = [cur[0], s, max(cur[2], level[s])]
        elif level[s]:
            if cur:
                ranges.append(cur)
            cur = [s, s, level[s]]
        else:
            if cur:
                ranges.append(cur)
            cur = None
    if cur:
        ranges.append(cur)
    if not ranges:
        return "steady volume throughout (no big bursts of action audio)", []
    text = ", ".join(f"{a}-{b + 1}s {'VERY LOUD' if lv == 2 else 'loud'}" for a, b, lv in ranges)
    peaks = sorted(per_sec, key=lambda s: per_sec[s], reverse=True)
    picked: list[float] = []
    for s in peaks:  # loudest moments, at least 6s apart
        if all(abs(s - q) >= 6 for q in picked):
            picked.append(s + 0.5)
        if len(picked) == 2:
            break
    return text, picked


def transcript_text(tr: dict, start: float = 0, end: float = 1e9) -> str:
    return "\n".join(f"[{s['s']:.1f}-{s['e']:.1f}] {s['text']}" for s in tr["segments"] if s["e"] >= start and s["s"] <= end)


class Moment(BaseModel):
    worth_clipping: bool = Field(description="False if there is no real payoff (no reaction, nothing funny/surprising)")
    predicted_score: float = Field(ge=0, le=10, description=(
        "Honest 0-10 prediction of how well the finished Short would do, judged like a strict virality critic: "
        "7+ = strong, 5 = average, under 5 = weak. Used to skip editing weak moments."))
    reason: str = Field(description="One sentence: what happens and why it works (or doesn't)")
    start: float = Field(description="Clip start in seconds from the start of the recording")
    end: float = Field(description="Clip end in seconds from the start of the recording")
    punchline_at: float = Field(description="Time of the punchline/peak reaction, for the zoom + sound effect")
    title: str = Field(description="Short, curiosity-driven YouTube Shorts title, max 70 chars, no clickbait lies")
    alt_title: str = Field(description="A second title from a clearly different angle (for A/B testing), max 70 chars")
    hook_text: str = Field(description="2-6 word on-screen hook shown in the first 2 seconds")
    description: str = Field(description="1-2 sentence description, credit the streamer, add 3-5 relevant hashtags")
    emphasis_words: list[str] = Field(default_factory=list, description=(
        "Up to 6 words from the transcript (inside the cut) to colour in the captions: the payoff words, "
        "names, numbers, exclamations (e.g. NO, WHAT, 200K, CHAT). Single words exactly as spoken."))
    comment: str = Field(description=(
        "The channel's first comment under the Short, specific to what happens in THIS clip: a question or hot take "
        "that makes viewers want to reply (e.g. what they'd have done, who was wrong, a prediction, rate the play). "
        "Casual, max 120 chars, at most one emoji, no hashtags, no links, don't repeat the title."))


def pad(start: float, end: float, cfg: dict, duration: float, words: list[dict] | None = None) -> tuple[float, float]:
    """Add the lead-in / tail padding from Settings, within the recording. The padding is breathing room only:
    it never reaches back into the previous sentence's last word or forward into the next sentence's first one."""
    off_s, off_e = cfg.get("_timing_offsets", (0.0, 0.0))  # learned from your adjustments
    s = max(0.0, start - float(cfg.get("lead_in_sec", 0)) + off_s)
    e = min(duration, end + float(cfg.get("tail_sec", 0)) + off_e)
    if words:
        before = [w["e"] for w in words if w.get("w") and w["e"] <= start + 0.05]
        after = [w["s"] for w in words if w.get("w") and w["s"] >= end - 0.05]
        if before and s < start:
            s = max(s, min(start, max(before) + 0.05))
        if after and e > end:
            e = min(e, max(end, min(after) - 0.05))
    return round(s, 2), round(e, 2)


def tidy_cut(start: float, end: float, words: list[dict], duration: float) -> tuple[float, float]:
    """Last check on any cut: never start or end partway through a word. A word that's mostly inside the clip
    is kept whole; a sliver of one is dropped."""
    for _ in range(4):  # Whisper's word times can overlap: moving off one word can land in the next
        moved = False
        for w in words:
            if not w.get("w"):
                continue
            # cut exactly on the word's edge: words often touch, so any margin would land inside the neighbour
            if w["s"] < start < w["e"]:
                start = w["s"] if start - w["s"] < (w["e"] - w["s"]) / 2 else w["e"]
                moved = True
            if w["s"] < end < w["e"]:
                end = w["e"] if end - w["s"] > (w["e"] - w["s"]) / 2 else w["s"]
                moved = True
        if not moved:
            break
    return round(max(0.0, start), 2), round(min(duration, end), 2)


def snap_to_speech(start: float, end: float, tr: dict, min_len: float, max_len: float, duration: float) -> tuple[float, float]:
    """Make sure cuts never land mid-sentence."""
    for s in tr["segments"]:
        if s["s"] < start < s["e"]:
            start = s["s"]
        if s["s"] < end < s["e"]:
            end = s["e"] + 0.3
    start = max(0.0, start - 0.15)
    end = min(duration, end)
    if end - start < min_len:
        end = min(duration, start + min_len)
    if end - start > max_len:  # keep the ending (the payoff/reaction): trim from the front instead
        start = end - max_len
    return round(start, 2), round(end, 2)


SYSTEM = """You are the clip editor for a short-form channel that posts the best moments from livestreams \
(any game or category - gaming, Just Chatting, IRL, sports, etc).
You get: a transcript of a stream recording with timestamps, the live chat at the moment chat exploded, \
and frames from the recording. Chat spikes a few seconds AFTER the moment happened.
Find the single best self-contained moment. Look for the punchline: irony, a self-own, an absurd in-game/IRL line, \
a big fail or clutch, and the streamer's reaction.
Cutting: tight means no dead air, NOT short. Keep everything the story needs to make sense to a stranger: the setup, \
the whole fight/chase/engagement from its first shot or the moment it starts, and the payoff plus reaction. \
Start where the setup starts: the first second must already make sense to a stranger (who is this, what are \
they trying to do). When unsure, start a few seconds earlier - a viewer forgives 2 extra seconds of setup, \
not a payoff they can't follow. Gameplay action often has little or no speech, so use the audio activity timeline (loud = gunfire, explosions, \
crashes, yelling) and the frames to see where the action starts and ends - never cut into or out of the middle \
of a fight. If the fight is the story, the clip starts before the first loud burst.
House rules learned from our own analytics (follow them):
{rules}"""


class QuickCheck(BaseModel):
    worth_a_look: bool = Field(description="True if something clip-worthy plausibly happened; when unsure, True")
    reason: str = Field(description="One short sentence")


QUICK_SYSTEM = """You triage chat spikes for a livestream-clips channel before an expensive video review. From the transcript and chat alone, decide whether something clip-worthy plausibly happened (a funny line, a fail, a clutch, a big reaction, a surprise). Say no only when it is clearly nothing: chat spamming emotes for a sub/raid/donation alert, a giveaway, a meme copypasta with nothing happening on stream, or dead air. When unsure, say yes."""


def quick_check(tr: dict, trigger: dict, streamer: dict, spike_offset: float, clip_id: int | None = None) -> QuickCheck:
    """Cheap text-only pass (no frames, low effort) to drop spikes with nothing in them."""
    text = transcript_text(tr, max(0.0, spike_offset - 45), spike_offset + 20)
    chat = trigger.get("chat", [])[-30:]
    if not ai.available() or (not text and not chat):
        return QuickCheck(worth_a_look=True, reason="nothing to judge from text alone")
    content = [{"type": "text", "text": (
        f"Streamer: {streamer.get('display_name') or streamer['channel']}. "
        f"Category: {trigger.get('category') or 'unknown'}. Chat spiked at t={spike_offset:.1f}s "
        f"({trigger.get('ratio', '?')}x normal).\nChat:\n" + "\n".join(chat)
        + f"\n\nTranscript:\n{text or '(no speech)'}")}]
    try:
        return ai.ask(QUICK_SYSTEM, content, QuickCheck, effort="low", step="quick_check", clip_id=clip_id)
    except Exception as exc:  # noqa: BLE001 - if the cheap check fails, fall through to the full review
        db.log(f"quick check failed ({exc!r:.150}); doing the full review", "warn", streamer["channel"])
        return QuickCheck(worth_a_look=True, reason="quick check failed")


def find_moment(source: Path, tr: dict, trigger: dict, streamer: dict, spike_offset: float, cfg: dict,
                clip_id: int | None = None) -> Moment:
    duration = probe_duration(source)
    lo, hi = max(0.0, spike_offset - 70), min(duration, spike_offset + cfg["post_spike_sec"])  # fights start early

    def fallback(reason: str) -> Moment:
        s, e = snap_to_speech(max(0.0, spike_offset - 14), spike_offset + 1, tr, cfg["min_clip_sec"],
                              cfg["max_clip_sec"], duration)
        s, e = tidy_cut(*pad(s, e, cfg, duration, tr.get("words")), tr.get("words") or [], duration)
        name = streamer.get("display_name") or streamer["channel"]
        ratio = float(trigger.get("ratio") or 3)
        guess = 7.0 if trigger.get("manual") or trigger.get("source") == "twitch_clip" else min(9.0, 4 + ratio / 2)
        return Moment(worth_clipping=True, reason=reason, start=s, end=e, punchline_at=max(s, spike_offset - 3),
                      predicted_score=round(guess, 1),
                      title=f"{name} can't believe this 💀", alt_title=f"Nobody expected this from {name}",
                      hook_text="Wait for it...", comment="",
                      description=f"{name} live{(' playing ' + trigger['category']) if trigger.get('category') else ''}. "
                                  "#shorts #stream #clips")

    if not ai.available():
        return fallback("heuristic cut (no ANTHROPIC_API_KEY)")

    n = max(2, int(cfg.get("moment_frames", 6)))
    last = max(lo, min(hi, duration - 0.3))  # a frame exactly at the end of the file comes back empty
    activity, loud = audio_activity(source, lo, last)
    loud = [x for x in loud if lo <= x <= last][: max(0, n - 3)]
    k = n - len(loud)  # same number of frames as before: a couple move onto the loudest action
    times = sorted([lo + (last - lo) * i / (k - 1) for i in range(k)] + loud)
    rules = "\n".join(f"- {r}" for r in db.active_rules()) or "- (none yet)"
    from .decisions import title_examples

    examples = title_examples()
    if examples:
        rules += "\n" + examples
    content = [
        {"type": "text", "text": (
            f"Streamer: {streamer.get('display_name') or streamer['channel']} ({streamer['platform']})\n"
            f"Category: {trigger.get('category') or 'unknown'}   Stream title: {trigger.get('title') or 'unknown'}\n"
            f"Recording length: {duration:.1f}s. Chat exploded at t={spike_offset:.1f}s "
            f"({trigger.get('ratio', '?')}x normal rate).\n"
            + (f"This recording is a Twitch clip viewers made, titled {trigger.get('clip_title')!r} with "
               f"{trigger.get('views')} views - the moment is in it. Trim dead air, but keep the whole story.\n"
               if trigger.get("source") == "twitch_clip" else "") +
            f"Chat at the spike:\n" + "\n".join(trigger.get("chat", [])[-30:]) + "\n\n"
            f"Transcript:\n{transcript_text(tr, lo - 10, hi) or '(no speech detected / transcription unavailable)'}\n\n"
            + (f"Audio activity timeline (game + voice loudness, relative to this stream): {activity}\n\n" if activity else "") +
            f"Clip length must be between {cfg['min_clip_sec']} and {cfg['max_clip_sec']} seconds.")},
        *ai.frames_content(source, times),
    ]
    try:
        m = ai.ask(SYSTEM.format(rules=rules), content, Moment, step="moment", clip_id=clip_id)
    except Exception as exc:  # noqa: BLE001
        db.log(f"moment finder failed ({exc!r}); using heuristic cut", "warn", streamer["channel"])
        return fallback("heuristic cut (Claude call failed)")
    m.start, m.end = snap_to_speech(m.start, m.end, tr, cfg["min_clip_sec"], cfg["max_clip_sec"], duration)
    m.start, m.end = pad(m.start, m.end, cfg, duration, tr.get("words"))
    m.start, m.end = tidy_cut(m.start, m.end, tr.get("words") or [], duration)
    m.punchline_at = min(max(m.punchline_at, m.start), m.end)
    return m
