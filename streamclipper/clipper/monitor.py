"""live-monitor: follows Twitch chat for every enabled streamer, polls live status + category,
runs the rolling recorders and fires a callback when chat spikes."""

import asyncio
import random
import ssl
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import httpx

from . import db, schedule
from .config import env, has_twitch_api
from .recorder import Recorder

IRC_HOST, IRC_PORT = "irc.chat.twitch.tv", 6697


@dataclass
class ChannelState:
    channel: str
    live: bool | None = None  # None = unknown (no Twitch API credentials)
    category: str | None = None
    title: str | None = None
    viewers: int | None = None
    messages: deque = field(default_factory=lambda: deque(maxlen=20000))  # (ts, keyword_hit, text, nick)
    baseline: float = 0.0  # messages/sec, slow EMA
    last_spike: float = 0.0
    spikes_today: int = 0

    def rate(self, window: float, now: float) -> tuple[int, int]:
        n = k = 0
        for ts, kw, *_ in reversed(self.messages):
            if ts < now - window:
                break
            n += 1
            k += kw
        return n, k

    def sample(self, since: float, limit: int = 40) -> list[str]:
        return [m[2] for m in self.messages if m[0] >= since][-limit:]

    def chatters(self, since: float) -> list[str]:
        return list({m[3] for m in self.messages if m[0] >= since and len(m) > 3 and m[3]})


SpikeCallback = Callable[[dict, ChannelState, dict], Awaitable[None]]


def category_allowed(streamer: dict, category: str | None) -> bool:
    wanted = streamer["categories"] or [
        c.strip() for c in str(db.setting("global_categories")).split(",") if c.strip()
    ]
    if not wanted:
        return True
    if category is None:  # unknown (no Twitch API) - don't block
        return True
    cat = category.lower()
    return any(w.lower() in cat or cat in w.lower() for w in wanted)


