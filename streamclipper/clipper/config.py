"""Environment-driven configuration. Values that change at runtime live in the DB settings table."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


def reload_env(*keys: str) -> None:
    """Pick up values a sign-in script just wrote to .env (the normal load never overwrites)."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() in keys:
            os.environ[key.strip()] = value.strip().strip('"').strip("'")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


DATA_DIR = (ROOT / env("DATA_DIR", "./data")).resolve()
BUFFER_DIR = DATA_DIR / "buffers"
CLIPS_DIR = DATA_DIR / "clips"
DB_PATH = DATA_DIR / "clipper.db"
SFX_DIR = ROOT / "assets" / "sfx"

if DATA_DIR.parts[:2] == ("/", "Volumes") and len(DATA_DIR.parts) > 2:
    _volume = Path("/Volumes") / DATA_DIR.parts[2]
    if not _volume.is_mount():
        # The external drive isn't plugged in. Creating the folder now would put it on the internal disk
        # (and record there), so stop; the Mac's login item retries every 30 seconds until the drive is back.
        raise SystemExit(f"StreamClipper: the drive {_volume} isn't mounted - waiting for it. "
                         "Plug it in and StreamClipper starts by itself.")

for _d in (DATA_DIR, BUFFER_DIR, CLIPS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

CLAUDE_MODEL = env("CLAUDE_MODEL", "claude-opus-5-5")
WHISPER_MODEL = env("WHISPER_MODEL", "small")


def has_anthropic() -> bool:
    return bool(env("ANTHROPIC_API_KEY") or env("ANTHROPIC_AUTH_TOKEN"))


def has_twitch_api() -> bool:
    return bool(env("TWITCH_CLIENT_ID") and env("TWITCH_CLIENT_SECRET"))


def has_tiktok() -> bool:
    return bool(env("TIKTOK_CLIENT_KEY") and env("TIKTOK_CLIENT_SECRET"))


def has_youtube() -> bool:
    return bool(env("YOUTUBE_CLIENT_ID") and env("YOUTUBE_CLIENT_SECRET") and env("YOUTUBE_REFRESH_TOKEN"))


# Defaults for the runtime-editable settings (shown on the dashboard Settings tab).
DEFAULT_SETTINGS = {
    "spike_multiplier": 3.0,  # chat rate must exceed baseline * this
    "spike_min_messages": 25,  # ...and at least this many msgs in the spike window
    "spike_window_sec": 10,
    "spike_keywords": "LMAO,LMFAO,LUL,LULW,KEKW,OMEGALUL,???,CLIP IT,CLIP THAT,NO WAY,WTF,HOLY,💀,😂",
    "keyword_burst": 12,  # this many keyword hits in the window also counts as a spike
    "cooldown_sec": 90,
    "buffer_minutes": 3,  # rolling recording kept per live streamer
    "post_spike_sec": 20,  # keep recording this long after the spike before cutting
    "min_clip_sec": 7,
    "max_clip_sec": 30,
    "lead_in_sec": 0.5,  # extra time kept before every cut (raise if clips start too late)
    "tail_sec": 1.0,
    "learn_timing": True,
    "channel_handle": "@StreamerGamingMoments",  # shown in the watermark and end card
    "watermark": True,
    "watermark_position": "top-right",  # top-left | top-right | bottom-left | bottom-right
    "caption_color": "#FFFFFF",
    "caption_highlight": "#FFF000",  # colour of the word being spoken
    "caption_emphasis": "#3DFF6E",  # colour of key words the AI picks (names, NO WAY, numbers...)
    "caption_pop": True,
    "prescore_mode": "watch",  # off | watch (just score + show it) | filter (skip low scores before any AI)
    "prescore_min": 3.0,  # filter mode: moments scoring under this are skipped without AI credits
    "auto_dead_air": True,  # cut quiet pauses (no talking and no loud action) out of new clips - no AI credits
    "dead_air_min_sec": 0.7,  # pauses at least this long are cut...
    "dead_air_max_sec": 3.5,  # ...but longer quiet stretches stay (often a deliberate tense build-up)
    "auto_cover": True,  # make a cover for each Short and set it as the YouTube thumbnail (no AI credits)
    "cover_style": "luxe",  # luxe = thin frame + lettering with a subtle gradient in the brand colour; bold = bright border, yellow/white text
    "cover_border": "#FFE600,#FF8A00",  # gradient border colours, top -> bottom; blank = no border  # the word being spoken pops (briefly scales up)
    "end_card": False,  # off: Shorts loop, and an end card breaks the loop (hurts replays/retention)
    "end_card_text": "Follow for more",
    "end_card_sec": 1.2,
    "logo_file": "branding/e-sgm-yellow.png",  # relative to the app folder, or an uploaded logo; blank = no logo
    "weekly_report": True,  # a weekly summary to Discord/Slack: posts, views, AI spend, streamers (no AI credits)
    "weekly_report_day": "Sunday",
    "weekly_report_time": "7 PM",  # Eastern (or your Schedule time zone)
    "compilation_enabled": True,  # build a weekly "Best of" countdown video
    "compilation_day": "Sunday",
    "compilation_time": "6 PM",  # Eastern (or your Schedule time zone)
    "compilation_size": 10,  # how many clips in the countdown
    "keep_recordings_days": 8,  # delete raw recordings of finished clips after this many days
    "keep_rejected_days": 14,  # delete all files of rejected/failed clips after this many days
    "keep_published_days": 30,  # delete local copies of published Shorts after this many days (0 = keep)
    "min_free_gb": 20,  # emergency cleanup below this much free space (0 = off)
    "discovery_enabled": True,  # suggest new streamers to track (Twitch API, no AI credits)
    "discovery_min_viewers": 1500,
    "discovery_max_viewers": 0,  # 0 = no limit
    "discovery_language": "en",  # blank = any language
    "twitch_clips_enabled": True,  # also clip moments viewers clipped on Twitch (needs Twitch API keys)
    "twitch_clip_min_views": 20,  # a Twitch clip needs this many views to count
    "twitch_clips_per_hour": 2,  # max Twitch-clip moments per streamer per hour (each costs like a normal clip)  # shift new cuts by how you usually adjust them (no AI credits)  # extra time kept after every cut (raise if clips end too early)
    "min_score": 7.0,  # virality critic score (0-10) required to publish
    "min_predicted_score": 5.0,  # only edit moments the AI predicts at least this (0-10); 0 = edit everything
    "max_attempts": 2,  # edit + at most one re-cut; use "Force through" for clips you like anyway
    "auto_publish": False,  # False = clips wait in "Ready" for your approval on the dashboard
    "schedule_gap_min": 90,  # spacing between scheduled uploads
    "smart_posting": True,
    "tiktok_with_youtube": True,  # also send each clip to your TikTok inbox when it goes to YouTube (if TikTok is connected)
    "auto_upload_drafts": True,  # upload Drafts automatically (starred first) whenever YouTube accepts uploads
    "draft_retry_minutes": 60,  # while YouTube refuses (upload limit), wait this long between tries
    "title_testing": True,  # swap an underperforming Short's title after a day, keep whichever does better  # schedule into the hours your clips do best (see the Schedule tab)
    "global_categories": "",  # comma list; empty = any game/category
    "pinned_comment": "Who did it best? 👇",  # fallback when a clip has no comment of its own
    "ai_comment": True,  # the moment finder writes a comment about each clip (same AI call, no extra cost)
    "max_parallel_jobs": 1,
    "pause_mode": "running",  # running | editing (queue edits, keep recording) | all (stop everything)
    "work_hours": "",
    "pause_hours": "",
    "timezone": "America/New_York",  # schedule times are in this zone (Eastern, follows daylight saving)  # pause EVERYTHING during these times, e.g. "09:00-17:00"; blank = never  # when editing may run, e.g. "23:00-09:00, 12:00-13:00"; blank = any time
    "low_priority": True,  # edit at idle CPU priority so your own apps come first
    "ai_quick_check": True,  # cheap text-only check before the full frames call; drops spikes with nothing in them
    "moment_frames": 6,  # frames the moment finder looks at
    "critic_frames": 3,  # frames the critic looks at (start, middle, end)
    "critic_low_effort": True,  # cheaper critic: thinks less (switch off for more careful judging)
    "reedit_within": 1.5,  # only re-cut a clip if the critic scored it within this many points of the minimum
}
