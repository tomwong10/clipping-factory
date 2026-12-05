"""Turns a recording into finished clips: transcribe, pick, edit, send."""
import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import publish, qa, telegram
from .config import READY, RETRY, WORK, Settings
from .editor import _captionable, build_ass, clip_events, keep_intervals, kept_length, make_clip
from .layout import face_center_x, face_in_region, face_track, fill_crop, find_facecam, region_crops, split_crops, video_size
from .log import log
from .picker import ClaudeUnavailable, pick_moments
from .transcribe import transcribe


def probe_duration(path: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def split(path: Path, minutes: int) -> list:
    """Splits a long file into chunks without re-encoding."""
    out_dir = WORK / f"{path.stem}_parts"
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-f", "segment",
         "-segment_time", str(minutes * 60), "-reset_timestamps", "1",
         str(out_dir / "part%03d.ts")],
        check=True,
    )
    return sorted(out_dir.glob("part*.ts"))


def _caption(m: dict, channel, disclosure: str = "") -> str:
    tags = []
    for t in list(m.get("hashtags") or []) + list(channel.hashtags):
        t = t if str(t).startswith("#") else f"#{t}"
        if t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    title = m.get("title") or f"{channel.name} moment"
    body = m.get("caption") or ""
    return "\n\n".join(x for x in (disclosure, title, body, " ".join(tags[:8])) if x)


DEFERRED: set = set()  # chunks moved to RETRY this run (process_file must not delete them)
_last_down_notice = 0.0


def _defer(video: Path, channel, key: str, cache: Path, reason: str) -> None:
    """Claude is unavailable: keep the chunk (and its transcript) to clip properly later."""
    global _last_down_notice
    retry_name = key if key.startswith(f"{channel.name}__") else f"{channel.name}__retry-{key}"
    target = RETRY / f"{retry_name}{video.suffix}"
    if video.resolve() != target.resolve():
        shutil.move(str(video), str(target))
        retry_cache = cache.parent / f"{retry_name}.json"
        if cache.exists() and not retry_cache.exists():
            shutil.copyfile(cache, retry_cache)
    DEFERRED.add(str(target.resolve()))
    log.warning("[%s] Claude unavailable (%s). Saved %s to clip later", channel.name, reason[:200], target.name)
    if time.time() - _last_down_notice > 3 * 3600:
        _last_down_notice = time.time()
        telegram.send_message("⚠️ Clip factory: Claude isn't available (probably the Pro plan usage limit). "
                              "Recordings are being saved and will be clipped when it's back.")


def next_retry(settings: Settings):
    """Newest waiting chunk (fresh clips are worth more), after deleting old or excess ones."""
    for f in RETRY.glob("*.failed"):
        f.unlink(missing_ok=True)
    files = sorted(RETRY.glob("*.ts"), key=lambda f: f.stat().st_mtime, reverse=True)
    cutoff = time.time() - settings.retry_max_hours * 3600
    keep = []
    for f in files:
        if f.stat().st_mtime < cutoff or len(keep) >= settings.retry_max_files:
            log.info("Dropping old waiting chunk %s", f.name)
            f.unlink(missing_ok=True)
        else:
            keep.append(f)
    return keep[0] if keep else None


