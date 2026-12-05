"""Cuts clips to vertical 9:16: split-screen (facecam top, gameplay bottom) or a full-height crop,
with bold word-by-word captions and a hook title."""
import re
import subprocess
from pathlib import Path

from .config import FONTS, ROOT
from .log import log

# Keeps audio on the same clock as the video. Twitch recordings drop audio packets (ad skips, network
# blips): this fills every gap over 20 ms with silence and trims overlaps, so speech stays on its
# timestamps. async=1 means fill/trim only, never stretch: the old async=1000 let ffmpeg speed audio up
# or slow it down by ~2% and, around gaps, threw it 0.5-1.5 s out (voice not matching the mouth).
# first_pts=0 starts the audio at the file's (or the seek point's) zero, where the video starts.
AUDIO_SYNC = "aresample=48000:async=1:min_hard_comp=0.02:first_pts=0"

FONT = "Anton"  # downloaded by install.sh; falls back to a default font if missing
WHITE = "&H00FFFFFF"
BLACK = "&H00000000"

ASS_HEADER = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT},200,{WHITE},{WHITE},{BLACK},&H90000000,-1,0,0,0,100,100,2,0,1,14,7,5,30,30,0,1
Style: Hook,{FONT},74,{BLACK},{BLACK},{WHITE},{WHITE},-1,0,0,0,100,100,1,0,3,18,0,5,90,90,0,1
Style: Tag,{FONT},86,&H00FFFFFF,&H00FFFFFF,{BLACK},&H80000000,-1,0,0,0,100,100,2,0,1,7,4,5,50,50,0,1
Style: Small,{FONT},46,{WHITE},{WHITE},{BLACK},&H99000000,-1,0,0,0,100,100,1,0,1,5,2,5,40,40,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _t(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


SWEARS = re.compile(r"^(f+u+c*k+\w*|(bull)?sh+i+t+(s|ty|ting|ted|head|heads|hole|holes|e)?|b+i+t+c+h+\w*|h+e+l+l+|d+a+m+n+\w*|a+s+s+(hole)?s?|d+i+c+k+s?|"
                    r"p+u+s+s+y+|bastards?|motherf\w*|crap)$", re.I)
SLURS = re.compile(r"^(n+i+g+g+\w*|n+i+g+a+s?|n+i+g+e+r+s?|f+a+g+s?|f+a+g+g+o+t+s?)$", re.I)


def _censor(word: str) -> str:
    core = re.sub(r"[^A-Za-z]", "", word)
    if SLURS.match(core):
        return core[0] + "*" * (len(core) - 1)
    if SWEARS.match(core):
        return core[0] + re.sub(r"[AEIOUaeiou]", "*", core[1:])
    return word


def _captionable(w: dict) -> bool:
    """Skip words the speech-to-text wasn't sure about, and stray letters/numbers from garbled audio."""
    if w.get("p", 1.0) < 0.45:
        return False
    core = re.sub(r"[^A-Za-z0-9$%]", "", w["word"])
    if not core:
        return False
    if len(core) == 1 and core.upper() not in ("I", "A"):
        return False
    if core.isdigit() and len(core) <= 2:
        return False
    return True


def _clean(text: str) -> str:
    text = " ".join(_censor(w) for w in text.split())
    return text.replace("{", "(").replace("}", ")").replace("\\", "").upper()


def _chunks(words: list) -> list:
    """One word on screen at a time; two only when a word is tiny (e.g. "NO WAY", "OH MY")."""
    groups, i = [], 0
    while i < len(words):
        w = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else None
        if nxt and len(w["word"]) <= 3 and len(w["word"]) + len(nxt["word"]) <= 8 and nxt["start"] - w["end"] < 0.25:
            groups.append([w, nxt])
            i += 2
        else:
            groups.append([w])
            i += 1
    return groups


TAG_TEXT = {"laugh": "*LAUGHING*", "shock": "*SHOCKED*", "money": "*KA-CHING*", "bad": "*NOOO*"}
TAG_COLOUR = {}  # all tags stay white

SFX = {
    # Generated with ffmpeg so there are no copyright issues.
    "money": ("0.35*random(0)*exp(-70*t)+0.5*sin(2*PI*2093*t)*exp(-6*t)"
              "+0.45*sin(2*PI*2637*t)*exp(-5*t)*gt(t,0.07)+0.3*sin(2*PI*3136*t)*exp(-6*t)*gt(t,0.12)", 0.9),
    "good": ("0.5*sin(2*PI*1318*t)*exp(-6*t)+0.4*sin(2*PI*1760*t)*exp(-6*t)*gt(t,0.09)", 0.7),
    "bad": ("0.45*sin(2*PI*(180-90*t)*t)*exp(-3*t)+0.2*sin(2*PI*(120-60*t)*t)*exp(-3*t)", 0.7),
    "shock": ("0.4*sin(2*PI*(400+900*t)*t)*exp(-4*t)", 0.5),
}


def sfx_file(kind: str) -> Path | None:
    if kind not in SFX:
        return None
    folder = ROOT / "assets" / "sfx"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{kind}.wav"
    if not out.exists():
        expr, dur = SFX[kind]
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                        "-i", f"aevalsrc='{expr}':s=48000:d={dur}", "-ac", "2", str(out)], check=False)
    return out if out.exists() else None


