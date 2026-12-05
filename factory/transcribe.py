"""Speech to text with word timings, using faster-whisper on the CPU."""
import subprocess
from pathlib import Path

import numpy as np

from .log import log

_model = None
_model_name = None


def _get_model(name: str):
    global _model, _model_name
    if _model is None or _model_name != name:
        from faster_whisper import WhisperModel
        log.info("Loading Whisper model '%s' (first time downloads it)", name)
        _model = WhisperModel(name, device="cpu", compute_type="int8")
        _model_name = name
    return _model


def _load_audio(path: Path, sr: int = 16000) -> np.ndarray:
    """Decodes audio with ffmpeg (avoids PyAV version clashes)."""
    out = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path),
         # Fill dropped-audio gaps with silence so Whisper's word times are on the video's clock.
         # Without this every gap made later words (and their subtitles) land too early.
         "-af", "aresample=async=1:min_hard_comp=0.02:first_pts=0",
         "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(out, np.float32).copy()


def transcribe(path: Path, model_name: str = "small", language: str = "en") -> list:
    """Returns a list of segments: {start, end, text, words: [{start, end, word}]}."""
    model = _get_model(model_name)
    log.info("Transcribing %s", path.name)
    audio = _load_audio(path)
    segments, _info = model.transcribe(
        audio,
        language=language or None,
        word_timestamps=True,
        vad_filter=True,
    )
    out = []
    for s in segments:
        words = [
            {"start": float(w.start), "end": float(w.end), "word": w.word.strip(),
             "p": round(float(getattr(w, "probability", 1.0) or 0.0), 3)}
            for w in (s.words or [])
            if w.word and w.word.strip()
        ]
        out.append({"start": float(s.start), "end": float(s.end), "text": s.text.strip(), "words": words})
    log.info("Transcribed %d segments", len(out))
    return out
