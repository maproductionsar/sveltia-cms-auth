"""Learns from what you decide: rejects, force-throughs, approvals and title rewrites.

- Your title rewrites are shown to Claude as examples of the style you want (a few tokens per clip).
- Once enough new decisions pile up, the hourly learner asks Claude to turn them into house rules
  (source "your decisions"), one call per batch - not per clip.
- Plain statistics suggest a better minimum score when you keep overriding the critic.
"""

import json
import statistics
import time

from pydantic import BaseModel, Field

from . import ai, db

BATCH = 6  # new decisions needed before asking Claude for rules


def record(clip: dict, action: str, detail: dict | None = None) -> None:
    score = (clip.get("scores") or {}).get("overall") if isinstance(clip.get("scores"), dict) else None
    db.ex("INSERT INTO decisions(ts, clip_id, channel, action, score, detail, used) VALUES(?,?,?,?,?,?,0)",
          (time.time(), clip["id"], clip.get("channel"), action, score, json.dumps(detail or {})))


def title_examples(limit: int = 5) -> str:
    rows = db.q("SELECT detail FROM decisions WHERE action='retitle' ORDER BY id DESC LIMIT ?", (limit,))
    pairs = [json.loads(r["detail"]) for r in rows]
    pairs = [p for p in pairs if p.get("old") and p.get("new") and p["old"] != p["new"]]
    if not pairs:
        return ""
    return ("Titles the channel owner rewrote - match THEIR style:\n"
            + "\n".join(f"- {p['old']!r} -> {p['new']!r}" for p in pairs))


def score_suggestion() -> dict | None:
    """If you keep forcing through clips the critic scored low, suggest a lower Min score."""
    min_score = float(db.setting("min_score"))
    forced = [r["score"] for r in db.q("SELECT score FROM decisions WHERE action='force' AND score IS NOT NULL "
                                       "AND ts > ? ", (time.time() - 30 * 86400,))]
    rejected = [r["score"] for r in db.q("SELECT score FROM decisions WHERE action='reject' AND score IS NOT NULL "
                                         "AND ts > ?", (time.time() - 30 * 86400,))]
    if len(forced) >= 5:
        med = statistics.median(forced)
        if med <= min_score - 0.5:
            return {"text": f"You forced through {len(forced)} clips scored around {med:.1f}/10 this month. "
                            f"Consider lowering Min critic score from {min_score:g} to {max(1.0, round(med, 1)):g}.",
                    "suggested": max(1.0, round(med, 1))}
    if len(rejected) >= 5:
        med = statistics.median(rejected)
        if med >= min_score + 0.5:
            return {"text": f"You rejected {len(rejected)} clips the critic scored around {med:.1f}/10 this month. "
                            f"Consider raising Min critic score from {min_score:g} to {round(med + 0.5, 1):g}.",
                    "suggested": round(med + 0.5, 1)}
    return None


def summary() -> dict:
    counts = {r["action"]: r["n"] for r in db.q(
        "SELECT action, COUNT(*) AS n FROM decisions WHERE ts > ? GROUP BY action", (time.time() - 30 * 86400,))}
    pending = db.one("SELECT COUNT(*) AS n FROM decisions WHERE used=0")["n"]
    return {"counts_30d": counts, "waiting": pending, "batch": BATCH, "suggestion": score_suggestion()}


class DecisionLessons(BaseModel):
    rules: list[str] = Field(description="0-3 NEW short, actionable rules for picking/cutting/titling clips that "
                                         "these decisions clearly support. Empty if no clear pattern.")


def lessons_due(force: bool = False) -> bool:
    n = db.one("SELECT COUNT(*) AS n FROM decisions WHERE used=0")["n"]
    return ai.available() and (n >= BATCH or (force and n > 0))


def learn(force: bool = False) -> list[str]:
    """Ask Claude to turn recent decisions into rules. One call per batch."""
    if not lessons_due(force):
        return []
    rows = db.q("""SELECT d.id, d.action, d.score, d.detail, c.title, c.hook, c.channel, c.category, c.start, c."end",
                          c.scores, c.error
                   FROM decisions d LEFT JOIN clips c ON c.id = d.clip_id WHERE d.used=0 ORDER BY d.id LIMIT 40""")
    lines = []
    for r in rows:
        det = json.loads(r["detail"] or "{}")
        summary_txt = ""
        try:
            summary_txt = (json.loads(r["scores"]) or {}).get("summary", "") if r["scores"] else ""
        except (TypeError, ValueError):
            pass
        length = f"{(r['end'] or 0) - (r['start'] or 0):.0f}s" if r["end"] else "?"
        extra = f" | retitled {det.get('old')!r} -> {det.get('new')!r}" if r["action"] == "retitle" else ""
        lines.append(f"{r['action'].upper()} | {r['channel']} | {r['category'] or '-'} | {length} | critic "
                     f"{r['score'] if r['score'] is not None else '-'} | title {r['title']!r} | hook {r['hook']!r}"
                     f" | critic said: {summary_txt[:140]!r}{extra}")
    current = db.active_rules()
    out = ai.ask(
        "You help a livestream-clips channel learn its owner's taste. Below are the owner's recent decisions about "
        "clips the AI made: APPROVE (published as-is), REJECT (owner threw it away), FORCE (owner overrode the "
        "critic and kept it), RETITLE (owner rewrote the title). Distil only clear, repeated patterns into short "
        "rules the moment-finder and critic should follow. Don't repeat existing rules.",
        [{"type": "text", "text": "Existing rules:\n" + "\n".join(f"- {r}" for r in current)
          + "\n\nDecisions:\n" + "\n".join(lines)}],
        DecisionLessons, "medium", "decisions")
    added = []
    for rule in out.rules[:3]:
        if rule not in current:
            db.ex("INSERT INTO rules(text, source, active, created_at) VALUES(?, 'your decisions', 1, ?)",
                  (rule, time.time()))
            added.append(rule)
    db.ex(f"UPDATE decisions SET used=1 WHERE id IN ({','.join(str(r['id']) for r in rows)})")
    for rule in added:
        db.log(f"learned from your decisions: {rule}")
    return added