def clip_events(events: list, start: float, end: float) -> list:
    """Keeps events inside the clip, with times relative to the clip start."""
    out = []
    for e in events or []:
        try:
            t = float(e.get("time")) - start
        except (TypeError, ValueError, AttributeError):
            continue
        kind = str(e.get("type", "")).lower()
        if 0 <= t < end - start - 0.3 and kind in ("laugh", "shock", "money", "good", "bad", "tag"):
            text = str(e.get("text") or "")[:24].strip(" *")
            if kind == "tag" and not text:
                continue
            out.append({"t": t, "type": kind, "text": text})
    return sorted(out, key=lambda e: e["t"])[:6]


def keep_intervals(words: list, start: float, end: float, events: list | None = None,
                   max_gap: float = 1.0) -> list:
    """Jump cuts: keep only the parts with talking (or a marked reaction), drop dead air between them.
    Returns (a, b) ranges relative to the clip start."""
    spans = [(max(start, w["start"] - 0.2), min(end, w["end"] + 0.4))
             for w in words if w["end"] > start and w["start"] < end]
    spans += [(start + e["t"] - 0.3, min(end, start + e["t"] + 1.5)) for e in (events or [])]
    if not spans:
        return [(0.0, end - start)]
    spans.sort()
    merged = [list(spans[0])]
    for a, b in spans[1:]:
        if a - merged[-1][1] <= max_gap:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(round(a - start, 3), round(b - start, 3)) for a, b in merged if b - a > 0.15]


def remap(t: float, keep: list) -> float | None:
    """Clip time -> time after jump cuts (None if that moment was cut)."""
    done = 0.0
    for a, b in keep:
        if t < a:
            return done
        if t <= b:
            return done + (t - a)
        done += b - a
    return None


def kept_length(keep: list) -> float:
    return sum(b - a for a, b in keep)


