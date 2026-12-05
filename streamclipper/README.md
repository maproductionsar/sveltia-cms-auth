# StreamClipper

Watches the streamers you pick, notices when their chat explodes, cuts the moment into a vertical Short,
has an independent AI critic score it, and publishes the good ones to YouTube. It works for any game or
category, and you manage everything from a web dashboard.

```
chat spike ─▶ rolling recording ─▶ Whisper transcript ─▶ Claude picks the moment ─▶ 9:16 edit
   ▲                                                                                   │
   │                         hourly: stats ─▶ learned rules ◀──────────────────────────┤
   │                                                                                   ▼
dashboard (add/remove streamers, categories, cam box, approve)  ◀── quality gate + virality critic
                                                                                       │
                                                                     YouTube upload + schedule + Slack
```

## Modules

| Module | File | What it does |
|---|---|---|
| live-monitor | `clipper/monitor.py` | Reads Twitch chat anonymously. Compares the chat rate with each channel's normal rate and counts keywords (LMAO, KEKW, ???, CLIP IT…). Polls live status and the current category. |
| recorder | `clipper/recorder.py` | Keeps a rolling buffer (default 3 min) of each live stream using streamlink and ffmpeg. |
| find-moments | `clipper/moments.py` | Transcribes with faster-whisper. Claude reads the transcript, the chat burst and frames, then picks tight cut points. Cuts snap to sentence boundaries. |
| edit-clip | `clipper/editor.py` | Renders 1080×1920: cam on top with gameplay below (or full frame over a blurred fill), word-by-word captions, a hook line, a zoom and sound effect on the punchline, and loudness normalisation at a constant 30 fps. |
| quality-gate | `clipper/critic.py` | Uses ffprobe to check resolution, audio and duration. Also checks for freezes, black opening frames and long silences. |
| virality-critic | `clipper/critic.py` | A separate Claude call that never saw the edit scores hook, retention, shareability and cut quality. If a clip fails, it gets fixes and is re-cut, up to N tries. |
| publish | `clipper/publisher.py` | Uploads to YouTube with scheduling and spaced slots. Posts the comment once the video is live. |
| learner + source-scoring | `clipper/learner.py` | Runs hourly. Pulls views and retention, ranks streamers, has Claude turn the data into new house rules and posts a Slack report. |
| notifications | `clipper/notify.py` | Sends Slack and/or Discord webhook messages for new clips, uploads, alerts and the hourly status. |

## Growth features

