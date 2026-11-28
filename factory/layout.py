"""Finds the streamer's facecam so clips can be laid out split-screen (face on top, gameplay below)."""
import subprocess
import tempfile
from pathlib import Path

from .log import log


def video_size(path: Path) -> tuple[int, int]:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "csv=p=0:s=x", str(path)],
        capture_output=True, text=True,
    )
    try:
        w, h = res.stdout.strip().split("x")[:2]
        return int(w), int(h)
    except ValueError:
        return 1920, 1080


def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union else 0.0


def find_facecam(path: Path, duration: float, samples: int = 10) -> tuple | None:
    """Returns the face box (x, y, w, h) in source pixels if a webcam face stays in one place, else None."""
    try:
        import cv2
    except ImportError:
        log.warning("OpenCV not installed, using full-frame layout")
        return None
    src_w, src_h = video_size(path)
    scale_w = 640
    ratio = src_w / scale_w
    try:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    except Exception as e:  # e.g. an OpenCV build without face detection
        log.warning("Face detection unavailable (%s), using full-frame layout", e)
        return None
    per_frame = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(samples):
            t = duration * (i + 0.5) / samples
            img = Path(tmp) / f"f{i}.jpg"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{t:.1f}", "-i", str(path),
                 "-frames:v", "1", "-vf", f"scale={scale_w}:-2", "-y", str(img)],
                capture_output=True,
            )
            frame = cv2.imread(str(img))
            if frame is None:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(22, 22))
            per_frame.append([tuple(int(v) for v in f) for f in faces])
    if not per_frame:
        return None
    # A facecam stays in the same place across the stream; game characters move around.
    best, best_hits = None, 0
    for boxes in per_frame:
        for box in boxes:
            hits = sum(1 for other in per_frame if any(_iou(box, o) > 0.3 for o in other))
            if hits > best_hits:
                best, best_hits = box, hits
    if best is None or best_hits < max(3, len(per_frame) // 3):
        log.info("No steady facecam found (%d/%d frames), using full-frame layout", best_hits, len(per_frame))
        return None
    if best[2] > scale_w * 0.12:
        log.info("Face fills the camera (IRL / just chatting), using full-screen layout")
        return None
    matches = [o for boxes in per_frame for o in boxes if _iou(best, o) > 0.3]
    xs = sorted(m[0] for m in matches)
    ys = sorted(m[1] for m in matches)
    ws = sorted(m[2] for m in matches)
    hs = sorted(m[3] for m in matches)
    mid = len(matches) // 2
    box = (xs[mid] * ratio, ys[mid] * ratio, ws[mid] * ratio, hs[mid] * ratio)
    log.info("Facecam found in %d/%d frames at %s", best_hits, len(per_frame), [int(v) for v in box])
    return box


def _even(v: float) -> int:
    return max(2, int(v) // 2 * 2)


def split_crops(face: tuple, src_w: int, src_h: int, top_h: int = 960, bottom_h: int = 960) -> dict:
    """Works out the camera crop (top panel) and gameplay crop (bottom panel)."""
    fx, fy, fw, fh = face
    cam_aspect = 1080 / top_h
    cam_w = min(src_w, max(fw * 2.6, src_w * 0.14))
    cam_h = cam_w / cam_aspect
    if cam_h > src_h:
        cam_h = src_h
        cam_w = cam_h * cam_aspect
    cx = fx + fw / 2
    cy = fy + fh * 0.55
    x = min(max(0, cx - cam_w / 2), src_w - cam_w)
    y = min(max(0, cy - cam_h / 2), src_h - cam_h)
    game_aspect = 1080 / bottom_h
    game_h = src_h
    game_w = min(src_w, game_h * game_aspect)
    gx = (src_w - game_w) / 2
    return {
        "cam": (_even(cam_w), _even(cam_h), _even(x), _even(y)),
        "game": (_even(game_w), _even(game_h), _even(gx), 0),
        "top_h": top_h,
        "bottom_h": bottom_h,
    }


def region_crops(region: list, src_w: int, src_h: int, top_h: int = 770) -> dict:
    """Split-screen crops when the facecam overlay position is known ([x, y, w, h] fractions)."""
    rx, ry, rw, rh = region[0] * src_w, region[1] * src_h, region[2] * src_w, region[3] * src_h
    aspect = 1080 / top_h
    if rw / rh > aspect:          # overlay is wider than the panel: trim the sides
        cw, ch = rh * aspect, rh
        cx, cy = rx + (rw - cw) / 2, ry
    else:                          # overlay is taller: trim top and bottom
        cw, ch = rw, rw / aspect
        cx, cy = rx, ry + (rh - ch) / 2
    bottom_h = 1920 - top_h
    game_h = src_h
    game_w = min(src_w, game_h * 1080 / bottom_h)
    gx = (src_w - game_w) / 2
    # gameplay stays dead centre so his point of view is in the middle
    return {
        "cam": (_even(cw), _even(ch), _even(cx), _even(cy)),
        "game": (_even(game_w), _even(game_h), _even(gx), 0),
        "top_h": top_h,
        "bottom_h": bottom_h,
    }


def face_in_region(path: Path, region: list, times: list, src_w: int, src_h: int) -> bool:
    """True if a face shows up inside the webcam area in most of the given frames.
    Used per clip, because streamers move, stand up or hide their webcam for cutscenes and menus."""
    try:
        import cv2
        front = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        side = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
    except Exception:
        return True  # can't check, so trust the configured position
    x, y = int(region[0] * src_w), int(region[1] * src_h)
    w, h = int(region[2] * src_w), int(region[3] * src_h)
    hits = seen = 0
    with tempfile.TemporaryDirectory() as tmp:
        for i, t in enumerate(times):
            img = Path(tmp) / f"c{i}.jpg"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{t:.1f}", "-i", str(path), "-frames:v", "1",
                 "-vf", f"crop={w}:{h}:{x}:{y},scale={w * 3}:-2", "-y", str(img)],
                capture_output=True,
            )
            frame = cv2.imread(str(img))
            if frame is None:
                continue
            seen += 1
            gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            if any(len(c.detectMultiScale(im, 1.1, 4, minSize=(60, 60)))
                   for c, im in ((front, gray), (side, gray), (side, cv2.flip(gray, 1)))):
                hits += 1
    return seen == 0 or hits * 2 > seen


