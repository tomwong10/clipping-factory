"""Sends finished clips to your Telegram."""
import os
import subprocess
from pathlib import Path

import requests

from .log import log

API = "https://api.telegram.org/bot{token}/{method}"


def _token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "")


def _chat() -> str:
    return os.environ.get("TELEGRAM_CHAT_ID", "")


def send_message(text: str) -> bool:
    if not (_token() and _chat()):
        log.warning("Telegram not set up (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing in .env)")
        return False
    r = requests.post(API.format(token=_token(), method="sendMessage"),
                      data={"chat_id": _chat(), "text": text[:4000]}, timeout=60)
    if not r.ok:
        log.error("Telegram message failed: %s", r.text[:300])
    return r.ok


def send_video(path: Path, caption: str) -> bool:
    if not (_token() and _chat()):
        log.warning("Telegram not set up, clip saved only on the server: %s", path.name)
        return False
    # Tell Telegram the real size, otherwise it can guess wrong and show the clip squashed.
    meta = {"width": "1080", "height": "1920"}
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
             "-of", "default=nw=1", str(path)], capture_output=True, text=True).stdout
        for line in out.splitlines():
            k, _, v = line.partition("=")
            if k in ("width", "height"):
                meta[k] = v
            elif k == "duration":
                meta["duration"] = str(int(float(v) + 0.5))
    except Exception:
        pass
    thumb = path.with_suffix(".jpg")
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.5", "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=180:320", str(thumb)], check=False)
    except Exception:
        pass
    files = {}
    with path.open("rb") as f:
        files["video"] = (path.name, f, "video/mp4")
        if thumb.exists():
            files["thumbnail"] = (thumb.name, thumb.open("rb"), "image/jpeg")
        r = requests.post(
            API.format(token=_token(), method="sendVideo"),
            data={"chat_id": _chat(), "caption": caption[:1024], "supports_streaming": "true", **meta},
            files=files,
            timeout=600,
        )
    thumb.unlink(missing_ok=True)
    if not r.ok:
        log.error("Telegram upload failed: %s", r.text[:300])
    return r.ok


def find_chat_ids() -> list:
    if not _token():
        raise SystemExit("Put TELEGRAM_BOT_TOKEN in .env first.")
    r = requests.get(API.format(token=_token(), method="getUpdates"), timeout=60)
    r.raise_for_status()
    chats = {}
    for upd in r.json().get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            chats[chat["id"]] = chat.get("first_name") or chat.get("title") or ""
    return list(chats.items())
