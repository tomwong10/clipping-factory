"""Self-check: Claude looks at frames from a finished clip and rejects broken ones before they reach you."""
import json
import re
import subprocess
from pathlib import Path

from .log import log
from .picker import _claude_bin

PROMPT = """You are the quality checker for a TikTok / YouTube Shorts clip page. Read the image file
{sheet} with the Read tool. It is a contact sheet of {n} frames taken evenly through one finished
vertical clip of the streamer {name}, left to right, top to bottom.

The house style a GOOD clip must match:
- Fills a 9:16 frame edge to edge. Nothing squashed, stretched or letterboxed, no big black or blurred bars.
- Either: {name}'s webcam on the top ~40% with his face clearly visible and roughly centred, gameplay
  below. Or (IRL / full camera streams): one full-height picture with the person roughly centred.
- Big white captions with a black outline, one or two words at a time, near the middle.
- A white hook box with black text near the bottom in the first frame or two.
- No overlays covering his face, no stream alerts or chat filling the panel, no empty webcam panel.

Captions shown in the clip: {words}
Hook: {hook}
Title: {title}

Judge it like a strict clip-page editor. Fail it if ANY of these is true:
- layout: squashed or stretched picture, face cut off or missing from the webcam panel, the top panel
  shows the wrong thing (gameplay, an overlay, an empty box), or the person is far off centre
- captions: garbled, random letters or numbers, wrong language, or several obviously wrong words.
  One or two misheard words is a small flaw: take 1 point off the score but do NOT fail for it.
- context: a viewer with no context could not tell what is happening, even with the hook
- boring: nothing happens (menus, loading, maps, driving with no talking)

IRL / handheld camera clips: a frame or two of motion blur or a quick camera pan is normal for live
footage and is NOT a layout failure. Judge layout by whether the main person is in frame and roughly
centred in most frames.

Reply with ONLY one JSON object:
{{"pass": true or false, "score": 1-10 (how good and viral it looks), "problem": "none" | "layout" | "captions" | "context" | "boring", "reason": "one short sentence"}}"""


def contact_sheet(clip: Path, out: Path, duration: float, n: int = 6) -> bool:
    """Grabs n frames spread through the clip and tiles them 3 across."""
    rate = n / max(duration, 1.0)
    res = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", "0.6", "-i", str(clip),
         "-vf", f"fps={rate:.4f},scale=300:-2,tile=3x{(n + 2) // 3}:padding=6:color=gray",
         "-frames:v", "1", str(out)],
        capture_output=True, text=True,
    )
    return res.returncode == 0 and out.exists()


def _parse(text: str) -> dict:
    found = re.search(r"\{.*\}", text, re.S)
    if not found:
        raise ValueError("no JSON object in reply")
    data = json.loads(found.group(0))
    return {
        "pass": bool(data.get("pass")),
        "score": int(data.get("score") or 0),
        "problem": str(data.get("problem") or "none"),
        "reason": str(data.get("reason") or ""),
    }


def check(clip: Path, duration: float, name: str, words: list, hook: str, title: str) -> dict:
    """Returns {"pass", "score", "problem", "reason"}. If the check itself can't run, the clip passes."""
    sheet = clip.with_suffix(".sheet.jpg")
    try:
        exe = _claude_bin()
        if not exe or not contact_sheet(clip, sheet, duration):
            raise RuntimeError("no Claude or no contact sheet")
        text = " ".join(w["word"].strip() for w in words)[:1500] or "(none)"
        prompt = PROMPT.format(sheet=sheet.name, n=6, name=name, words=text, hook=hook or "(none)", title=title or "(none)")
        res = subprocess.run(
            [exe, "-p", prompt, "--output-format", "text", "--allowedTools", "Read"],
            cwd=sheet.parent, capture_output=True, text=True, timeout=300,
        )
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip()[:200])
        verdict = _parse(res.stdout)
    except Exception as e:
        log.warning("Self-check could not run (%s), letting the clip through", e)
        verdict = {"pass": True, "score": 0, "problem": "none", "reason": "check skipped"}
    finally:
        sheet.unlink(missing_ok=True)
    return verdict