def face_center_x(path: Path, times: list, src_w: int) -> float | None:
    """Horizontal centre (0-1) of the biggest face at the given times, for full-screen crops."""
    try:
        import cv2
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    except Exception:
        return None
    xs = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, t in enumerate(times):
            img = Path(tmp) / f"x{i}.jpg"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{t:.1f}", "-i", str(path),
                            "-frames:v", "1", "-vf", "scale=640:-2", "-y", str(img)], capture_output=True)
            frame = cv2.imread(str(img))
            if frame is None:
                continue
            faces = cascade.detectMultiScale(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), 1.1, 6, minSize=(40, 40))
            if len(faces):
                x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
                xs.append((x + w / 2) / 640)
    if not xs:
        return None
    xs.sort()
    return xs[len(xs) // 2]


YUNET = Path(__file__).resolve().parent.parent / "assets" / "models" / "face_yunet.onnx"


def _yunet():
    """Modern face detector (much better than Haar on IRL angles and lighting), if its model is installed."""
    try:
        import cv2
        if YUNET.exists() and hasattr(cv2, "FaceDetectorYN"):
            return cv2.FaceDetectorYN.create(str(YUNET), "", (640, 360), 0.6, 0.3, 50)
    except Exception:
        pass
    return None


def face_track(path: Path, start: float, end: float, step: float = 0.5) -> list:
    """Follows the main face through a clip (moving IRL cameras): [(seconds from clip start, centre 0-1)].
    Sticks to the face nearest the last one, so a friend walking into shot doesn't steal the crop."""
    try:
        import cv2
        front = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        side = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
    except Exception:
        return []
    yunet = _yunet()
    raw = []
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{start:.2f}", "-t", f"{end - start:.2f}",
                        "-i", str(path), "-vf", f"fps={1 / step},scale=640:-2", "-y", f"{tmp}/f%04d.jpg"],
                       capture_output=True)
        for i, img in enumerate(sorted(Path(tmp).glob("f*.jpg"))):
            frame = cv2.imread(str(img))
            if frame is None:
                continue
            found = []
            if yunet is not None:
                h0, w0 = frame.shape[:2]
                yunet.setInputSize((w0, h0))
                _, faces = yunet.detect(frame)
                for f in faces if faces is not None else []:
                    x, y, w, h = f[:4]
                    found.append(((x + w / 2) / w0, w * h))
            else:
                gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
                for c, im, flip in ((front, gray, False), (side, gray, False), (side, cv2.flip(gray, 1), True)):
                    for (x, y, w, h) in c.detectMultiScale(im, 1.1, 5, minSize=(36, 36)):
                        cx = (x + w / 2) / 640
                        found.append((1 - cx if flip else cx, w * h))
            raw.append((i * step, found))
    if not any(f for _, f in raw):
        return []
    # Start from the biggest face seen early on, then follow the nearest face each step.
    first = next(f for _, f in raw if f)
    pos = max(first, key=lambda f: f[1])[0]
    track = []
    for t, found in raw:
        if found:
            near = min(found, key=lambda f: abs(f[0] - pos))
            if abs(near[0] - pos) < 0.35:
                pos = near[0]
        track.append((t, pos))
    # Smooth: median of 5 then average of 3, so the camera glides instead of jittering.
    xs = [x for _, x in track]
    med = [sorted(xs[max(0, i - 2):i + 3])[len(xs[max(0, i - 2):i + 3]) // 2] for i in range(len(xs))]
    avg = [sum(med[max(0, i - 1):i + 2]) / len(med[max(0, i - 1):i + 2]) for i in range(len(med))]
    return [(t, round(x, 4)) for (t, _), x in zip(track, avg)]


def fill_crop(cx: float | None, track: list | None = None) -> dict:
    """Full-screen 9:16 crop, following the streamer's face when we know where it is."""
    if track and cx is None:
        cx = sorted(x for _, x in track)[len(track) // 2]
    return {"mode": "fill", "cx": 0.5 if cx is None else min(max(cx, 0.0), 1.0), "track": track or []}
