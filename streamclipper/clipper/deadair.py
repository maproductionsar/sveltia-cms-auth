"""dead-air removal: cut out pauses where nobody talks AND nothing loud happens. No AI credits.

Uses the word timings from the transcript and the per-second loudness of the recording:
- a gap between two words counts only if it is between `dead_air_min_sec` and `dead_air_max_sec` long
  (very long quiet stretches are often deliberate - a tense chase, a slow reveal - so they stay);
- the audio in the gap must be quiet - gunfire, explosions, crashes and yelling make it loud, so action stays;
- nothing is cut around the punchline (the reaction often starts with a silent beat);
- a little breathing room is kept on both sides of each cut so words never get clipped.
The cuts show up on the timeline as removed parts, so you can put any of them back.
"""

import statistics

PAD = 0.15  # seconds kept after the last word and before the next one
PUNCH_GUARD = (1.5, 2.5)  # seconds before / after the punchline that are never cut


def plan(words: list[dict], start: float, end: float, loud: dict[int, float], punch_at: float | None,
         cfg: dict) -> list[list[float]] | None:
    """Return the parts to keep ([[s, e], ...] in recording time), or None when there's nothing worth cutting."""
    if not cfg.get("auto_dead_air", True):
        return None
    lo, hi = float(cfg.get("dead_air_min_sec", 0.7)), float(cfg.get("dead_air_max_sec", 3.5))
    inside = sorted((w for w in words if w.get("w") and w["s"] >= start and w["e"] <= end), key=lambda w: w["s"])
    if len(inside) < 2:
        return None
    vals = [loud[s] for s in range(int(start), int(end) + 1) if s in loud and loud[s] > -70]
    base = statistics.median(vals) if len(vals) >= 3 else None

    def quiet(a: float, b: float) -> bool:
        if base is None:
            return False  # no loudness data: don't risk cutting action
        secs = [loud.get(s) for s in range(int(a), int(b) + 1)]
        secs = [v for v in secs if v is not None]
        return bool(secs) and max(secs) < base + 3  # nothing louder than normal talking level

    removed = []
    for prev, nxt in zip(inside, inside[1:]):
        gap = nxt["s"] - prev["e"]
        if not (lo <= gap <= hi):
            continue
        a, b = prev["e"] + PAD, nxt["s"] - PAD
        if b - a < 0.35:
            continue
        if punch_at is not None and a < punch_at + PUNCH_GUARD[1] and b > punch_at - PUNCH_GUARD[0]:
            continue
        if quiet(a, b):
            removed.append((round(a, 2), round(b, 2)))
    if not removed:
        return None
    keep, cur = [], start
    for a, b in removed:
        keep.append([round(cur, 2), a])
        cur = b
    keep.append([cur, round(end, 2)])
    total = sum(e - s for s, e in keep)
    if total < float(cfg.get("min_clip_sec", 7)):
        return None  # cutting would make it too short
    return keep
