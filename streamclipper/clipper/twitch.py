"""Minimal Twitch Helix API client (app access token). Used by Twitch-clip scanning and streamer discovery."""

import httpx

from .config import env, has_twitch_api

_token: str | None = None
_user_ids: dict[str, str] = {}


async def _get_token(client: httpx.AsyncClient) -> str:
    global _token
    if not _token:
        r = await client.post("https://id.twitch.tv/oauth2/token", params={
            "client_id": env("TWITCH_CLIENT_ID"), "client_secret": env("TWITCH_CLIENT_SECRET"),
            "grant_type": "client_credentials"})
        if r.status_code in (400, 401, 403):
            from . import health

            health.failure("twitch", "Twitch rejected the API keys - check TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET")
        r.raise_for_status()
        _token = r.json()["access_token"]
    return _token


async def helix(path: str, params: list[tuple[str, str]] | dict) -> dict:
    """GET https://api.twitch.tv/helix/<path>. Raises if Twitch API keys aren't configured."""
    global _token
    if not has_twitch_api():
        raise RuntimeError("Twitch API keys are not set")
    async with httpx.AsyncClient(timeout=20) as client:
        for _ in range(2):
            token = await _get_token(client)
            r = await client.get(f"https://api.twitch.tv/helix/{path}", params=params,
                                 headers={"Client-Id": env("TWITCH_CLIENT_ID"), "Authorization": f"Bearer {token}"})
            if r.status_code == 401:
                _token = None
                continue
            r.raise_for_status()
            from . import health

            health.ok("twitch")
            return r.json()
    from . import health

    health.failure("twitch", "Twitch rejected the API keys - check TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET")
    raise RuntimeError("Twitch rejected the API token twice")


async def user_id(login: str) -> str | None:
    login = login.lower()
    if login not in _user_ids:
        data = (await helix("users", {"login": login})).get("data", [])
        if not data:
            return None
        _user_ids[login] = data[0]["id"]
    return _user_ids[login]
