"""Shared Claude helpers + frame extraction."""

import base64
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


def ask(system: str, content: list[dict], schema: type[T], effort: str = "medium") -> T:
    """One structured Claude call. Raises on refusal / unparsable output."""
    response = client().messages.parse(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        system=system,
        output_config={"effort": effort},
        messages=[{"role": "user", "content": content}],
        output_format=schema,
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    if response.parsed_output is None:
        raise RuntimeError(f"no structured output (stop_reason={response.stop_reason})")
    return response.parsed_output