def process_chunk(video: Path, channel, settings: Settings) -> list:
    duration = probe_duration(video)
    if duration < 30:
        log.info("Skipping %s (too short)", video.name)
        return []
    key = video.name.split(".")[0]
    if key.startswith("part"):
        key = f"{video.parent.name}_{key}"
    cache = WORK.parent / "transcripts" / f"{key}.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists():
        segments = json.loads(cache.read_text())
        log.info("Using saved transcript for %s", video.name)
    else:
        segments = transcribe(video, settings.whisper_model, settings.language)
        cache.write_text(json.dumps(segments))
    if not segments:
        log.info("No speech found in %s", video.name)
        return []
    work = WORK / video.stem
    work.mkdir(parents=True, exist_ok=True)
    (work / "transcript.json").write_text(json.dumps(segments))

    try:
        moments = pick_moments(segments, channel, settings, duration,
                               allow_fallback=not settings.retry_when_claude_down)
    except ClaudeUnavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        _defer(video, channel, key, cache, str(e))
        return []
    words =[w for s in segments for w in s["words"]]
    src_size = video_size(video)
    crops = None
    if settings.layout in ("auto", "split") and moments and len(channel.facecam) == 4:
        crops = region_crops(channel.facecam, *src_size)
        log.info("[%s] Using the facecam position from config.toml", channel.name)
    elif settings.layout in ("auto", "split") and moments:
        try:
            face = find_facecam(video, duration)
        except Exception:
            log.exception("Facecam detection failed, using full-frame layout")
            face = None
        if face:
            crops = split_crops(face, *src_size)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    made = []
    for i, m in enumerate(moments, 1):
        name = f"{channel.name}_{stamp}_{i:02d}"
        ass = work / f"{name}.ass"
        out = READY / f"{name}.mp4"
        events = clip_events(m.get("events"), m["start"], m["end"])
        spoken = words
        ranges = m.get("speech")
        if isinstance(ranges, list) and ranges:
            try:
                rr = [(float(a), float(b)) for a, b in ranges]
                spoken = [w for w in words if any(a - 0.3 <= (w["start"] + w["end"]) / 2 <= b + 0.3 for a, b in rr)]
            except (TypeError, ValueError):
                spoken = words
        clip_crops = crops
        probe_times = [m["start"] + (m["end"] - m["start"]) * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)]
        if crops and len(channel.facecam) == 4:
            if not face_in_region(video, channel.facecam, probe_times, *src_size):
                log.info("[%s] Webcam not in its usual spot for this clip, using full-screen layout", channel.name)
                clip_crops = None
        if clip_crops is None:
            clip_crops = fill_crop(None, face_track(video, m["start"], m["end"]))
        keep = keep_intervals(spoken, m["start"], m["end"], events)
        if kept_length(keep) < 6:
            log.info("[%s] Skipping a moment with almost no talking", channel.name)
            continue
        def render(crops_now):
            build_ass(spoken, m["start"], m["end"], ass, channel.credit, settings.disclosure,
                      hook=m.get("hook") or "", split_y=crops_now.get("top_h"), events=events, keep=keep)
            return make_clip(video, m["start"], m["end"], ass, out, crops_now, src_size, events, keep)

        if not render(clip_crops):
            continue
        length = kept_length(keep)
        verdict = None
        if settings.self_check:
            shown = [w for w in spoken if m["start"] <= w["start"] <= m["end"] and _captionable(w)]
            verdict = qa.check(out, length, channel.name, shown, m.get("hook", ""), m.get("title", ""))
            if not verdict["pass"] and verdict["problem"] == "layout" and clip_crops.get("top_h"):
                log.info("[%s] Self-check: layout problem (%s), remaking full-screen", channel.name, verdict["reason"])
                clip_crops = fill_crop(None, face_track(video, m["start"], m["end"]))
                if not render(clip_crops):
                    continue
                verdict = qa.check(out, length, channel.name, shown, m.get("hook", ""), m.get("title", ""))
            if not verdict["pass"] or (verdict["score"] and verdict["score"] < settings.min_score):
                log.info("[%s] Self-check REJECTED %s: %s (%s, score %s)", channel.name, name,
                         verdict["reason"], verdict["problem"], verdict["score"])
                rejected = READY / "rejected"
                rejected.mkdir(exist_ok=True)
                out.replace(rejected / out.name)
                (rejected / f"{name}.txt").write_text(json.dumps({**verdict, "title": m.get("title")}) + "\n")
                continue
            log.info("[%s] Self-check passed %s (score %s): %s", channel.name, name, verdict["score"], verdict["reason"])
        caption = _caption(m, channel, settings.disclosure)
        (READY / f"{name}.txt").write_text(caption + "\n")
        log.info("[%s] Clip ready: %s (%.0fs)", channel.name, out.name, length)
        score = (verdict or {}).get("score", 0)
        breaking = bool(score >= 9 and not m.get("series"))
        if settings.send_to_telegram:
            if breaking:
                telegram.send_message(f"🚨 BREAKING: this {channel.name} clip scored {score}/10. "
                                      "Post it NOW on TikTok, YouTube and Insta while it's fresh. "
                                      "It won't be in tonight's plan.")
            telegram.send_video(out, caption)
        publish.publish(out, settings.publish_dir, {
            "channel": channel.name, "title": m.get("title") or "", "caption": caption,
            "hashtags": m.get("hashtags") or [], "hook": m.get("hook") or "", "seconds": round(length),
            "score": score, "pick_score": m.get("score", 0), "breaking": breaking,
            "series": f"{channel.name}_{stamp}_{m['series']}" if m.get("series") else "",
            "part": int(m.get("part") or 0) if m.get("series") else 0,
        })
        made.append(out)
    shutil.rmtree(work, ignore_errors=True)
    return made


def process_file(path: Path, channel, settings: Settings) -> list:
    log.info("[%s] Processing %s", channel.name, path.name)
    DEFERRED.discard(str(path.resolve()))
    made = []
    try:
        duration = probe_duration(path)
        if duration > settings.chunk_minutes * 60 * 1.25:
            parts = split(path, settings.chunk_minutes)
            for p in parts:
                made += process_chunk(p, channel, settings)
                p.unlink(missing_ok=True)
            shutil.rmtree(parts[0].parent, ignore_errors=True) if parts else None
        else:
            made = process_chunk(path, channel, settings)
    except Exception:
        log.exception("[%s] Failed to process %s", channel.name, path.name)
        failed = path.with_suffix(path.suffix + ".failed")
        if path.exists():
            path.rename(failed)
        return made
    if str(path.resolve()) in DEFERRED:
        DEFERRED.discard(str(path.resolve()))  # waiting in RETRY for Claude: keep it
    elif not settings.keep_raw or path.parent == RETRY:
        path.unlink(missing_ok=True)
    log.info("[%s] Done with %s: %d clips", channel.name, path.name, len(made))
    return made


def cleanup_ready(days: int, publish_dir: str = "") -> None:
    publish.cleanup(publish_dir, days)
    cutoff = time.time() - days * 86400
    for f in list(READY.iterdir()) + list((READY / "rejected").glob("*")) + list((WORK.parent / "transcripts").glob("*.json")):
        if f.is_file() and f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
