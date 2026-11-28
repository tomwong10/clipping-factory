"""Cuts clips to vertical 9:16: split-screen (facecam top, gameplay bottom) or a full-height crop,
with bold word-by-word captions and a hook title."""
import subprocess
from pathlib import Path

from .config import FONTS
from .log import log

FONT = "Anton"  # downloaded by install.sh; falls back to a default font if missing
YELLOW = "&H0000F0FF"  # ASS colours are &HAABBGGRR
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
Style: Cap,{FONT},118,{WHITE},{WHITE},{BLACK},&H80000000,-1,0,0,0,100,100,1,0,1,9,5,5,50,50,0,1
Style: Hook,{FONT},74,{BLACK},{BLACK},{WHITE},{WHITE},-1,0,0,0,100,100,1,0,3,18,0,5,90,90,0,1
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


def _clean(text: str) -> str:
    return text.replace("{", "(").replace("}", ")").replace("\\", "").upper()


def _chunks(words: list, size: int = 2, gap: float = 0.5) -> list:
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= size or w["start"] - cur[-1]["end"] > gap):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def build_ass(words: list, start: float, end: float, path: Path, credit: str = "", disclosure: str = "",
              hook: str = "", split: bool = False) -> None:
    clip_words = [w for w in words if w["end"] > start and w["start"] < end]
    dur = end - start
    cap_y = 1080 if split else 1320     # just below the facecam on split-screen
    hook_y = 1640 if split else 1650
    lines = [ASS_HEADER]
    for group in _chunks(clip_words):
        g_end = group[-1]["end"] - start
        for i, w in enumerate(group):
            t0 = max(w["start"], start) - start
            t1 = (group[i + 1]["start"] - start) if i + 1 < len(group) else g_end + 0.12
            if t1 <= t0:
                continue
            parts = []
            for j, other in enumerate(group):
                txt = _clean(other["word"])
                parts.append(f"{{\\c{YELLOW}}}{txt}{{\\c{WHITE}}}" if j == i else txt)
            pop = "{\\fscx80\\fscy80\\t(0,70,\\fscx100\\fscy100)}" if i == 0 else ""
            lines.append(f"Dialogue: 0,{_t(t0)},{_t(t1)},Cap,,0,0,0,,{{\\an5\\pos(540,{cap_y})}}{pop}{' '.join(parts)}\n")
    if hook:
        h_end = min(3.5, dur)
        lines.append(
            f"Dialogue: 2,{_t(0)},{_t(h_end)},Hook,,0,0,0,,"
            f"{{\\an5\\pos(540,{hook_y})\\fad(120,200)\\fscx90\\fscy90\\t(0,120,\\fscx100\\fscy100)}}{_clean(hook)}\n"
        )
    if credit:
        lines.append(f"Dialogue: 1,{_t(0)},{_t(dur)},Small,,0,0,0,,{{\\an5\\pos(540,1850)}}{_clean(credit)}\n")
    if disclosure:
        lines.append(f"Dialogue: 1,{_t(0)},{_t(min(3.5, dur))},Small,,0,0,0,,{{\\an9\\pos(1040,40)}}{_clean(disclosure)}\n")
    path.write_text("".join(lines), encoding="utf-8")


def _filter(ass_name: str, crops: dict | None, src_w: int, src_h: int) -> str:
    subs = f"ass={ass_name}:fontsdir={FONTS}"
    sharpen = "unsharp=5:5:0.5:5:5:0.0"
    if crops:
        cw, ch, cx, cy = crops["cam"]
        gw, gh, gx, gy = crops["game"]
        return (
            "[0:v]split=2[a][b];"
            f"[a]crop={cw}:{ch}:{cx}:{cy},scale=1080:{crops['top_h']}:flags=lanczos[top];"
            f"[b]crop={gw}:{gh}:{gx}:{gy},scale=1080:{crops['bottom_h']}:flags=lanczos[bot];"
            f"[top][bot]vstack=inputs=2,drawbox=x=0:y={crops['top_h'] - 3}:w=1080:h=6:color=black@0.9:t=fill,"
            f"{sharpen},{subs}[v]"
        )
    # Full-height centre crop: fills the whole 9:16 frame.
    return f"[0:v]scale=-2:1920:flags=lanczos,crop=1080:1920,{sharpen},{subs}[v]"


def make_clip(src: Path, start: float, end: float, ass_path: Path, out: Path,
              crops: dict | None = None, src_size: tuple = (1920, 1080)) -> bool:
    def run(crf: int, maxrate: str) -> bool:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{start:.2f}", "-i", str(src.resolve()), "-t", f"{end - start:.2f}",
            "-filter_complex", _filter(ass_path.name, crops, *src_size),
            "-map", "[v]", "-map", "0:a:0?",
            "-c:v", "libx264", "-preset", "medium", "-profile:v", "high", "-crf", str(crf),
            "-maxrate", maxrate, "-bufsize", "12M", "-pix_fmt", "yuv420p", "-r", "30",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
            str(out.resolve()),
        ]
        res = subprocess.run(cmd, cwd=ass_path.parent, capture_output=True, text=True)
        if res.returncode != 0:
            log.error("ffmpeg failed: %s", res.stderr.strip()[-500:])
            return False
        return True

    if not run(19, "6M"):
        return False
    if out.stat().st_size > 48_000_000:  # Telegram bots can send up to 50 MB
        log.info("Clip too big for Telegram, compressing")
        return run(24, "4.5M")
    return True