def build_ass(words: list, start: float, end: float, path: Path, credit: str = "", disclosure: str = "",
              hook: str = "", split_y: int | None = None, events: list | None = None,
              keep: list | None = None) -> None:
    keep = keep or [(0.0, end - start)]
    dur = kept_length(keep)
    clip_words = []
    for w in words:
        if w["end"] <= start or w["start"] >= end:
            continue
        if not _captionable(w):
            continue
        a, b = remap(w["start"] - start, keep), remap(w["end"] - start, keep)
        if a is None or b is None or b <= a:
            continue
        clip_words.append({"start": start + a, "end": start + b, "word": w["word"]})
    events = [dict(e, t=remap(e["t"], keep)) for e in (events or []) if remap(e["t"], keep) is not None]
    cap_y = split_y if split_y else 1320  # sits across the line between facecam and gameplay
    hook_y = 1650
    lines = [ASS_HEADER]
    groups = _chunks(clip_words)
    for gi, group in enumerate(groups):
        t0 = max(group[0]["start"], start) - start
        nxt = groups[gi + 1][0]["start"] - start if gi + 1 < len(groups) else group[-1]["end"] - start + 0.15
        t1 = min(nxt, group[-1]["end"] - start + 0.35, dur)
        if t1 <= t0:
            continue
        text = " ".join(_clean(w["word"]) for w in group)
        size = f"\\fs{int(min(200, 1000 / (len(text) * 0.46)))}" if len(text) > 10 else ""
        lines.append(
            f"Dialogue: 0,{_t(t0)},{_t(t1)},Cap,,0,0,0,,"
            f"{{\\an5\\pos(540,{cap_y}){size}\\fscx82\\fscy82\\t(0,70,\\fscx104\\fscy104)\\t(70,120,\\fscx100\\fscy100)}}{text}\n"
        )
    tag_y = cap_y + 150                 # under the captions, so it never covers his face
    for e in events or []:
        text = f"*{e['text'].upper()}*" if e.get("text") else TAG_TEXT.get(e["type"])
        if text:
            col = TAG_COLOUR.get(e["type"], WHITE)
            lines.append(
                f"Dialogue: 3,{_t(e['t'])},{_t(min(dur, e['t'] + 1.3))},Tag,,0,0,0,,"
                f"{{\\an5\\pos(540,{tag_y})\\c{col}\\fscx60\\fscy60\\t(0,90,\\fscx110\\fscy110)\\t(90,160,\\fscx100\\fscy100)\\fad(0,200)}}{text}\n"
            )
    if hook:
        h_end = min(4.0, dur)
        lines.append(
            f"Dialogue: 2,{_t(0)},{_t(h_end)},Hook,,0,0,0,,"
            f"{{\\an5\\pos(540,{hook_y})\\fad(120,200)\\fscx90\\fscy90\\t(0,120,\\fscx100\\fscy100)}}{_clean(hook)}\n"
        )
    if credit:
        lines.append(f"Dialogue: 1,{_t(0)},{_t(dur)},Small,,0,0,0,,{{\\an5\\pos(540,1850)}}{_clean(credit)}\n")
    if disclosure:
        lines.append(f"Dialogue: 1,{_t(0)},{_t(min(3.5, dur))},Small,,0,0,0,,{{\\an9\\pos(1040,40)}}{_clean(disclosure)}\n")
    path.write_text("".join(lines), encoding="utf-8")


def _flashes(events: list) -> str:
    parts = []
    for e in events or []:
        col = {"good": "0x00FF66", "money": "0x00FF66", "bad": "0xFF2222", "shock": "0xFFFFFF"}.get(e["type"])
        if col:
            a, b = e["t"], e["t"] + 0.25
            parts.append(f"drawbox=x=0:y=0:w=iw:h=ih:color={col}@0.28:t=fill:enable='between(t,{a:.2f},{b:.2f})'")
    return ",".join(parts) + "," if parts else ""


def _cut(keep: list, audio: bool) -> str:
    """Jump cuts as filtergraph text that sits mid-chain (ends with ',' or a label).

    Each kept piece is trimmed on the stream's own clock and shifted by the same amount for audio and
    video, then joined with concat. This keeps lip sync even when the recording has dropped audio
    packets (Twitch ad skips, network blips): the old select/asetpts=N/SR approach counted samples,
    so every gap pulled the audio later for the rest of the clip.
    """
    p = "a" if audio else ""
    n = len(keep)
    tag = "ka" if audio else "kv"
    heads = "".join(f"[{tag}p{i}]" for i in range(n))
    parts = [f"{p}split={n}{heads}" if n > 1 else f"{p}null{heads}"]
    for i, (a, b) in enumerate(keep):
        parts.append(f"[{tag}p{i}]{p}trim=start={a:.3f}:end={b:.3f},{p}setpts=PTS-{a:.3f}/TB[{tag}q{i}]")
    tails = "".join(f"[{tag}q{i}]" for i in range(n))
    return ";".join(parts) + f";{tails}concat=n={n}:v={0 if audio else 1}:a={1 if audio else 0}"


