"""Copies finished clips to a folder served over HTTPS and keeps a list of them (clips.json),
so the daily posting plan can pick the best ones and hand them to vidIQ."""
import json
import shutil
import time
from pathlib import Path

from .log import log


def publish(clip: Path, folder: str, info: dict) -> None:
    if not folder:
        return
    root = Path(folder)
    try:
        root.mkdir(parents=True, exist_ok=True)
        shutil.copy2(clip, root / clip.name)
        (root / clip.name).chmod(0o644)
        index = root / "clips.json"
        items = json.loads(index.read_text()) if index.exists() else []
        items = [i for i in items if (root / i["file"]).exists() and i["file"] != clip.name]
        items.append({"file": clip.name, "made": time.strftime("%Y-%m-%d %H:%M"), **info})
        tmp = index.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1))
        tmp.chmod(0o644)
        tmp.replace(index)
    except Exception:
        log.exception("Could not publish %s for the posting plan", clip.name)


def cleanup(folder: str, days: int) -> None:
    if not folder or not Path(folder).exists():
        return
    cutoff = time.time() - max(days, 8) * 86400  # keep a week for compilations
    for f in Path(folder).glob("*.mp4"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
