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


def pad(start: float, end: float, cfg: dict, duration: float) -> tuple[float, float]:
    """Add the lead-in / tail padding from Settings, within the recording."""
    off_s, off_e = cfg.get("_timing_offsets", (0.0, 0.0))  # learned from your adjustments
    return (round(max(0.0, start - float(cfg.get("lead_in_sec", 0)) + off_s), 2),
            round(min(duration, end + float(cfg.get("tail_sec", 0)) + off_e), 2))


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
    if end - start > max_len:
        end = start + max_len
    return round(start, 2), round(end, 2)


SYSTEM = """You are the clip editor for a short-form channel that posts the best moments from livestreams \
(any game or category - gaming, Just Chatting, IRL, sports, etc).
You get: a transcript of a stream recording with timestamps, the live chat at the moment chat exploded, \
and frames from the recording. Chat spikes a few seconds AFTER the moment happened.
Find the single best self-contained moment and return tight cut points. Look for the punchline: irony, a self-own, \
an absurd in-game/IRL line, a big fail or clutch, and the streamer's reaction.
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
    lo, hi = max(0.0, spike_offset - 45), min(duration, spike_offset + cfg["post_spike_sec"])

    def fallback(reason: str) -> Moment:
        s, e = snap_to_speech(max(0.0, spike_offset - 14), spike_offset + 1, tr, cfg["min_clip_sec"],
                              cfg["max_clip_sec"], duration)
        s, e = pad(s, e, cfg, duration)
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
    times = [lo + (last - lo) * i / (n - 1) for i in range(n)]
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
               f"{trigger.get('views')} views - the moment is in it. Find the tightest version.\n"
               if trigger.get("source") == "twitch_clip" else "") +
            f"Chat at the spike:\n" + "\n".join(trigger.get("chat", [])[-30:]) + "\n\n"
            f"Transcript:\n{transcript_text(tr, lo - 10, hi) or '(no speech detected / transcription unavailable)'}\n\n"
            f"Clip length must be between {cfg['min_clip_sec']} and {cfg['max_clip_sec']} seconds.")},
        *ai.frames_content(source, times),
    ]
    try:
        m = ai.ask(SYSTEM.format(rules=rules), content, Moment, step="moment", clip_id=clip_id)
    except Exception as exc:  # noqa: BLE001
        db.log(f"moment finder failed ({exc!r}); using heuristic cut", "warn", streamer["channel"])
        return fallback("heuristic cut (Claude call failed)")
    m.start, m.end = snap_to_speech(m.start, m.end, tr, cfg["min_clip_sec"], cfg["max_clip_sec"], duration)
    m.start, m.end = pad(m.start, m.end, cfg, duration)
    m.punchline_at = min(max(m.punchline_at, m.start), m.end)
    return m
