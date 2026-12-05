"""Shared Claude helpers + frame extraction."""

import base64
import time
import subprocess
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from .config import CLAUDE_MODEL, has_anthropic

T = TypeVar("T", bound=BaseModel)
_client = None


def client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic()
    return _client


def available() -> bool:
    return has_anthropic()


def frame_jpeg(video: Path, t: float, width: int = 640) -> bytes | None:
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, t):.2f}", "-i", str(video),
         "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
        capture_output=True,
    )
    return r.stdout or None


def frames_content(video: Path, times: list[float], width: int = 640) -> list[dict]:
    blocks: list[dict] = []
    for t in times:
        data = frame_jpeg(video, t, width)
        if not data:
            continue
        blocks.append({"type": "text", "text": f"Frame at t={t:.1f}s:"})
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                   "data": base64.b64encode(data).decode()}})
    return blocks


# USD per million tokens: (input, output). Cache writes bill at 125% of input; cache reads at CACHE_READ.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0), "claude-opus-5": (5.0, 25.0), "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0), "claude-sonnet-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}
CACHE_READ = {"claude-opus-5-5": 0.20, "claude-sonnet-5-5": 0.10, "claude-fable-5-2": 0.20}  # $/M; others: 10% of input


def _record_usage(step: str, clip_id: int | None, model: str, usage) -> None:
    from . import db

    inp = getattr(usage, "input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0  # includes thinking tokens
    cr = getattr(usage, "cache_read_input_tokens", 0) or 0
    cw = getattr(usage, "cache_creation_input_tokens", 0) or 0
    price = PRICES.get(model)
    cost = None
    if price:
        read = CACHE_READ.get(model, price[0] * 0.1)
        cost = (inp * price[0] + cr * read + cw * price[0] * 1.25 + out * price[1]) / 1_000_000
    db.ex("INSERT INTO ai_usage(ts, clip_id, step, model, input_tokens, output_tokens, cache_read_tokens, "
          "cache_write_tokens, cost) VALUES(?,?,?,?,?,?,?,?,?)",
          (time.time(), clip_id, step, model, inp, out, cr, cw, cost))


def ask(system: str, content: list[dict], schema: type[T], effort: str = "medium",
        step: str = "other", clip_id: int | None = None) -> T:
    """One structured Claude call, with its token use and cost recorded. Raises on refusal / unparsable output."""
    import anthropic

    from . import health

    try:
        response = client().messages.parse(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            # The instructions + house rules are identical on every call of a step, so Claude caches them
            # and re-reads them at a fraction of the price (5% on Opus 5.5). The clip itself comes after.
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            output_config={"effort": effort},
            messages=[{"role": "user", "content": content}],
            output_format=schema,
        )
    except anthropic.AuthenticationError:
        health.failure("claude", "the API key was rejected - check ANTHROPIC_API_KEY in .env")
        raise
    except anthropic.PermissionDeniedError:
        health.failure("claude", "the API key isn't allowed to use this model")
        raise
    except anthropic.BadRequestError as exc:
        if "credit" in str(exc).lower() or "billing" in str(exc).lower():
            health.failure("claude", "out of API credits - add credits at console.anthropic.com")
        raise
    except anthropic.APIConnectionError:
        health.failure("claude", "can't reach the Claude API (network)")
        raise
    health.ok("claude")
    try:
        _record_usage(step, clip_id, CLAUDE_MODEL, response.usage)
    except Exception:  # noqa: BLE001 - never fail a clip because bookkeeping failed
        pass
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    if response.parsed_output is None:
        raise RuntimeError(f"no structured output (stop_reason={response.stop_reason})")
    return response.parsed_output
