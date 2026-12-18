"""notifications: Slack and/or Discord incoming-webhook reports (set either or both in .env)."""

import re

import httpx

from . import db
from .config import env

# messages are written in Slack style; Discord needs a few things translated
EMOJI = {":clapper:": "🎬", ":rocket:": "🚀", ":bar_chart:": "📊", ":white_check_mark:": "✅",
         ":rotating_light:": "🚨", ":tv:": "📺", ":warning:": "⚠️", ":trophy:": "🏆", ":movie_camera:": "🎥"}


DIVIDER = "━━━━━━━━━━━━━━━━━━━━"


def to_discord(text: str) -> str:
    for code, emo in EMOJI.items():
        text = text.replace(code, emo)
    text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"[\2](\1)", text)  # <url|label> -> [label](url)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    return re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"**\1**", text)  # Slack *bold* -> Discord **bold**


def _chunks(text: str, size: int = 1900) -> list[str]:
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            out.append(line[:size]); line = line[size:]
        if len(cur) + len(line) + 1 > size:
            out.append(cur); cur = ""
        cur = f"{cur}\n{line}" if cur else line
    return out + ([cur] if cur else [])


async def slack(text: str, raw: bool = False) -> None:
    """Send to every configured chat app (the name is kept from when it was Slack-only).
    raw=True sends the text exactly as is (e.g. a caption meant to be copied)."""
    s_url, d_url = env("SLACK_WEBHOOK_URL"), env("DISCORD_WEBHOOK_URL")
    if not s_url and not d_url:
        return
    async with httpx.AsyncClient(timeout=15) as c:
        if s_url:
            try:
                (await c.post(s_url, json={"text": text})).raise_for_status()
            except httpx.HTTPError as exc:
                db.log(f"slack post failed: {exc!r}", "warn")
        if d_url:
            try:
                # a divider line starts each notification so they're easy to tell apart; copy-ready text
                # (raw, e.g. a TikTok caption) is sent bare so a long-press copies only the caption
                body = text if raw else DIVIDER + "\n" + to_discord(text)
                for part in _chunks(body):  # Discord caps a message at 2000 characters
                    (await c.post(d_url, json={"content": part, "username": "StreamClipper",
                                               "allowed_mentions": {"parse": []}})).raise_for_status()
            except httpx.HTTPError as exc:
                db.log(f"discord post failed: {type(exc).__name__}", "warn")  # the URL is a secret - don't log it
