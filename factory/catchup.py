"""Catch-up mode: when nobody is live, clip the parts of each streamer's latest stream we haven't done yet."""
import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import DATA, INCOMING, ROOT, Channel, Settings
from .log import log

STATE = DATA / "catchup.json"
SECTION_MIN = 30          # minutes of stream per catch-up job
MAX_AGE_HOURS = 48        # only streams from the last two days count as fresh


def _ytdlp() -> str:
    return shutil.which("yt-dlp") or str(ROOT / ".venv" / "bin" / "yt-dlp")


def _load() -> dict:
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {}


def _save(state: dict) -> None:
    STATE.write_text(json.dumps(state, indent=1))


def mark_live(channel: str) -> None:
    """Called when we record a channel live, so catch-up doesn't clip the same stream twice."""
    state = _load()
    state.setdefault(channel, {})["last_live"] = time.time()
    _save(state)


def _latest_vod(channel: Channel) -> dict | None:
    if "twitch.tv/" not in channel.url:
        return None
    login = channel.url.rstrip("/").split("/")[-1]
    res = subprocess.run(
        [_ytdlp(), "-I", "1", "--skip-download", "--print", "%(id)s|%(timestamp)s|%(duration)s|%(title)s",
         f"https://www.twitch.tv/{login}/videos?filter=archives&sort=time"],
        capture_output=True, text=True, timeout=180,
    )
    line = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""
    parts = line.split("|", 3)
    if len(parts) < 3:
        return None
    try:
        return {"id": parts[0].lstrip("v"), "ts": float(parts[1]), "duration": float(parts[2]),
                "title": parts[3] if len(parts) > 3 else ""}
    except ValueError:
        return None


def _hms(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def next_job(channel: Channel, settings: Settings, daily_cap_hours: float) -> Path | None:
    """Downloads the next unclipped 30 minutes of the channel's latest stream. Returns the file or None."""
    state = _load()
    ch = state.setdefault(channel.name, {})
    today = datetime.now().strftime("%Y-%m-%d")
    if ch.get("day") != today:
        ch["day"], ch["done_today"] = today, 0.0
    if ch["done_today"] >= daily_cap_hours * 3600:
        return None
    if time.time() - ch.get("last_live", 0) < 12 * 3600:
        return None  # we recorded this streamer live recently: that stream is already being clipped
    vod = _latest_vod(channel)
    if not vod or time.time() - (vod["ts"] + vod["duration"]) > MAX_AGE_HOURS * 3600:
        return None
    done = state.setdefault("vods", {}).get(vod["id"], 0.0)
    if done >= vod["duration"] - 120:
        return None
    start, end = done, min(done + SECTION_MIN * 60, vod["duration"])
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = INCOMING / f"{channel.name}__catchup{vod['id']}-{stamp}.mp4"
    log.info("[%s] Catch-up: clipping %s-%s of '%s'", channel.name, _hms(start), _hms(end), vod["title"][:60])
    res = subprocess.run(
        [_ytdlp(), "-q", "-f", "bv*[height<=1080]+ba/b", "--merge-output-format", "mp4",
         "--download-sections", f"*{_hms(start)}-{_hms(end)}", "-o", str(out),
         f"https://www.twitch.tv/videos/{vod['id']}"],
        capture_output=True, text=True, timeout=3600,
    )
    state["vods"][vod["id"]] = end
    ch["done_today"] += end - start
    _save(state)
    if res.returncode != 0 or not out.exists():
        log.warning("[%s] Catch-up download failed: %s", channel.name, res.stderr.strip()[-200:])
        return None
    return out
