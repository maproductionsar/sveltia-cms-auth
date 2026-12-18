"""Orchestrates one clip: capture -> transcribe -> find moment -> edit -> quality gate -> critic loop -> ready/publish."""

import asyncio
import json
import shutil
import time
from pathlib import Path

from . import critic, db, deadair, editor, moments, publisher, schedule, timing
from .config import CLIPS_DIR, has_youtube
from .notify import slack


class Pipeline:
    def __init__(self) -> None:
        self.monitor = None  # set by main
        self.active: set[int] = set()  # clip ids being edited right now

    def _new_clip(self, streamer: dict, info: dict) -> int:
        return db.ex(
            "INSERT INTO clips(streamer_id, channel, status, stage, detected_at, category, trigger, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (streamer["id"], streamer["channel"], "recording", "waiting for the aftermath", info["ts"],
             info.get("category"), json.dumps(info), time.time()))

    # ---------- entry points ----------

    async def on_spike(self, streamer: dict, state, info: dict) -> None:
        cid = self._new_clip(streamer, info)
        rec = self.monitor.recorders.get(streamer["channel"]) if self.monitor else None
        if not rec or not rec.running:
            db.update_clip(cid, status="failed", stage=None, error="recorder was not running for this streamer")
            return
        cfg = db.get_settings()
        before = min(float(cfg["buffer_minutes"]) * 60 - 10, 75)
        try:
            src, offset = await rec.capture(info["ts"], before, float(cfg["post_spike_sec"]),
                                            CLIPS_DIR / str(cid) / "source.mp4")
        except Exception as exc:  # noqa: BLE001
            db.update_clip(cid, status="failed", stage=None, error=f"capture failed: {exc}")
            db.log(f"clip #{cid}: capture failed: {exc}", "error", streamer["channel"])
            return
        db.update_clip(cid, source_path=str(src))
        await self.process(cid, offset)

    async def clip_now(self, streamer: dict) -> int:
        st = self.monitor.state(streamer["channel"])
        now = time.time()
        info = {"ts": now, "manual": True, "chat": st.sample(now - 20), "category": st.category,
                "title": st.title, "ratio": None}
        cid = self._new_clip(streamer, info)
        rec = self.monitor.recorders.get(streamer["channel"])
        if not rec or not rec.running:
            why = "everything is paused" if not schedule.watching_allowed() else "is the streamer live?"
            db.update_clip(cid, status="failed", error=f"recorder is not running ({why})")
            return cid

        async def run() -> None:
            try:
                src, offset = await rec.capture(now, 60, 3, CLIPS_DIR / str(cid) / "source.mp4")
            except Exception as exc:  # noqa: BLE001
                db.update_clip(cid, status="failed", error=f"capture failed: {exc}")
                return
            db.update_clip(cid, source_path=str(src))
            await self.process(cid, offset)

        asyncio.create_task(run())
        return cid

    async def from_twitch_clip(self, streamer: dict, tclip: dict, category: str | None) -> int:
        """Download a popular Twitch clip and run it through the pipeline."""
        from datetime import datetime

        created = datetime.fromisoformat(tclip["created_at"].replace("Z", "+00:00")).timestamp()
        info = {"ts": created, "source": "twitch_clip", "twitch_clip_id": tclip["id"], "clip_url": tclip.get("url"),
                "clip_title": tclip.get("title"), "views": tclip.get("view_count"), "clipped_by": tclip.get("creator_name"),
                "chat": [], "category": category, "ratio": None}
        cid = self._new_clip(streamer, info)
        db.update_clip(cid, stage="downloading the Twitch clip")
        dest = CLIPS_DIR / str(cid) / "source.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            "streamlink", "--loglevel", "error", "--force", "-o", str(dest), tclip["url"], "best",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _out, err = await proc.communicate()
        if proc.returncode != 0 or not dest.exists():
            db.update_clip(cid, status="failed", stage=None,
                           error=f"couldn't download the Twitch clip: {err.decode(errors='ignore')[-300:]}")
            return cid
        db.update_clip(cid, source_path=str(dest))
        dur = moments.probe_duration(dest)
        db.log(f"clip #{cid} from a Twitch clip with {tclip.get('view_count')} views: {tclip.get('title')!r}",
               channel=streamer["channel"])
        await self.process(cid, min(dur, 45.0))  # the whole Twitch clip (<=60s) falls inside the review window
        return cid

    async def from_file(self, streamer: dict, path: Path) -> int:
        dur = moments.probe_duration(path)
        info = {"ts": time.time(), "manual": True, "upload": True, "chat": [], "category": None, "ratio": None}
        cid = self._new_clip(streamer, info)
        dest = CLIPS_DIR / str(cid) / ("source" + path.suffix)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), dest)
        db.update_clip(cid, source_path=str(dest))
        await self.process(cid, dur * 0.6)
        return cid

    async def process(self, cid: int, spike_offset: float) -> None:
        """Queue a captured clip for editing. The worker picks it up when editing is allowed."""
        clip = db.get_clip(cid)
        allowed, reason = schedule.editing_state()
        db.update_clip(cid, status="queued", stage="waiting for a free slot" if allowed else reason,
                       trigger={**(clip.get("trigger") or {}), "offset": spike_offset})

    async def worker(self) -> None:
        """Starts queued edits whenever pause mode + editing hours allow, oldest first."""
        while True:
            try:
                cfg = db.get_settings()
                allowed, reason = schedule.editing_state(cfg)
                waiting = db.q("SELECT id, stage FROM clips WHERE status='queued' ORDER BY detected_at")
                waiting = [c for c in waiting if c["id"] not in self.active]
                if not allowed:
                    for c in waiting:
                        if c["stage"] != reason:
                            db.update_clip(c["id"], stage=reason)
                else:
                    free = max(1, int(cfg["max_parallel_jobs"])) - len(self.active)
                    for c in waiting[:max(0, free)]:
                        self.active.add(c["id"])
                        asyncio.create_task(self._run(c["id"]))
            except Exception as exc:  # noqa: BLE001
                db.log(f"queue worker error: {exc!r}", "error")
            await asyncio.sleep(5)

    async def _run(self, cid: int) -> None:
        try:
            clip = db.get_clip(cid)
            offset = float((clip.get("trigger") or {}).get("offset") or 0)
            db.update_clip(cid, status="processing", stage="starting")
            try:
                await asyncio.to_thread(self._process_sync, cid, offset)
            except Exception as exc:  # noqa: BLE001
                db.update_clip(cid, status="failed", stage=None, error=str(exc)[:2000])
                db.log(f"clip #{cid} failed: {exc}", "error")
                return
            clip = db.get_clip(cid)
            if clip["status"] == "ready":
                await slack(f":clapper: Clip #{cid} ready from *{clip['channel']}*: {clip['title']} "
                            f"(score {clip['scores'].get('overall') if clip['scores'] else '?'}/10)")
                if db.setting("auto_publish") and has_youtube():
                    try:
                        await self.publish(cid)
                    except Exception:  # noqa: BLE001 - already logged; clip stays in Ready
                        pass
        finally:
            self.active.discard(cid)

    # ---------- the actual work (runs in a thread) ----------

    def _process_sync(self, cid: int, spike_offset: float) -> None:
        clip = db.get_clip(cid)
        streamer = db.get_streamer(clip["streamer_id"]) or {"channel": clip["channel"], "platform": "twitch",
                                                           "cam": None, "display_name": None}
        cfg = db.get_settings()
        offsets = timing.offsets_for(clip["channel"])
        cfg["_timing_offsets"] = offsets
        if offsets != (0.0, 0.0):
            db.log(f"clip #{cid}: applying learned timing (start {offsets[0]:+.1f}s, end {offsets[1]:+.1f}s)",
                   channel=clip["channel"])
        src = Path(clip["source_path"])
        force = bool((clip.get("trigger") or {}).get("force"))  # you pressed "Force through"

        db.update_clip(cid, stage="transcribing")
        tr = moments.transcribe(src)
        db.update_clip(cid, transcript=tr)

        loud = moments.loudness_per_sec(src)  # used by the pre-score, the AI's action timeline and dead-air removal
        mode = str(cfg.get("prescore_mode", "watch"))
        if mode != "off":
            from . import prescore

            try:
                ps = prescore.compute(clip.get("trigger") or {}, tr, loud, spike_offset)
                db.update_clip(cid, trigger={**(clip.get("trigger") or {}), "prescore": ps})
                clip = db.get_clip(cid)
                floor = float(cfg.get("prescore_min", 3.0))
                if mode == "filter" and not force and ps["score"] < floor:
                    db.update_clip(cid, status="rejected", stage=None,
                                   error=f"pre-score {ps['score']:g} below your {floor:g} minimum - skipped before "
                                         f"any AI ({', '.join(ps['why']) or 'weak chat, quiet audio'})")
                    db.log(f"clip #{cid} skipped by the pre-score ({ps['score']:g})", channel=clip["channel"])
                    return
            except Exception as exc:  # noqa: BLE001 - the pre-score must never block a clip
                db.log(f"clip #{cid}: pre-score failed ({exc!r:.120})", "warn", clip["channel"])

        from_twitch = (clip.get("trigger") or {}).get("source") == "twitch_clip"
        if cfg["ai_quick_check"] and not force and not from_twitch:  # viewers already vouched for Twitch clips
            db.update_clip(cid, stage="quick check")
            q = moments.quick_check(tr, clip["trigger"] or {}, streamer, spike_offset, clip_id=cid)
            if not q.worth_a_look:
                db.update_clip(cid, status="rejected", stage=None, error=f"quick check: {q.reason}")
                db.log(f"clip #{cid} skipped by the quick check: {q.reason}", channel=clip["channel"])
                return

        db.update_clip(cid, stage="finding the moment")
        m = moments.find_moment(src, tr, clip["trigger"] or {}, streamer, spike_offset, cfg, clip_id=cid)
        if not m.worth_clipping and force:
            db.log(f"clip #{cid}: Claude wasn't sold ({m.reason}) but you forced it through", channel=clip["channel"])
        elif not m.worth_clipping:
            db.update_clip(cid, status="rejected", stage=None, error=f"not clip-worthy: {m.reason}",
                           start=m.start, end=m.end, title=m.title)
            db.log(f"clip #{cid} skipped: {m.reason}", channel=clip["channel"])
            return
        floor = float(cfg["min_predicted_score"])
        if not force and floor > 0 and m.predicted_score < floor:
            # weak moment: skip the heavy part (editing + critic) - saves CPU time and AI credits
            db.update_clip(cid, status="rejected", stage=None, start=m.start, end=m.end, title=m.title,
                           alt_title=m.alt_title, hook=m.hook_text, description=m.description, comment=m.comment,
                           scores={"overall": m.predicted_score, "predicted": True,
                                   "summary": f"Predicted before editing: {m.reason}"},
                           error=f"predicted {m.predicted_score:g}/10 - below your {floor:g} minimum, so it wasn't edited")
            db.log(f"clip #{cid} not edited: predicted {m.predicted_score:g}/10 (minimum {floor:g})",
                   channel=clip["channel"])
            return
        start, end, title = m.start, m.end, m.title
        duration = moments.probe_duration(src)
        db.update_clip(cid, trigger={**(clip.get("trigger") or {}), "punch_at": m.punchline_at,
                                     "emphasis": m.emphasis_words[:8]})
        history = []
        for attempt in range(1, int(cfg["max_attempts"]) + 1):
            db.update_clip(cid, stage=f"editing (attempt {attempt})", start=start, end=end, title=title,
                           hook=m.hook_text, description=m.description, attempts=attempt,
                           alt_title=m.alt_title, comment=m.comment)
            out = CLIPS_DIR / str(cid) / f"short_v{attempt}.mp4"
            keep = deadair.plan(tr["words"], start, end, loud, m.punchline_at, cfg)
            length = self.render_cut({**db.get_clip(cid), "transcript": tr}, out, start, end, keep)
            db.update_clip(cid, cuts=keep)
            if keep:
                db.log(f"clip #{cid}: removed {len(keep) - 1} quiet pause(s), {end - start - length:.1f}s "
                       f"(see them on the timeline)", channel=clip["channel"])
            timing.remember_cut(cid, start, end, offsets)

            db.update_clip(cid, stage=f"quality gate (attempt {attempt})")
            issues = critic.quality_gate(out, length + editor.end_card_seconds(), length)
            hard = [i for i in issues if "silence" not in i]
            if force:
                # still score it so you can see the numbers, but don't let the score or the gate block it
                try:
                    c = critic.score(out, {**clip, "title": title, "hook": m.hook_text},
                                     moments.transcript_text(tr, start, end), length,
                                     streamer.get("display_name") or streamer["channel"], int(cfg["critic_frames"]))
                    scores = c.model_dump()
                except Exception as exc:  # noqa: BLE001
                    scores = None
                    db.log(f"clip #{cid}: critic failed ({exc!r}); forced through without a score", "warn")
                history.append({"attempt": attempt, "forced": True, "score": scores and scores["overall"],
                                "quality_gate": issues})
                db.update_clip(cid, status="ready", stage=None, output_path=str(out), made_at=time.time(), scores=scores,
                               fixes=history, error=("forced through; quality gate: " + "; ".join(hard)) if hard else None)
                db.log(f"clip #{cid} forced through to Ready", channel=clip["channel"])
                return
            if hard:
                history.append({"attempt": attempt, "quality_gate": issues})
                db.update_clip(cid, fixes=history)
                continue

            db.update_clip(cid, stage=f"virality critic (attempt {attempt})")
            text = moments.transcript_text(tr, start, end)
            c = critic.score(out, {**clip, "title": title, "hook": m.hook_text}, text, length,
                             streamer.get("display_name") or streamer["channel"], int(cfg["critic_frames"]))
            history.append({"attempt": attempt, "score": c.overall, "summary": c.summary, "fixes": c.fixes,
                            "quality_gate": issues})
            db.update_clip(cid, output_path=str(out), made_at=time.time(), scores=c.model_dump(), fixes=history)
            if c.overall >= float(cfg["min_score"]):
                db.update_clip(cid, status="ready", stage=None, title=c.better_title or title)
                db.log(f"clip #{cid} passed ({c.overall}/10): {c.better_title or title}", channel=clip["channel"])
                return
            if c.overall < float(cfg["min_score"]) - float(cfg["reedit_within"]):
                db.log(f"clip #{cid}: scored {c.overall}/10 - too far below {cfg['min_score']:g} to be worth a re-cut",
                       channel=clip["channel"])
                break  # hopeless: don't spend another render + critic call on it
            if not (c.start_shift or c.end_shift or c.better_title):
                break  # critic has no actionable fix - no point re-cutting
            # trims are capped: the critic likes to cut the opening, but you keep having to put setup back
            start = max(0.0, start + min(c.start_shift, 1.0))
            end = min(duration, max(start + cfg["min_clip_sec"], end + max(c.end_shift, -1.0)))
            start, end = moments.snap_to_speech(start, end, tr, cfg["min_clip_sec"], cfg["max_clip_sec"], duration)
            start, end = moments.tidy_cut(start, end, tr["words"], duration)
            title = c.better_title or title
        db.update_clip(cid, status="rejected", stage=None, error="below the score threshold after all attempts")
        db.log(f"clip #{cid} rejected by critic", channel=clip["channel"])

    def render_cut(self, clip: dict, out: Path, start: float, end: float, keep: list | None,
                   branded: bool = True) -> float:
        """Render the clip from its recording. `keep` = the parts to keep (in recording time) when you've cut
        pieces out of the middle; captions and the punchline zoom move to match. Returns the clip length."""
        streamer = db.get_streamer(clip["streamer_id"]) or {"cam": None}
        src = Path(clip["source_path"])
        tr = clip.get("transcript") if isinstance(clip.get("transcript"), dict) else {"segments": [], "words": []}
        trig = clip.get("trigger") or {}
        punch, words = trig.get("punch_at"), tr.get("words", [])
        if keep and len(keep) > 1:
            joined = editor.join_parts(src, keep, out.parent / "joined.mp4")
            total = round(sum(b - a for a, b in keep), 3)
            editor.render(joined, out, 0.0, total, streamer.get("cam"), editor.remap_words(words, keep),
                          editor.remap_time(punch, keep), clip.get("hook") or "", branded=branded,
                          emphasis=trig.get("emphasis"))
            from .safety import remove

            remove(joined)
            return total
        if punch is not None and not (start <= punch <= end):
            punch = None
        editor.render(src, out, start, end, streamer.get("cam"), words, punch, clip.get("hook") or "",
                      branded=branded, emphasis=trig.get("emphasis"))
        return end - start

    def recut_sync(self, cid: int, start: float, end: float, keep: list | None | str = "saved") -> None:
        """Re-render with cut points you chose. Reuses the saved transcript: no AI calls, no credits.
        keep="saved" keeps any parts you cut out earlier (e.g. when only the captions changed)."""
        clip = db.get_clip(cid)
        if keep == "saved":
            keep = clip.get("cuts") or None
            if keep and (abs(keep[0][0] - start) > 0.05 or abs(keep[-1][1] - end) > 0.05):
                keep = None  # in/out changed since the cuts were made
        out = CLIPS_DIR / str(cid) / f"short_cut{int(time.time())}.mp4"
        length = self.render_cut(clip, out, start, end, keep)
        issues = [i for i in critic.quality_gate(out, length + editor.end_card_seconds(), length)
                  if "silence" not in i]
        db.update_clip(cid, status="ready", stage=None, output_path=str(out), made_at=time.time(), start=start,
                       end=end, cuts=keep if keep and len(keep) > 1 else None,
                       error=("re-cut; quality gate: " + "; ".join(issues)) if issues else None)
        parts = f", {len(keep)} parts" if keep and len(keep) > 1 else ""
        db.log(f"clip #{cid} re-cut by you to {start:.1f}-{end:.1f}s ({length:.1f}s{parts})", channel=clip["channel"])

    # ---------- TikTok ----------

    def send_to_tiktok_sync(self, cid: int) -> str:
        """Render a clean (unbranded) version and send it to the TikTok inbox. Returns the publish_id."""
        from . import tiktok

        clip = db.get_clip(cid)
        src = Path(clip["source_path"]) if clip.get("source_path") else None
        out = CLIPS_DIR / str(cid) / "tiktok.mp4"
        db.update_clip(cid, tiktok_status="rendering")
        if src and src.exists() and clip.get("end"):
            self.render_cut(clip, out, float(clip["start"] or 0), float(clip["end"]), clip.get("cuts"), branded=False)
            video = out
        elif clip.get("output_path") and Path(clip["output_path"]).exists():
            video = Path(clip["output_path"])  # recording already cleaned up: send the branded version
            db.log(f"clip #{cid}: original recording is gone, sending the branded version to TikTok", "warn")
        else:
            raise RuntimeError("no video left for this clip")
        db.update_clip(cid, tiktok_status="uploading")
        publish_id = tiktok.upload_to_inbox(video)
        db.update_clip(cid, tiktok_publish_id=publish_id, tiktok_status="PROCESSING_UPLOAD", tiktok_at=time.time())
        for _ in range(12):  # TikTok usually hands it to the inbox within a minute or two
            time.sleep(10)
            st = tiktok.status(publish_id)
            if st.get("status"):
                db.update_clip(cid, tiktok_status=st["status"])
            if st.get("status") in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE", "FAILED"):
                if st.get("status") == "FAILED":
                    db.update_clip(cid, tiktok_status=f"FAILED: {st.get('fail_reason', '')}")
                break
        db.log(f"clip #{cid} sent to your TikTok inbox - open TikTok to post it", channel=clip["channel"])
        return publish_id

    async def send_to_tiktok(self, cid: int) -> None:
        from . import tiktok

        try:
            await asyncio.to_thread(self.send_to_tiktok_sync, cid)
        except Exception as exc:  # noqa: BLE001
            db.update_clip(cid, tiktok_status=f"FAILED: {str(exc)[:300]}")
            db.log(f"clip #{cid}: TikTok send failed: {exc}", "error")
            await slack(f":warning: Clip #{cid} couldn't be sent to TikTok: {str(exc)[:200]}")
            return
        clip = db.get_clip(cid)
        if str(clip.get("tiktok_status") or "").startswith("FAILED"):
            await slack(f":warning: TikTok rejected clip #{cid}: {clip['tiktok_status']}")
            return
        # two messages: a heads-up, then the caption on its own so long-press -> Copy Text copies just the caption
        await slack(f":movie_camera: Clip #{cid} \"{clip.get('title') or ''}\" is in your TikTok inbox. "
                    "Caption below - long-press it, Copy Text, then paste it in TikTok:")
        await slack(tiktok.caption(clip), raw=True)

    # ---------- publishing ----------

    async def publish(self, cid: int, now: bool = False, at: float | None = None) -> None:
        clip = db.get_clip(cid)
        if not clip or not clip.get("output_path"):
            raise RuntimeError("clip has no rendered video")
        # at = a time you chose (YouTube needs it a few minutes ahead); otherwise the next smart slot
        publish_at = None if now else (max(at, time.time() + 300) if at else publisher.next_slot())
        db.update_clip(cid, stage="uploading")
        try:
            vid = await asyncio.to_thread(publisher.upload_youtube, clip, publish_at)
        except Exception as exc:  # noqa: BLE001
            db.update_clip(cid, stage=None, error=f"upload failed: {exc}")
            db.log(f"clip #{cid} upload failed: {exc}", "error", clip["channel"])
            raise
        db.update_clip(cid, status="scheduled" if publish_at else "published", stage=None, error=None, youtube_id=vid,
                       publish_at=publish_at or time.time(), published_at=None if publish_at else time.time())
        when = time.strftime("%a %-I:%M %p", time.localtime(publish_at)) if publish_at else "now"
        db.log(f"clip #{cid} uploaded to YouTube ({vid}), goes live {when}", channel=clip["channel"])
        await slack(f":rocket: Clip #{cid} *{clip['title']}* uploaded - live {when}: https://youtube.com/shorts/{vid}")
        if db.setting("auto_cover"):
            from . import covers

            asyncio.create_task(covers.apply(cid))  # waits for YouTube's processing, then sets the cover
        from .config import has_tiktok

        if has_tiktok() and db.setting("tiktok_with_youtube") and not clip.get("tiktok_publish_id"):
            from . import tiktok

            if time.time() < tiktok.blocked_until():  # TikTok inbox full: skip auto-sends for a while
                db.log(f"clip #{cid}: not sent to TikTok - your TikTok inbox is full (post or delete the drafts there)",
                       "warn", clip["channel"])
            elif tiktok.configured():
                asyncio.create_task(self.send_to_tiktok(cid))