class Monitor:
    def __init__(self, on_spike: SpikeCallback):
        self.on_spike = on_spike
        self.states: dict[str, ChannelState] = {}
        self.recorders: dict[str, Recorder] = {}
        self.joined: set[str] = set()
        self._writer: asyncio.StreamWriter | None = None
        self._token: str | None = None
        self._tasks: list[asyncio.Task] = []
        self.irc_connected = False

    # ---------- lifecycle ----------

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._irc_loop()),
            asyncio.create_task(self._eval_loop()),
            asyncio.create_task(self._status_loop()),
            asyncio.create_task(self._recorder_loop()),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for r in self.recorders.values():
            r.stop()

    def streamers(self) -> list[dict]:
        return [s for s in db.list_streamers() if s["enabled"]]

    def state(self, channel: str) -> ChannelState:
        if channel not in self.states:
            self.states[channel] = ChannelState(channel)
        return self.states[channel]

    async def sync(self) -> None:
        """Call after adding/removing/toggling streamers: JOIN/PART chat and stop recorders."""
        wanted = {s["channel"] for s in self.streamers() if s["platform"] == "twitch"}
        if self._writer:
            for ch in wanted - self.joined:
                self._send(f"JOIN #{ch}")
            for ch in self.joined - wanted:
                self._send(f"PART #{ch}")
        self.joined = wanted if self._writer else set()
        for ch in list(self.recorders):
            if ch not in {s["channel"] for s in self.streamers()}:
                self.recorders.pop(ch).stop()

    # ---------- chat (anonymous, read-only IRC) ----------

    def _send(self, line: str) -> None:
        if self._writer:
            self._writer.write((line + "\r\n").encode())

    async def _irc_loop(self) -> None:
        backoff = 2
        while True:
            try:
                reader, writer = await asyncio.open_connection(IRC_HOST, IRC_PORT, ssl=ssl.create_default_context())
                self._writer = writer
                self._send("PASS SCHMOOPIIE")
                self._send(f"NICK justinfan{random.randint(10000, 99999)}")
                self.joined = set()
                await self.sync()
                self.irc_connected = True
                db.log("connected to Twitch chat")
                backoff = 2
                keywords = []
                kw_refresh = 0.0
                while True:
                    raw = await asyncio.wait_for(reader.readline(), timeout=360)
                    if not raw:
                        raise ConnectionError("chat connection closed")
                    line = raw.decode(errors="ignore").rstrip("\r\n")
                    if line.startswith("PING"):
                        self._send("PONG" + line[4:])
                        continue
                    # :nick!nick@nick.tmi.twitch.tv PRIVMSG #channel :message
                    parts = line.split(" ", 3)
                    if len(parts) == 4 and parts[1] == "PRIVMSG":
                        if time.time() > kw_refresh:
                            keywords = [k.strip().lower() for k in str(db.setting("spike_keywords")).split(",") if k.strip()]
                            kw_refresh = time.time() + 30
                        channel = parts[2].lstrip("#")
                        text = parts[3][1:] if parts[3].startswith(":") else parts[3]
                        low = text.lower()
                        hit = any(k in low for k in keywords)
                        nick = parts[0].lstrip(":").split("!", 1)[0]
                        self.state(channel).messages.append((time.time(), hit, text[:200], nick))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect on anything
                self.irc_connected = False
                self._writer = None
                db.log(f"chat connection error: {exc!r}; retrying in {backoff}s", "warn")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)

    # ---------- spike detection ----------

    async def _eval_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            cfg = db.get_settings()
            if not schedule.watching_allowed(cfg):
                continue
            now = time.time()
            window = float(cfg["spike_window_sec"])
            for s in self.streamers():
                st = self.state(s["channel"])
                n, kw = st.rate(window, now)
                current = n / window
                # baseline: slow EMA of the per-second rate; ignore while spiking so spikes don't inflate it
                if st.baseline == 0:
                    st.baseline = current
                elif current < st.baseline * 2:
                    st.baseline = st.baseline * 0.995 + current * 0.005
                sens = max(0.1, float(s["sensitivity"]))
                min_msgs = cfg["spike_min_messages"] / sens
                mult = max(1.2, cfg["spike_multiplier"] / sens)
                is_spike = (n >= min_msgs and current > max(st.baseline, 0.2) * mult) or kw >= cfg["keyword_burst"] / sens
                if not is_spike or now - st.last_spike < cfg["cooldown_sec"]:
                    continue
                rec = self.recorders.get(s["channel"])
                if st.live is False or not (rec and rec.running):
                    # offline (or not recording yet): nothing to clip, so don't create a clip or spend AI credits
                    st.last_spike = now  # also stops a burst of offline chat from re-triggering every second
                    continue
                if not category_allowed(s, st.category):
                    continue
                st.last_spike = now
                st.spikes_today += 1
                info = {
                    "ts": now, "messages_in_window": n, "keyword_hits": kw,
                    "rate": round(current, 2), "baseline": round(st.baseline, 2),
                    "ratio": round(current / max(st.baseline, 0.01), 1),
                    "chat": st.sample(now - window - 5), "chat_nicks": st.chatters(now - window - 5),
                    "category": st.category, "title": st.title,
                }
                db.log(f"chat spike x{info['ratio']} ({n} msgs, {kw} keyword hits)", channel=s["channel"])
                asyncio.create_task(self.on_spike(s, st, info))

    # ---------- live status + category (Twitch Helix, optional) ----------

    async def _helix_token(self, client: httpx.AsyncClient) -> str:
        if not self._token:
            r = await client.post("https://id.twitch.tv/oauth2/token", params={
                "client_id": env("TWITCH_CLIENT_ID"), "client_secret": env("TWITCH_CLIENT_SECRET"),
                "grant_type": "client_credentials"})
            r.raise_for_status()
            self._token = r.json()["access_token"]
        return self._token

    async def _status_loop(self) -> None:
        if not has_twitch_api():
            db.log("TWITCH_CLIENT_ID/SECRET not set: live status and category filtering disabled", "warn")
            return
        async with httpx.AsyncClient(timeout=20) as client:
            while True:
                try:
                    channels = [s["channel"] for s in self.streamers() if s["platform"] == "twitch"]
                    for i in range(0, len(channels), 100):
                        batch = channels[i:i + 100]
                        token = await self._helix_token(client)
                        r = await client.get("https://api.twitch.tv/helix/streams",
                                             params=[("user_login", c) for c in batch] + [("first", "100")],
                                             headers={"Client-Id": env("TWITCH_CLIENT_ID"),
                                                      "Authorization": f"Bearer {token}"})
                        if r.status_code == 401:
                            self._token = None
                            continue
                        r.raise_for_status()
                        live = {d["user_login"].lower(): d for d in r.json()["data"]}
                        from . import health

                        health.ok("twitch")
                        for c in batch:
                            st = self.state(c)
                            d = live.get(c.lower())
                            was_live = st.live
                            st.live = d is not None
                            st.category = d["game_name"] if d else None
                            st.title = d["title"] if d else None
                            st.viewers = d["viewer_count"] if d else None
                            if was_live is not None and was_live != st.live:
                                db.log(f"went {'LIVE' if st.live else 'offline'}"
                                       + (f" - {st.category}" if st.live else ""), channel=c)
                except Exception as exc:  # noqa: BLE001
                    db.log(f"live-status poll failed: {exc!r}", "warn")
                    from . import health

                    health.failure("twitch", f"live-status checks are failing ({str(exc)[:100]})")
                await asyncio.sleep(60)

    # ---------- recorders ----------

    async def _recorder_loop(self) -> None:
        while True:
            keep = float(db.setting("buffer_minutes"))
            for s in self.streamers():
                ch = s["channel"]
                st = self.state(ch)
                rec = self.recorders.get(ch)
                should = (schedule.watching_allowed() and st.live is not False
                          and category_allowed(s, st.category))
                if should:
                    if rec is None:
                        try:
                            rec = self.recorders[ch] = Recorder(ch, s["platform"])
                        except ValueError as exc:
                            db.log(f"not recording: {exc}", "error", ch)
                            continue
                    rec.check()
                    rec.start()
                elif rec is not None and rec.running:
                    rec.stop()
                    db.log("recorder stopped (paused, offline or category not tracked)", channel=ch)
                if rec:
                    rec.prune(keep)
            await asyncio.sleep(5)
