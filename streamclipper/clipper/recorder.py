"""Rolling-buffer recorder: keeps the last N minutes of each live stream on disk as short .ts segments.

streamlink -> stdout -> ffmpeg segment muxer (wall-clock named files). When the monitor sees a chat
spike we stitch the segments around that moment into one source file.
"""

import asyncio
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import db
from .config import BUFFER_DIR

SEGMENT_SEC = 4
TS_FMT = "%Y%m%d-%H%M%S"


def _seg_start(path: Path) -> float:
    return datetime.strptime(path.stem, TS_FMT).timestamp()


def _seg_duration(path: Path) -> float:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=15).stdout.strip()
        return float(out) if out and out != "N/A" else float(SEGMENT_SEC)
    except (ValueError, subprocess.SubprocessError):
        return float(SEGMENT_SEC)


def _video_offset(segs: list[tuple[float, Path]], around_ts: float) -> float:
    """Where `around_ts` (wall clock) lands in the stitched video. Segments are named by wall clock, but
    Twitch ad breaks (skipped by streamlink) and stalls leave gaps, so wall-clock distance overstates video
    time - which used to put the moment past the end of the recording."""
    pos = 0.0
    for start, path in segs:
        dur = _seg_duration(path)
        if around_ts < start:  # moment fell in a gap: use where the video resumes
            return pos
        if around_ts < start + dur:
            return pos + (around_ts - start)
        pos += dur
    return max(0.0, pos - 1.0)


class Recorder:
    def __init__(self, channel: str, platform: str = "twitch"):
        self.channel = channel
        self.platform = platform
        self.dir = BUFFER_DIR / channel
        from .safety import is_deletable

        if not is_deletable(self.dir):
            raise ValueError(f"unsafe channel name for a recording folder: {channel!r}")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.procs: list[subprocess.Popen] = []
        self.next_attempt = 0.0
        self.failures = 0

    @property
    def url(self) -> str:
        if self.platform == "kick":
            return f"https://kick.com/{self.channel}"
        if self.platform == "youtube":
            return f"https://www.youtube.com/@{self.channel}/live"
        return f"https://twitch.tv/{self.channel}"

    @property
    def running(self) -> bool:
        return bool(self.procs) and all(p.poll() is None for p in self.procs)

    def start(self) -> None:
        if self.running or time.time() < self.next_attempt:
            return
        self.stop()
        if not shutil.which("streamlink"):
            db.log("streamlink is not installed - cannot record (pip install streamlink)", "error", self.channel)
            self.next_attempt = time.time() + 600
            return
        sl = subprocess.Popen(
            ["streamlink", "--stdout", "--twitch-disable-ads", "--loglevel", "error", self.url, "720p60,720p,best"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        ff = subprocess.Popen(
            # -re: take the stream in at real-time pace. Twitch delivers video in ~6s bursts; without it two
            # chunks could start in the same second and, named by the second, the second overwrote the
            # first - a third of every stream was lost and clips jumped in the middle.
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-i", "pipe:0", "-map", "0:v:0", "-map", "0:a:0?",
             "-c", "copy", "-f", "segment", "-segment_time", str(SEGMENT_SEC), "-reset_timestamps", "1",
             "-strftime", "1", str(self.dir / f"{TS_FMT}.ts")],
            stdin=sl.stdout, stderr=subprocess.DEVNULL,
        )
        sl.stdout.close()  # let ffmpeg own the pipe
        self.procs = [sl, ff]
        db.log("recorder started", channel=self.channel)

    def stop(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.procs = []

    def check(self) -> None:
        """Called periodically: notice crashes (usually 'stream offline') and back off."""
        if self.procs and not self.running:
            self.stop()
            self.failures += 1
            self.next_attempt = time.time() + min(60 * self.failures, 300)
        elif self.running:
            self.failures = 0

    def prune(self, keep_minutes: float) -> None:
        cutoff = time.time() - keep_minutes * 60 - SEGMENT_SEC
        from .safety import remove

        for seg in self.dir.glob("*.ts"):
            try:
                if _seg_start(seg) < cutoff:
                    remove(seg)
            except ValueError:
                remove(seg)

    def keeping_up(self) -> bool:
        """Chunks hold SEGMENT_SEC of video each; if they're written further apart than that, the recorder is
        falling behind the live stream and Twitch's pieces expire before they're saved (jumps in clips)."""
        segs = self.segments()[-13:-1]  # the newest one may still be open
        if len(segs) < 6 or time.time() - segs[-1][0] > 30:
            return True  # not enough recent data to judge
        gaps = sorted(b[0] - a[0] for a, b in zip(segs, segs[1:]))
        return gaps[len(gaps) // 2] <= SEGMENT_SEC * 1.25

    def segments(self) -> list[tuple[float, Path]]:
        out = []
        for seg in self.dir.glob("*.ts"):
            try:
                out.append((_seg_start(seg), seg))
            except ValueError:
                continue
        return sorted(out)

    async def capture(self, around_ts: float, before: float, after: float, dest: Path) -> tuple[Path, float]:
        """Wait until `after` seconds past the moment, then stitch the buffer into dest.

        Returns (path, offset_of_moment_in_file)."""
        wait = around_ts + after + SEGMENT_SEC - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        segs = [(t, p) for t, p in self.segments() if around_ts - before - SEGMENT_SEC <= t <= around_ts + after]
        # the newest segment may still be being written; drop it if it's open
        if segs and time.time() - segs[-1][0] < SEGMENT_SEC + 1:
            segs = segs[:-1]
        if not segs:
            raise RuntimeError("no buffered video around that moment (was the recorder running?)")
        dest.parent.mkdir(parents=True, exist_ok=True)
        concat = dest.with_suffix(".txt")
        concat.write_text("".join(f"file '{p.resolve()}'\n" for _, p in segs))
        await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
             "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(dest)],
            check=True,
        )
        concat.unlink(missing_ok=True)
        return dest, await asyncio.to_thread(_video_offset, segs, around_ts)
