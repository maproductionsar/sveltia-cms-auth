"""Learns cut timing from your adjustments - plain statistics, no AI calls.

Every clip you re-cut with "Adjust timing" records how far you moved the start and end relative to the
cut the app made; every clip you schedule/post without adjusting records "this timing was fine". New cuts
are then shifted by the typical correction - per streamer once there's enough data for them, otherwise
across all streamers. Samples are stored as the *total* offset you wanted (offset in use + your nudge), so
the learned value converges instead of drifting.
"""

import time

from . import db

MIN_ADJUSTED = 3  # need at least this many real adjustments before shifting anything
WINDOW = 40  # most recent samples considered
CAP = 4.0  # never shift a cut by more than this many seconds


def _set_ai_cut(cid: int, start: float, end: float, offsets: tuple[float, float]) -> None:
    clip = db.get_clip(cid)
    trig = clip.get("trigger") or {}
    trig["ai_cut"] = {"s": start, "e": end, "off_s": offsets[0], "off_e": offsets[1]}
    db.update_clip(cid, trigger=trig)


def remember_cut(cid: int, start: float, end: float, offsets: tuple[float, float]) -> None:
    """Called by the pipeline for the cut it rendered (the baseline your adjustments are measured against)."""
    _set_ai_cut(cid, start, end, offsets)


def _base(clip: dict) -> dict:
    cut = (clip.get("trigger") or {}).get("ai_cut")
    if cut:
        return cut
    # clips made before timing learning existed: measure against their current cut, no offset in use
    return {"s": clip.get("start") or 0.0, "e": clip.get("end") or 0.0, "off_s": 0.0, "off_e": 0.0}


def _upsert(clip: dict, start_target: float, end_target: float, adjusted: bool) -> None:
    db.ex("DELETE FROM timing_samples WHERE clip_id=?", (clip["id"],))
    db.ex("INSERT INTO timing_samples(ts, clip_id, channel, start_target, end_target, adjusted) VALUES(?,?,?,?,?,?)",
          (time.time(), clip["id"], clip.get("channel"), round(start_target, 2), round(end_target, 2), int(adjusted)))


def record_adjustment(clip: dict, new_start: float, new_end: float) -> None:
    b = _base(clip)
    ds, de = new_start - b["s"], new_end - b["e"]  # negative start = you started it earlier
    _upsert(clip, b["off_s"] + ds, b["off_e"] + de, adjusted=abs(ds) >= 0.05 or abs(de) >= 0.05)


def record_approval(clip: dict) -> None:
    """You published a clip without adjusting it: the timing in use was right."""
    if db.one("SELECT id FROM timing_samples WHERE clip_id=?", (clip["id"],)):
        return  # already has an adjustment sample
    b = _base(clip)
    _upsert(clip, b["off_s"], b["off_e"], adjusted=False)


def _trimmed_mean(vals: list[float]) -> float:
    vals = sorted(vals)
    k = len(vals) // 10  # drop the most extreme 10% at each end
    vals = vals[k:len(vals) - k] if len(vals) > 2 * k else vals
    return sum(vals) / len(vals)


def _summarise(rows: list[dict]) -> tuple[float, float]:
    s = max(-CAP, min(CAP, _trimmed_mean([r["start_target"] for r in rows])))
    e = max(-CAP, min(CAP, _trimmed_mean([r["end_target"] for r in rows])))
    return round(s, 1), round(e, 1)


def learned(channel: str | None = None) -> dict:
    """Offsets to apply to new cuts: start (negative = earlier) and end (positive = later)."""
    def sample(where: str, params: tuple) -> list[dict]:
        return db.q(f"SELECT * FROM timing_samples {where} ORDER BY ts DESC LIMIT {WINDOW}", params)

    if channel:
        rows = sample("WHERE channel=?", (channel,))
        if sum(r["adjusted"] for r in rows) >= MIN_ADJUSTED:
            s, e = _summarise(rows)
            return {"start": s, "end": e, "source": "streamer", "samples": len(rows),
                    "adjusted": sum(r["adjusted"] for r in rows)}
    rows = sample("", ())
    adjusted = sum(r["adjusted"] for r in rows)
    if adjusted >= MIN_ADJUSTED:
        s, e = _summarise(rows)
        return {"start": s, "end": e, "source": "all", "samples": len(rows), "adjusted": adjusted}
    return {"start": 0.0, "end": 0.0, "source": "none", "samples": len(rows), "adjusted": adjusted}


def offsets_for(channel: str | None) -> tuple[float, float]:
    if not db.setting("learn_timing"):
        return 0.0, 0.0
    lt = learned(channel)
    return lt["start"], lt["end"]


def overview() -> dict:
    channels = [r["channel"] for r in db.q("SELECT DISTINCT channel FROM timing_samples WHERE channel IS NOT NULL")]
    return {"enabled": bool(db.setting("learn_timing")), "all": learned(None),
            "streamers": {c: learned(c) for c in channels}, "min_adjusted": MIN_ADJUSTED}
