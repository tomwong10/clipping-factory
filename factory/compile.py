"""Weekly compilations: each streamer's best clips of the week stitched into one video (under 60 seconds)."""
import json
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import publish, telegram
from .config import DATA, READY, Settings
from .log import log

NAMES = {"kaicenat": "Kai Cenat", "lacy": "Lacy", "jasontheween": "Jason"}
STATE = DATA / "compilations.json"
MAX_SECONDS = 58


def _week() -> str:
    return datetime.now().strftime("%G-W%V")


def due(now: datetime | None = None) -> bool:
    """Saturday from 9am, once a week."""
    now = now or datetime.now()
    if now.weekday() != 5 or now.hour < 9:
        return False
    done = json.loads(STATE.read_text()) if STATE.exists() else {}
    return done.get("week") != _week()


def _choose(items: list) -> list:
    best = sorted(items, key=lambda i: (i.get("score", 0), i.get("pick_score", 0)), reverse=True)
    picked, total = [], 0
    for i in best:
        secs = int(i.get("seconds") or 0) + 1
        if secs <= 0 or total + secs > MAX_SECONDS:
            continue
        picked.append(i)
        total += secs
    if len(picked) < 3:
        return []
    # Strongest first to stop the scroll, second strongest last so it ends on a high.
    return [picked[0]] + picked[2:] + [picked[1]]


def _stitch(files: list, out: Path) -> bool:
    inputs = []
    for f in files:
        inputs += ["-i", str(f)]
    n = len(files)
    chain = "".join(f"[{i}:v:0]setsar=1,fps=30[v{i}];[{i}:a:0]aresample=48000[a{i}];" for i in range(n))
    chain += "".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    for crf, rate in ((20, "5M"), (24, "3500k")):
        res = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", chain,
             "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "fast", "-crf", str(crf),
             "-maxrate", rate, "-bufsize", "10M", "-pix_fmt", "yuv420p", "-aspect", "9:16",
             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
            capture_output=True, text=True,
        )
        if res.returncode != 0:
            log.error("Compilation failed: %s", res.stderr[-400:])
            return False
        if out.stat().st_size <= 48_000_000:
            return True
    return True


def make_compilations(settings: Settings, force: bool = False) -> list:
    folder = Path(settings.publish_dir)
    index = folder / "clips.json"
    if not index.exists():
        return []
    items = json.loads(index.read_text())
    since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
    made = []
    for ch in settings.channels:
        mine = [i for i in items if i.get("channel") == ch.name and not i.get("compilation") and not i.get("series")
                and i.get("made", "") >= since and (i.get("score") or 0) >= 7 and (folder / i["file"]).exists()]
        picked = _choose(mine)
        if not picked:
            log.info("[%s] Not enough strong clips this week for a compilation", ch.name)
            continue
        name = NAMES.get(ch.name, ch.name)
        out = READY / f"{ch.name}_compilation_{datetime.now():%Y%m%d}.mp4"
        if not _stitch([folder / i["file"] for i in picked], out):
            continue
        title = f"{name}'s Funniest Moments This Week 😭"
        tags = []
        for t in [f"#{ch.name}", "#funny", "#streamer"] + list(ch.hashtags):
            t = t if t.startswith("#") else f"#{t}"
            if t.lower() not in [x.lower() for x in tags]:
                tags.append(t)
        caption = f"{title}\n\nWhich one made you laugh the most? 👇\n\n{' '.join(tags[:6])}"
        (READY / f"{out.stem}.txt").write_text(caption + "\n")
        seconds = sum(int(i.get("seconds") or 0) for i in picked)
        publish.publish(out, settings.publish_dir, {
            "channel": ch.name, "title": title, "caption": caption, "hashtags": tags[:6], "hook": "",
            "seconds": seconds, "score": 9, "pick_score": 9, "breaking": False, "series": "", "part": 0,
            "compilation": True,
        })
        if settings.send_to_telegram:
            telegram.send_video(out, f"📼 WEEKLY COMPILATION ({len(picked)} clips, {seconds}s)\n\n{caption}")
        log.info("[%s] Weekly compilation ready: %s (%d clips, %ds)", ch.name, out.name, len(picked), seconds)
        made.append(out)
    if not force:
        STATE.write_text(json.dumps({"week": _week(), "at": time.strftime("%Y-%m-%d %H:%M")}))
    return made