def _filter(ass_name: str, crops: dict | None, src_w: int, src_h: int, events: list | None = None,
            keep: list | None = None) -> str:
    subs = _flashes(events) + f"ass={ass_name}:fontsdir={FONTS}"
    cut = _cut(keep, audio=False) + "," if keep else ""
    sharpen = "unsharp=5:5:0.5:5:5:0.0"
    if crops and crops.get("mode") == "fill":
        # Crop the 9:16 window out of the original first, then scale only that up (much faster than
        # scaling the whole frame). fps=30 first so 60fps streams aren't processed twice over.
        cw = int(src_h * 1080 / 1920) // 2 * 2
        span = max(src_w - cw, 0)
        x = int(min(max(crops["cx"] * src_w - cw / 2, 0), span)) // 2 * 2
        track = crops.get("track") or []
        xexpr = str(x)
        if len(track) >= 2:
            # Moving crop that follows the face (times are from the clip start, before jump cuts).
            pts = [(t, int(min(max(cx * src_w - cw / 2, 0), span))) for t, cx in track]
            xexpr = str(pts[-1][1])
            for (t0, x0), (t1, x1) in reversed(list(zip(pts, pts[1:]))):
                xexpr = f"if(lt(t,{t1:.2f}),{x0}+({x1 - x0})*(t-{t0:.2f})/{max(t1 - t0, 0.01):.2f},{xexpr})"
            xexpr = f"if(lt(t,{pts[0][0]:.2f}),{pts[0][1]},{xexpr})"
        return (f"[0:v]fps=30:start_time=0,crop=w={cw}:h={src_h}:x='{xexpr}':y=0,{cut}scale=1080:1920:flags=lanczos,"
                f"{sharpen},{subs},setsar=1[v]")
    if crops:
        cw, ch, cx, cy = crops["cam"]
        gw, gh, gx, gy = crops["game"]
        return (
            f"[0:v]fps=30:start_time=0,{cut}split=2[a][b];"
            f"[a]crop={cw}:{ch}:{cx}:{cy},scale=1080:{crops['top_h']}:flags=lanczos,hqdn3d=1.5:1.5:3:3,unsharp=7:7:0.9:5:5:0.0[top];"
            f"[b]crop={gw}:{gh}:{gx}:{gy},scale=1080:{crops['bottom_h']}:flags=lanczos[bot];"
            f"[top][bot]vstack=inputs=2,"
            f"{sharpen},{subs},setsar=1[v]"
        )
    # Full-height centre crop: fills the whole 9:16 frame.
    return f"[0:v]fps=30:start_time=0,{cut}scale=-2:1920:flags=lanczos,crop=1080:1920,{sharpen},{subs},setsar=1[v]"


def _audio(events: list, keep: list) -> tuple[list, str]:
    """Stream audio cut to match the video, with sfx mixed under it. Output label [aout]."""
    inputs, chains, labels = [], [], ["[a0]"]
    base = f"[0:a]{AUDIO_SYNC},{_cut(keep, audio=True)}[a0]"
    for e in events or []:
        t = remap(e["t"], keep)
        f = sfx_file(e["type"])
        if t is None or not f:
            continue
        idx = len(inputs) // 2 + 1
        inputs += ["-i", str(f)]
        ms = int(t * 1000)
        chains.append(f"[{idx}:a]adelay={ms}|{ms},volume=0.9[s{idx}]")
        labels.append(f"[s{idx}]")
    if len(labels) == 1:
        return [], ";" + base.replace("[a0]", "[aout]")
    mix = f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=first[aout]"
    return inputs, ";" + ";".join([base] + chains + [mix])


def make_clip(src: Path, start: float, end: float, ass_path: Path, out: Path,
              crops: dict | None = None, src_size: tuple = (1920, 1080), events: list | None = None,
              keep: list | None = None) -> bool:
    keep = keep or [(0.0, end - start)]
    flash_events = [dict(e, t=remap(e["t"], keep)) for e in (events or []) if remap(e["t"], keep) is not None]
    sfx_inputs, sfx_filter = _audio(events, keep)

    def run(crf: int, maxrate: str) -> bool:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{start:.2f}", "-t", f"{end - start + 0.5:.2f}", "-i", str(src.resolve()), *sfx_inputs,
            "-t", f"{end - start:.2f}",
            "-filter_complex", _filter(ass_path.name, crops, *src_size, flash_events, keep) + sfx_filter,
            "-map", "[v]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "fast", "-profile:v", "high", "-crf", str(crf),
            "-maxrate", maxrate, "-bufsize", "12M", "-pix_fmt", "yuv420p", "-r", "30", "-aspect", "9:16",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
            str(out.resolve()),
        ]
        res = subprocess.run(cmd, cwd=ass_path.parent, capture_output=True, text=True)
        if res.returncode != 0:
            log.error("ffmpeg failed: %s", res.stderr.strip()[-500:])
            return False
        return True

    if not run(18, "6M"):
        return False
    if out.stat().st_size > 48_000_000:  # Telegram bots can send up to 50 MB
        log.info("Clip too big for Telegram, compressing")
        return run(24, "4.5M")
    return True
