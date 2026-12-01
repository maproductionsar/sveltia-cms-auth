"""notifications: Slack incoming-webhook reports."""

import httpx

from . import db
from .config import env


async def slack(text: str) -> None:
    url = env("SLACK_WEBHOOK_URL")
    if not url:
        return
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            await c.post(url, json={"text": text})
    except httpx.HTTPError as exc:
        db.log(f"slack post failed: {exc!r}", "warn")
