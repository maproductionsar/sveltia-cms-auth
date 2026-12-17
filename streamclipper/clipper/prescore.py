"""pre-score: a quick 0-10 score for every chat spike from free signals, before any AI looks at it.

Like the per-second scoring commercial clippers use (chat + voice + audio fused), but only from what
StreamClipper already has - no AI credits:
- chat: how many different people reacted, and HOW (funny / hype / shock / "clip it") versus noise
  (sub and raid alerts, !commands, copy-pasted walls);
- voice: laughing and exclamations in the transcript around the spike;
- audio: loud moments right before the spike, and whether the streamer was yelling (loud + talking).

Mode "watch" only records the score (shown on each clip) so you can see if it predicts your keepers.
Mode "filter" skips moments under the minimum without spending AI credits. "off" does nothing.
"""

import math
import re
import statistics

FUNNY = {"kekw", "omegalul", "lul", "lulw", "lol", "lmao", "lmfao", "icant", "kekl", "pepelaugh", "haha", "hahaha",
         "hahahaha", "xd", "xdd", "💀", "😂", "🤣", "dead", "bruh", "kek", "lmaooo", "lmaoo", "aware", "clueless"}
HYPE = {"pog", "pogchamp", "poggers", "pogu", "letsgo", "goooo", "gooo", "clutch", "insane", "holy", "omg", "hype",
        "w", "ww", "www", "huge", "cracked", "goat", "sheesh", "ez"}
SHOCK = {"?", "??", "???", "????", "what", "wtf", "monkas", "noway", "huh", "wait", "nah", "bro", "omg", "wow",
         "yikes", "f", "rip", "l", "oof"}
NOISE_WORDS = ("raid", "gifted", "subbed", "sub ", "subs", "hype train", "welcome", "first", "<3", "followed",
               "bits", "prime", "giveaway", "!")
BOTS = {"nightbot", "streamelements", "streamlabs", "moobot", "fossabot", "wizebot", "sery_bot", "soundalerts"}

VOICE_LAUGH = re.compile(r"\b(ha(ha)+|lmao|laugh\w*)\b|\[laugh|\(laugh", re.I)
VOICE_EXCLAIM = re.compile(r"\b(oh my god|no no|what the|let'?s go|holy|bro+|dude|yo+|oh no|are you kidding|"
                           r"no way|what|wait)\b", re.I)


def _tokens(msg: str) -> list[str]:
    return re.findall(r"[\w']+|\?+|[💀😂🤣]", msg.lower())


def chat_part(trigger: dict) -> tuple[float, list[str], dict]:
    msgs = [m for m in (trigger.get("chat") or []) if m and m.strip()]
    nicks = trigger.get("chat_nicks") or []
    info: dict = {}
    if not msgs:
        return 0.0, [], info
    noise = [m for m in msgs if m.lstrip().startswith("!") or any(w in m.lower() for w in NOISE_WORDS[:-1])]
    real = [m for m in msgs if m not in noise]
    cats = {"funny": 0, "hype": 0, "shock": 0}
    clip = 0
    for m in real:
        t = set(_tokens(m))
        cats["funny"] += bool(t & FUNNY)
        cats["hype"] += bool(t & HYPE)
        cats["shock"] += bool(t & SHOCK)
        clip += "clip" in m.lower()
    n = len(msgs)
    react = max(cats.values()) / max(1, len(real))
    distinct = len({m.strip().lower() for m in msgs}) / n
    users = len({u for u in nicks if u.lower() not in BOTS}) if nicks else None
    ratio = float(trigger.get("ratio") or 1)
    if not trigger.get("baseline"):  # baseline 0 makes the ratio meaningless
        ratio = min(ratio, 5)
    score = min(2.0, math.log10(max(ratio, 1)) * 1.5)                     # how far above normal chat
    score += min(3.0, react * 4) + (0.5 if clip >= 2 else 0)            # how strongly people reacted
    score -= 3.0 * len(noise) / n                                       # alerts, commands, raids
    score -= 1.0 if distinct < 0.35 else 0                              # one copy-pasted wall
    if users is not None:                                               # many different people > a few spammers
        score += min(1.5, users / 12)
        info["chatters"] = users
    kind = max(cats, key=cats.get) if max(cats.values()) else None
    reasons = []
    if kind and react >= 0.25:
        reasons.append(f"{kind} chat")
    if clip >= 2:
        reasons.append("chat says clip it")
    if len(noise) / n > 0.4:
        reasons.append("mostly alerts/commands")
    info.update({"react": round(react, 2), "kind": kind, "noise": round(len(noise) / n, 2)})
    return score, reasons, info


def voice_part(words: list[dict], lo: float, hi: float) -> tuple[float, list[str]]:
    text = " ".join(w["w"] for w in words if lo <= w["s"] <= hi)
    if not text:
        return 0.0, ["no talking"]
    score, reasons = 0.0, []
    if VOICE_LAUGH.search(text):
        score += 1.5
        reasons.append("laughing")
    ex = len(VOICE_EXCLAIM.findall(text))
    if ex:
        score += min(1.5, 0.5 * ex)
        reasons.append("exclaiming")
    return score, reasons


def audio_part(loud: dict[int, float], words: list[dict], lo: float, hi: float) -> tuple[float, list[str]]:
    vals = [v for v in loud.values() if v > -70]
    if len(vals) < 5:
        return 0.0, []
    base = statistics.median(vals)
    secs = [s for s in range(int(lo), int(hi) + 1) if s in loud]
    if not secs:
        return 0.0, []
    peak_s = max(secs, key=lambda s: loud[s])
    jump = loud[peak_s] - base
    score, reasons = 0.0, []
    if jump >= 10:
        score += 1.5
        reasons.append("loud moment")
    elif jump >= 5:
        score += 0.75
    talking = any(peak_s - 1 <= w["s"] <= peak_s + 1 for w in words)
    if jump >= 8 and talking:
        score += 1.0
        reasons.append("yelling")
    return score, reasons


def compute(trigger: dict, transcript: dict | None, loud: dict[int, float] | None, spike_offset: float) -> dict:
    if trigger.get("manual"):
        return {"score": 10.0, "why": ["you clipped it"]}
    words = (transcript or {}).get("words") or []
    lo, hi = spike_offset - 25, spike_offset + 5  # chat reacts a few seconds after the moment
    c, cr, info = chat_part(trigger)
    v, vr = voice_part(words, lo, hi)
    a, ar = audio_part(loud or {}, words, lo, hi)
    score = max(0.0, min(10.0, c + v + a))
    why = cr + vr + ar
    if trigger.get("source") == "twitch_clip":  # a viewer already chose this moment
        score, why = max(score, 7.0), why + ["viewers clipped it"]
    return {"score": round(score, 1), "why": why, "chat": round(c, 1), "voice": round(v, 1), "audio": round(a, 1),
            **info}