| Feature | What it does | Costs AI credits? |
|---|---|---|
| **Twitch clips** | Every 5 min, while a streamer is live, popular Twitch clips viewers made (min views, per-hour cap) are downloaded and edited. They skip the quick check, and duplicates of chat-spike moments are skipped. | Yes, like a normal clip |
| **Learns from your decisions** | Rejects, force-throughs, approvals and title rewrites are recorded. Your rewrites become title examples, and every 6 decisions they're turned into rules. Suggests a new minimum score if you keep overriding the critic. | One call per 6 decisions |
| **Branding** | Corner watermark (logo + @handle) and caption colours: the spoken word pops in the highlight colour, and key words the AI picks (names, NO WAY, numbers) get their own colour. An optional "Follow for more" end card is off by default, because Shorts loop and an end card breaks the loop. Live preview and logo upload are in Settings. | No |
| **Weekly Best-of** | Sunday 6 PM ET by default: a landscape countdown of the week's top clips with intro/outro, rank labels, timestamps and streamer credits. You approve it before upload. | No |
| **Smart posting times** | Schedules uploads into your best hours, learned from your views, with 12/3/6/9 PM ET as the starting guess. | No |
| **Covers** | Each Short gets a cover (punchline frame, big hook text, streamer name). The default **luxe** style has a brand-colour edge that fades to transparent and lettering with a subtle gradient in your brand colour (Settings → Branding → highlighted word colour); **bold** uses a bright yellow→orange border set as its YouTube thumbnail once processing finishes. It shows on your channel page, search and suggested videos, never in the video. Preview with 🖼 Cover on a clip card. Needs a verified channel (youtube.com/verify). | No |
| **Weekly report** | Sunday 7 PM ET by default, to Discord/Slack: Shorts posted, views and the top 3, moments caught versus kept (and why the rest were dropped), AI spend and cost per posted Short, and a per-streamer breakdown that flags streamers costing credits without producing clips. Preview or send it now from the Activity tab. | No |
| **Clip-specific comments** | The moment finder writes a comment about what happens in each clip (a question or hot take that gets replies), posted when the Short goes live. Edit it with 💬 on the clip card. Settings → Fallback comment is used for clips without one. | No (same call) |
| **Title testing** | Each clip gets an alternative title. Underperforming Shorts get it after a day, and the better title is kept. | No (same call) |
| **Streamer discovery** | Suggests live streamers in categories that work for you, ranked, with Add/Dismiss on the Streamers tab. | No |
| **Storage cleanup** | Hourly removal of old recordings, rejected clips and superseded versions, plus emergency cleanup when disk is low. Clips waiting for you are never touched. | No |
| **Health alerts** | Banner (and Slack) for an unplugged drive, low disk, chat down, failing recorder, Claude key or credit problems, YouTube sign-in expired, Twitch keys, or stuck or failing clips. Alerts clear once the problem is fixed. | No |

If the external drive isn't plugged in at startup, StreamClipper waits for it instead of writing to the internal disk.

## Run it

Requirements: Python 3.10+, ffmpeg, and a machine that stays on. A GPU helps Whisper but isn't required.

```bash
cd streamclipper
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in what you have (see below)
uvicorn clipper.main:app --host 127.0.0.1 --port 8000
```

**On a Mac**, one script does all of this and also makes it start at login:

```bash
cd streamclipper
./mac/install.sh                                   # or: ./mac/install.sh /Volumes/YourRAID/streamclipper
```

It installs ffmpeg and Python with Homebrew and creates the virtualenv. It then registers a LaunchAgent, so StreamClipper starts when you log in, restarts if it crashes, and keeps the Mac from idle-sleeping while it runs. Logs go to `~/Library/Logs/StreamClipper/`. After editing `.env`, run the script again to restart; `--uninstall` removes the LaunchAgent. On Apple Silicon, Whisper runs on the CPU, which is fine on a Mac Studio.

Open http://127.0.0.1:8000. If you expose it beyond localhost, set `DASHBOARD_PASSWORD` in `.env`, which turns on basic auth.

### What each key unlocks (all optional, the app runs without them)

| Key | Without it |
|---|---|
| `ANTHROPIC_API_KEY` | Cuts are a heuristic window around the spike, scores come from spike strength, and nothing is learned. |
| `TWITCH_CLIENT_ID/SECRET` | No live/offline status and **no category filtering**. Recorders keep retrying instead. |
| `YOUTUBE_*` | Clips stay in **Ready**, and you download them yourself. |
| `SLACK_WEBHOOK_URL` / `DISCORD_WEBHOOK_URL` | No Slack or Discord reports. Set either or both. For Discord: channel Settings → Integrations → Webhooks → New Webhook → Copy Webhook URL. |
| faster-whisper installed | No captions, and the moment finder has no transcript. |

For a YouTube refresh token, create an OAuth client ("Desktop app") in Google Cloud. Enable YouTube Data API v3 and
YouTube Analytics API, then authorise once (for example with the OAuth Playground) using the scopes listed in `.env.example`.

## Using the dashboard

