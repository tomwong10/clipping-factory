"""Finds the best moments in a transcript. Uses Claude Code (your Pro plan) with a simple backup."""
import json
import re
import shutil
import subprocess
from pathlib import Path

from .config import Channel, Settings
from .log import log

PROMPT = """You are an elite short-form editor who makes viral TikTok, YouTube Shorts and Reels clips from livestreams.
The text you receive is a transcript of a livestream by {name}. Each line is [start_seconds-end_seconds] what was said.

Campaign rules to follow: {notes}

Pick up to {count} moments that work as standalone viral clips. What is going viral for {name}-style clips
right now (researched from this month's top Shorts, TikToks and Reels), best first:
1. Interactions with other people: a guest, friend, family member, cameraman, a stranger IRL or another
   famous streamer or celebrity (calling someone's mum, roasting a friend, a celebrity reacting to him).
2. Getting roasted, exposed or embarrassed, and fails ("went 0-3", "failed 3 times in a row", falling over).
3. Huge laughing fits and over-the-top shocked reactions.
4. Wholesome moments (keeping a promise, helping someone, a genuine emotional reaction).
5. Big events and news moments (awards, a new game, a big announcement).
Plain gameplay with no reaction does badly. Rules:
- Choose each clip's length by what keeps people watching to the end, between {min_s} and {max_s} seconds.
  A single quick reaction or line: 8-15 seconds. A moment with a setup and a payoff: 15-25 seconds.
  Most viral clips this month were 8-30 seconds.
  Only go longer (up to {max_s}) when the story keeps escalating and every few seconds has something new.
  If people would swipe away before the end, it is too long: cut it.
  Dead air between lines is removed automatically, so judge length by the talking and action.
- Get to the point fast: start only 2-4 seconds before the big moment, just enough lead-in to
  understand it. No long backstory. The first second must already be interesting (talking or
  reacting, never silence, menus or loading screens).
- End right on the peak reaction or punchline (at most 1 second after), so the clip feels like it cuts off
  and people rewatch it. Rewatches are what push clips viral. Never include maps, menus, loading screens,
  driving around or anything where nothing happens. No tail.
- The clip must make sense to someone who has never watched the stream. If the moment needs
  backstory, either start a little earlier so the viewer hears the setup, or make sure the hook
  explains it. Never pick a moment that only makes sense if you watched the previous hour.
- Skip ads, sponsor reads, dead air, and anything that breaks TikTok rules (slurs, sexual content, gambling promotion).
- Clips must not overlap.
- PART 1 / PART 2: if one story is great but too long for one clip (it keeps escalating past {max_s} seconds),
  you may split it into two clips with the same "series" (a short id like "a") and "part": 1 and 2.
  Each part must work on its own with its own payoff; Part 1 ends on a cliffhanger. Part 2's hook starts
  with "PART 2:" and recaps the setup. Titles end with "(Part 1)" / "(Part 2)". At most one series per
  transcript, and only when the story is strong. Everything else: leave out "series" and "part".

For each clip write:
- hook: on-screen text for the first 3 seconds, 4 to 9 words. It must give a viewer with zero context
  the setup they need (what is happening and why it matters), while making them want to keep watching.
  Good: "KAI THOUGHT THE COPS WOULDN'T NOTICE HIS CAR", "KAI LOST ALL HIS MONEY IN ONE HEIST".
  Bad: "IT'S OVER" or "WAIT FOR IT" (says nothing). No emoji.
- speech: list of [start, end] time ranges inside the clip where {name} HIMSELF is talking. Leave out
  game characters, NPCs, cutscenes, songs, ads AND other streamers or friends on a call (for example
  IShowSpeed on a call with Kai Cenat): only {name}'s own words get captions.
- Only pick moments where {name} himself is the one talking or reacting. Skip moments carried by
  someone else's voice, because the campaign needs {name} as the main focus.
- events: effects are rare. Most clips get none or one, never more than two. Only add one when the moment
  is obvious and big, each {{"time": seconds (same timeline
  as the transcript), "type": one of "laugh" (he bursts out laughing), "shock" (big shocked reaction),
  "money" (someone makes or wins money), "good" (a win or something going right), "bad" (a fail, loss,
  death or something going wrong), "tag" (with "text": 1-3 words saying what he is doing or reacting
  to, shown like *USING VAPE* or *GETS ARRESTED*, only when it is obvious from what is said)}}.
  If in doubt, leave it out.
- title: the viral format right now is the streamer's full name + what happens, in third person, then
  1-2 emoji from 😭 😂 💀 🥀 💔. Max 60 characters, never misleading. Examples of the style:
  "Kai Cenat Calls His Friend's Mom After He Misbehaves 😭", "Lacy Got Roasted By His Own Cameraman 💀",
  "Jason Went 0-3 And Lost It 😭💔". Name anyone famous who is in the moment.
- caption: 1 short line that makes people watch to the end, then a short question that makes people
  comment (an opinion they will argue about), e.g. "Was Kai wrong for this? 😭" or "Who's funnier, Lacy or Jason?"
- hashtags: 3 to 5 relevant hashtags: the streamer, anyone famous in it, the game or event, and #streamer

Reply with ONLY a JSON array and nothing else:
[{{"start": 123.4, "end": 160.2, "score": 9, "hook": "...", "speech": [[123.4, 131.0], [133.2, 160.2]], "events": [], "title": "...", "caption": "...", "hashtags": ["#..."]}}]
(with "series" and "part" added only for a Part 1 / Part 2 pair)
Score is 1-10 for how viral it will be."""