- **Streamers**: add a channel name or URL. Set the **categories** to clip (`Just Chatting, Valorant, Grand Theft Auto V`…) or leave them blank for anything. Each streamer has a **sensitivity** slider, an on/off toggle, **Remove**, and **Clip now**, which clips the last minute on demand. **Set cam box** shows a live frame where you drag a box around the webcam, which turns on the cam-on-top layout.
- **Clips**: preview every clip and see its scores, the critic's history and errors. **🗓 Schedule** (on Ready clips and Drafts) opens a menu: **Best time** lets the app pick the next good slot, **in 15 min–24 hr** or any number of minutes/hours/days counts from when you tap it, or pick an exact date and time. If YouTube's upload limit sends the clip to Drafts, your chosen time is remembered and used when it uploads (or the next good slot if that time has passed). **Post now** publishes right away, and you can also Reject, Retry or Download (for TikTok/IG). **Process a video file** runs the whole pipeline on a VOD you upload, which is handy for testing.
- **Calendar**: a week view of everything with a go-live time. It shows scheduled Shorts with their time (ET), what went live with its views, and drafts waiting with a time you chose. Use ◀ ▶ to move between weeks.
- **Rules**: the house rules both AI steps follow. Learned rules show up here, and you can toggle or add your own. Source scoring shows which streamers earn their place.
- **Timing**: if cuts start too late or end too early, raise **Extra time before/after each cut** in Settings (0.5 s and 1 s by default). To fix a single clip, use **✂ Adjust timing** on its card. It opens a timeline of the whole recording with a preview, a filmstrip and a loudness bar (loud parts such as fights show in orange and red). Drag the yellow in/out brackets, tap the strip to look around, use **Set IN / Set OUT** at the playhead (or the I / O keys on a computer), fine-tune by ±0.1–0.5 s, **▶ Play cut**, then re-render. To cut a piece out of the middle, **✂ Split here** at each end of it, put the playhead in it and tap **🗑 Remove this part**. Removed parts show red stripes, Play cut skips them, and the captions re-sync to the new timing. **⨯ Remove split** (with the playhead on a split) joins the parts again. The cuts are kept for the TikTok version and when you edit captions. Re-rendering reuses the saved transcript, so it uses no AI credits.
- **Captions**: **✏️ Edit captions** on a clip card lists each on-screen caption line and the hook. Fix spelling, clear a line to drop it, then **Save & re-render**. The timing stays the same and it uses no AI credits. With **Remember word fixes** on, single-word spelling fixes (for example a streamer's name) are applied to every future clip. Remembered fixes show in the panel, and × forgets one.
- **Dead air**: new clips have quiet pauses (0.7–3.5 s with nobody talking *and* no loud game audio) cut out automatically, with no AI credits. Gunfights, crashes and the beat before the punchline are never cut. Every cut shows as a removed part on the timeline, where you can put it back. Settings → "Cut dead air automatically".
- **Clean edges**: a cut never starts or ends partway through a word. The padding never reaches into the neighbouring sentence, and the critic's re-cuts are snapped to speech and can trim at most 1 s off the start or end, so the setup survives.
- **Timing learns from you**: each re-cut records how far you moved the start and end, and each clip you schedule as-is counts as "timing was right". After 3 adjustments, new clips are shifted by your typical correction: per streamer when there's enough data for them, otherwise across all streamers, capped at ±4 s. It's plain statistics with no AI credits. See it and reset it on the Rules tab, or turn it off in Settings.
- **Settings**: spike thresholds, keywords, clip length, minimum score, auto-publish (off by default, so you sign off on every clip), and upload spacing.
- Drop `.mp3`/`.wav` sound effects into `assets/sfx/` and one gets mixed in at the punchline.

## TikTok

StreamClipper sends clips to your **TikTok inbox**. TikTok notifies you, you open the draft, add a sound and caption (**Copy TikTok caption** on the clip card fills it in), and post. TikTok's rules for apps:
- Posting directly to your profile from an unaudited app forces private posts on a private account, and the audit is for apps with a wide audience. That's why StreamClipper uses the inbox.
- Content shared through their API can't carry watermarks or promotional branding, so the TikTok version is rendered **without** the watermark and end card.

Setup:
1. At developers.tiktok.com, create an app and add **Login Kit** and **Content Posting API**, with the `video.upload` scope.
2. In the Login Kit settings, add the redirect URI `http://127.0.0.1:8723/callback/`.
3. While the app is in sandbox, add your TikTok account as a target user. TikTok has to approve the app before it works for anyone else.
4. Put `TIKTOK_CLIENT_KEY` and `TIKTOK_CLIENT_SECRET` in `.env`, then run `.venv/bin/python mac/tiktok_auth.py` and `./mac/install.sh`.

Clips then go to TikTok automatically whenever they go to YouTube (Settings → "Send to TikTok with YouTube"), or one at a time with **📱 Send to TikTok** on a clip card.

## Using it from your phone

```bash
./mac/install.sh --phone
```

This makes the dashboard reachable from devices on the same Wi-Fi, behind a password. If `.env` has no `DASHBOARD_PASSWORD`, the installer creates one and prints it once. When the browser asks you to log in, enter anything as the username and that password. The installer also prints the address to open, for example `http://Adams-Mac-Studio.local:8000`. On iPhone, use Share → Add to Home Screen to get an app-like icon. Run `./mac/install.sh --local` to turn phone access off again.

To reach it when you're away from home, install [Tailscale](https://tailscale.com) (free) on the Mac and your phone, then open `http://<mac-name>:8000` from the phone. Don't forward the port on your router: the dashboard has a password, but no HTTPS.

## Running it on the computer you also use

Watching chat and recording are light, because the stream is copied to disk without re-encoding. Editing (Whisper + ffmpeg) is the heavy part. The bar under the header has three modes:

- **Running**: everything on, subject to the editing hours below.
- **Pause editing**: keeps watching and recording, so moments still get caught. They wait in the **queued** list and are edited when you resume. This is the mode to use while you game or work.
- **Pause everything**: stops watching and recording as well. Moments that happen during this time are missed.

On the **Schedule** tab (the **⏰ Schedule** button in the bar opens it), times are in Eastern Time with AM/PM, and you can change the time zone:
- **Pause everything** ranges (e.g. 11 PM–7 AM) work like pressing Pause everything at those times every day. Nothing is watched or recorded during them. An edit that's already running is allowed to finish.
- A 24-hour timeline shows when it's paused, editing, or only recording.
- **Editing hours** (also on the Schedule tab) limits heavy work to your off-times automatically.
- **Low CPU priority** (on by default) runs ffmpeg at idle priority and leaves half the cores free for Whisper, so your own apps win if you sit down mid-edit.

Queued moments survive restarts, and edits cut off by a reboot are queued again. Each queued moment is a raw recording of about 50–150 MB until it's edited.

## Keeping AI costs down

The right side of the run bar shows AI spend: today, this month, and the average per clip. Hover it to see the split by step. Each clip card shows its own cost. Costs are calculated from the token counts Claude returns.

- **Quick AI check first** (on by default): a text-only, low-effort look at the transcript and chat with no frames. It drops spikes with nothing in them (raid or sub alerts, emote spam) for a fraction of a cent before the full review. Force through skips it.
- **Frames** for the moment finder (6) and the critic (5): fewer frames cost less.
- **Max re-edit attempts** (2): one re-cut at most. Use Force through for clips you like anyway.
- To get fewer spikes in the first place, raise **Spike multiplier** or lower a streamer's sensitivity.

## Limits to know about

- Spike detection from chat is Twitch-only. Kick and YouTube channels can be recorded and clipped with **Clip now**.
- Instagram Reels and TikTok posting need approved developer apps from Meta/TikTok, so those clips are download-only for now.
- The YouTube API can post a comment but cannot pin it. Pin it in Studio.
- Only post clips from streamers whose rules allow it, and check each platform's reuse policies. Many large streamers are fine with clip channels, but not all are.