HYPE = re.compile(
    r"\b(no way|oh my god|omg|what the|bro|bruh|let'?s go|yo+|crazy|insane|stop|wait|hell nah|nah)\b|!",
    re.I,
)


def _claude_bin() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "claude"
    return str(local) if local.exists() else None


def _transcript_text(segments: list) -> str:
    return "\n".join(f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}" for s in segments if s["text"])


def _parse(text: str) -> list:
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        raise ValueError("no JSON array in reply")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, list):
        raise ValueError("reply was not a list")
    return data


def ask_claude(segments: list, channel: Channel, settings: Settings, count: int) -> list:
    exe = _claude_bin()
    if not exe:
        raise RuntimeError("Claude Code is not installed or not on PATH")
    prompt = PROMPT.format(
        name=channel.name,
        notes=channel.campaign_notes or "none",
        count=count,
        min_s=settings.min_clip_seconds,
        max_s=settings.max_clip_seconds,
    )
    transcript = _transcript_text(segments)[:120_000]
    res = subprocess.run(
        [exe, "-p", prompt, "--output-format", "text"],
        input=transcript, capture_output=True, text=True, timeout=900,
    )
    if res.returncode != 0:
        raise RuntimeError(f"claude exited {res.returncode}: {res.stderr.strip()[:300]}")
    return _parse(res.stdout)


def fallback(segments: list, settings: Settings, count: int) -> list:
    """Backup when Claude is unavailable: scores windows by hype words and speech speed."""
    scored = []
    for i, s in enumerate(segments):
        window = [x for x in segments[i:i + 12] if x["start"] - s["start"] < settings.max_clip_seconds]
        text = " ".join(x["text"] for x in window)
        dur = max(1.0, window[-1]["end"] - s["start"])
        words = sum(len(x["text"].split()) for x in window)
        score = len(HYPE.findall(text)) * 2 + words / dur
        scored.append({
            "start": s["start"], "end": window[-1]["end"], "score": round(score, 2),
            "title": "", "caption": "", "hashtags": [],
        })
    scored.sort(key=lambda m: m["score"], reverse=True)
    return scored[: count * 3]


def _snap(m: dict, words: list, duration: float, settings: Settings) -> dict | None:
    try:
        start, end = float(m["start"]), float(m["end"])
    except (KeyError, TypeError, ValueError):
        return None
    start, end = max(0.0, start), min(duration, end)
    before = [w["start"] for w in words if w["start"] <= start + 0.05]
    after = [w["end"] for w in words if w["end"] >= end - 0.05]
    if before:
        start = max(0.0, before[-1] - 0.25)
    if after:
        end = min(duration, after[0] + 0.4)
    length = end - start
    if length > settings.max_clip_seconds:
        end = start + settings.max_clip_seconds
    elif length < settings.min_clip_seconds:
        end = min(duration, start + settings.min_clip_seconds)
    if end - start < 5:
        return None
    m = dict(m)
    m["start"], m["end"] = round(start, 2), round(end, 2)
    return m


class ClaudeUnavailable(RuntimeError):
    """Claude could not pick moments (usually the Pro plan's usage limit). The chunk should be retried later."""


def pick_moments(segments: list, channel: Channel, settings: Settings, duration: float,
                 allow_fallback: bool = True) -> list:
    hours = max(duration / 3600, 0.25)
    count = max(1, round(settings.clips_per_hour * hours))
    try:
        raw = ask_claude(segments, channel, settings, count)
        log.info("[%s] Claude picked %d moments", channel.name, len(raw))
    except Exception as e:
        if not allow_fallback:
            raise ClaudeUnavailable(str(e)) from e
        log.warning("[%s] Claude picking failed (%s), using backup picker", channel.name, e)
        raw = fallback(segments, settings, count)

    words = [w for s in segments for w in s["words"]]
    moments = []
    for m in sorted(raw, key=lambda x: float(x.get("score", 0) or 0), reverse=True):
        snapped = _snap(m, words, duration, settings)
        if not snapped:
            continue
        if any(snapped["start"] < o["end"] and o["start"] < snapped["end"] for o in moments):
            continue
        moments.append(snapped)
        if len(moments) >= count:
            break
    return sorted(moments, key=lambda m: m["start"])
