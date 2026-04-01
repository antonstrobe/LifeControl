import os
import time
import threading
import sys
import urllib.request
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple, List

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template, request, send_file, send_from_directory

def bundle_dir() -> Path:
    if getattr(sys, "frozen", False):
        bundle_path = getattr(sys, "_MEIPASS", None)
        if bundle_path:
            return Path(bundle_path)
    return Path(__file__).resolve().parent


def runtime_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BUNDLE_DIR = bundle_dir()
APP_ROOT = runtime_dir()


def data_root() -> Path:
    override = os.environ.get("LIFECONTROL_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if getattr(sys, "frozen", False):
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            return Path(local_appdata) / "LifeControl" / "data"
    return APP_ROOT / "data"


DATA_DIR = data_root()
VIDEO_DIR = DATA_DIR / "videos"
ALERTS_DIR = DATA_DIR / "alerts"
ICON_PATH = APP_ROOT / "icon.ico"

CAMERA_COUNT = 4
DEFAULT_THRESHOLD = 10.0
STREAM_FPS = 12
MIN_AREA = 900
ALERT_LIMIT = 50
APP_PORT = 5000
ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".m4v", ".webm"}

app = Flask(
    __name__,
    static_folder=str(BUNDLE_DIR / "static"),
    template_folder=str(BUNDLE_DIR / "templates"),
)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


def ensure_dirs() -> None:
    ALERTS_DIR.mkdir(parents=True, exist_ok=True)
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    for cam_id in range(CAMERA_COUNT):
        (VIDEO_DIR / f"cam{cam_id}").mkdir(parents=True, exist_ok=True)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def maybe_open_browser() -> None:
    should_open = getattr(sys, "frozen", False) or os.environ.get("APP_OPEN_BROWSER") == "1"
    if not should_open:
        return

    def _open_when_ready() -> None:
        url = f"http://127.0.0.1:{APP_PORT}"
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"{url}/api/status", timeout=1):
                    webbrowser.open(url)
                    return
            except Exception:
                time.sleep(0.25)

    threading.Thread(target=_open_when_ready, daemon=True).start()


def get_upload_extension(filename: str) -> Optional[str]:
    suffix = Path(filename or "").suffix.lower()
    if suffix in ALLOWED_VIDEO_EXTENSIONS:
        return suffix
    return None


def build_uploaded_video_path(cam_id: int, filename: str) -> Optional[Path]:
    extension = get_upload_extension(filename)
    if extension is None:
        return None
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    token = os.urandom(4).hex()
    dest_dir = VIDEO_DIR / f"cam{cam_id}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    return dest_dir / f"cam{cam_id}_{timestamp}_{token}{extension}"


def open_video_capture(video_path: Path) -> Optional[cv2.VideoCapture]:
    attempts = [cv2.CAP_ANY]
    if hasattr(cv2, "CAP_FFMPEG"):
        attempts.append(cv2.CAP_FFMPEG)

    for backend in attempts:
        cap = cv2.VideoCapture(str(video_path), backend)
        if not cap.isOpened():
            cap.release()
            continue
        ok, _ = cap.read()
        if ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            return cap
        cap.release()

    return None


def encode_jpeg(frame: np.ndarray, quality: int = 80) -> Optional[bytes]:
    ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return None
    return buf.tobytes()


def make_placeholder(text: str, size: Tuple[int, int] = (640, 360)) -> bytes:
    width, height = size
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    for y in range(height):
        val = 12 + int(30 * y / max(1, height))
        frame[y, :, :] = (val, val + 6, val + 12)
    cv2.putText(
        frame,
        text,
        (int(width * 0.06), int(height * 0.55)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.8,
        (220, 220, 230),
        2,
        cv2.LINE_AA,
    )
    return encode_jpeg(frame) or b""


@dataclass
class Alert:
    alert_id: str
    camera_id: int
    created_at: float
    video_time: float
    pos: Tuple[int, int]
    image_name: str


alerts: List[Alert] = []
alerts_lock = threading.Lock()


def add_alert(camera_id: int, video_time: float, pos: Tuple[int, int], frame: np.ndarray) -> Alert:
    alert_id = f"cam{camera_id}_{int(time.time())}_{os.urandom(3).hex()}"
    image_name = f"{alert_id}.jpg"
    image_path = ALERTS_DIR / image_name

    alert_frame = frame.copy()
    cv2.circle(alert_frame, pos, 16, (0, 120, 255), 3)
    cv2.circle(alert_frame, pos, 4, (255, 255, 255), -1)
    cv2.putText(
        alert_frame,
        "LAST SEEN",
        (max(10, pos[0] - 70), max(30, pos[1] - 20)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (0, 120, 255),
        2,
        cv2.LINE_AA,
    )
    cv2.imwrite(str(image_path), alert_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])

    alert = Alert(
        alert_id=alert_id,
        camera_id=camera_id,
        created_at=time.time(),
        video_time=video_time,
        pos=pos,
        image_name=image_name,
    )

    with alerts_lock:
        alerts.insert(0, alert)
        while len(alerts) > ALERT_LIMIT:
            removed = alerts.pop()
            try:
                (ALERTS_DIR / removed.image_name).unlink(missing_ok=True)
            except OSError:
                pass

    return alert


class CameraProcessor:
    def __init__(self, cam_id: int):
        self.cam_id = cam_id
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

        self.threshold_seconds = DEFAULT_THRESHOLD
        self.video_path: Optional[str] = None
        self.video_name: Optional[str] = None
        self.cap: Optional[cv2.VideoCapture] = None
        self.state = "idle"
        self.fps = 0.0
        self.frame_index = 0
        self.video_time = 0.0
        self.last_seen_time: Optional[float] = None
        self.last_seen_pos: Optional[Tuple[int, int]] = None
        self.last_seen_frame: Optional[np.ndarray] = None
        self.last_alert_id: Optional[str] = None
        self.alert_active = False
        self.frame_size = (640, 360)
        self.latest_jpeg = make_placeholder("Load video")
        self.bg_subtractor = cv2.createBackgroundSubtractorMOG2(
            history=200, varThreshold=25, detectShadows=True
        )

        self.thread.start()

    def load(self, video_path: Path) -> Tuple[bool, str]:
        if not video_path.exists():
            return False, "Файл не найден"

        cap = open_video_capture(video_path)
        if cap is None:
            return False, "Не удалось открыть видео. Проверьте формат или кодек файла."

        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 640)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 360)

        with self.lock:
            if self.cap is not None:
                try:
                    self.cap.release()
                except Exception:
                    pass
            self.cap = cap
            self.video_path = str(video_path)
            self.video_name = video_path.name
            self.fps = fps
            self.frame_index = 0
            self.video_time = 0.0
            self.last_seen_time = None
            self.last_seen_pos = None
            self.last_seen_frame = None
            self.last_alert_id = None
            self.alert_active = False
            self.state = "paused"
            self.frame_size = (width, height)
            self.bg_subtractor = cv2.createBackgroundSubtractorMOG2(
                history=200, varThreshold=25, detectShadows=True
            )
            self.latest_jpeg = make_placeholder("Ready to play", self.frame_size)

        return True, ""

    def play(self) -> Tuple[bool, str]:
        with self.lock:
            if self.cap is None:
                return False, "Видео не загружено"
            if self.state == "ended":
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                self.frame_index = 0
                self.video_time = 0.0
                self.last_seen_time = None
                self.last_seen_pos = None
                self.last_seen_frame = None
                self.last_alert_id = None
                self.alert_active = False
                self.bg_subtractor = cv2.createBackgroundSubtractorMOG2(
                    history=200, varThreshold=25, detectShadows=True
                )
            self.state = "playing"
        return True, ""

    def pause(self) -> None:
        with self.lock:
            if self.state == "playing":
                self.state = "paused"

    def set_threshold(self, seconds: float) -> None:
        with self.lock:
            self.threshold_seconds = max(1.0, float(seconds))
            self.alert_active = False

    def get_latest_frame(self) -> bytes:
        with self.lock:
            return self.latest_jpeg or make_placeholder("No frame", self.frame_size)

    def status(self) -> dict:
        with self.lock:
            return {
                "id": self.cam_id,
                "state": self.state,
                "video_loaded": self.cap is not None,
                "video_name": self.video_name,
                "threshold": self.threshold_seconds,
                "fps": self.fps,
                "frame_index": self.frame_index,
                "video_time": self.video_time,
                "last_seen_time": self.last_seen_time,
                "last_seen_pos": self.last_seen_pos,
                "alert_active": self.alert_active,
                "last_alert_id": self.last_alert_id,
            }

    @staticmethod
    def _video_time(cap: cv2.VideoCapture, frame_index: int, fps: float) -> float:
        ms = cap.get(cv2.CAP_PROP_POS_MSEC)
        if ms > 0:
            return ms / 1000.0
        if fps > 0:
            return frame_index / fps
        return 0.0

    def _detect_person(self, frame: np.ndarray) -> Tuple[bool, Optional[Tuple[int, int]], Optional[Tuple[int, int, int, int]]]:
        fgmask = self.bg_subtractor.apply(frame)
        _, thresh = cv2.threshold(fgmask, 200, 255, cv2.THRESH_BINARY)
        thresh = cv2.medianBlur(thresh, 5)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        thresh = cv2.dilate(thresh, kernel, iterations=2)
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        if not contours:
            return False, None, None

        largest = max(contours, key=cv2.contourArea)
        area = cv2.contourArea(largest)
        if area < MIN_AREA:
            return False, None, None

        x, y, w, h = cv2.boundingRect(largest)
        cx = int(x + w / 2)
        cy = int(y + h / 2)
        return True, (cx, cy), (x, y, w, h)

    def _annotate_frame(
        self,
        frame: np.ndarray,
        detected: bool,
        pos: Optional[Tuple[int, int]],
        bbox: Optional[Tuple[int, int, int, int]],
        underwater_time: float,
        threshold: float,
        alert_active: bool,
    ) -> np.ndarray:
        output = frame.copy()
        if detected and bbox:
            x, y, w, h = bbox
            cv2.rectangle(output, (x, y), (x + w, y + h), (0, 200, 255), 2)
            if pos:
                cv2.circle(output, pos, 6, (255, 255, 255), -1)
        elif pos:
            cv2.circle(output, pos, 10, (0, 120, 255), 2)

        text_color = (220, 220, 230)
        cv2.rectangle(output, (10, 10), (330, 110), (10, 10, 10), -1)
        cv2.rectangle(output, (10, 10), (330, 110), (80, 80, 90), 1)

        cv2.putText(
            output,
            f"Cam {self.cam_id + 1} | {self.state.upper()}",
            (20, 35),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            text_color,
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            output,
            f"Underwater: {underwater_time:0.1f}s / {threshold:0.1f}s",
            (20, 60),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            text_color,
            1,
            cv2.LINE_AA,
        )
        status_label = "ALERT" if alert_active else "TRACKING"
        status_color = (0, 80, 200) if alert_active else (0, 160, 110)
        cv2.putText(
            output,
            status_label,
            (20, 85),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            status_color,
            2,
            cv2.LINE_AA,
        )
        return output

    def _loop(self) -> None:
        next_frame_time = time.time()
        while not self.stop_event.is_set():
            with self.lock:
                state = self.state
                cap = self.cap
                fps = self.fps if self.fps > 0 else 25.0

            if state != "playing" or cap is None:
                time.sleep(0.05)
                continue

            now = time.time()
            if now < next_frame_time:
                time.sleep(next_frame_time - now)

            ret, frame = cap.read()
            if not ret:
                with self.lock:
                    self.state = "ended"
                continue

            frame_index = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
            video_time = self._video_time(cap, frame_index, fps)

            detected, pos, bbox = self._detect_person(frame)
            with self.lock:
                threshold = self.threshold_seconds
                last_seen_time = self.last_seen_time
                last_seen_pos = self.last_seen_pos
                last_seen_frame = self.last_seen_frame

                if detected and pos:
                    self.last_seen_time = video_time
                    self.last_seen_pos = pos
                    self.last_seen_frame = frame.copy()
                    self.alert_active = False
                    last_seen_time = self.last_seen_time
                    last_seen_pos = self.last_seen_pos
                else:
                    if last_seen_time is not None:
                        underwater = video_time - last_seen_time
                        if underwater >= threshold and not self.alert_active:
                            if last_seen_frame is not None and last_seen_pos is not None:
                                alert = add_alert(self.cam_id, video_time, last_seen_pos, last_seen_frame)
                                self.last_alert_id = alert.alert_id
                            self.alert_active = True

                alert_active = self.alert_active

            underwater_time = 0.0
            if last_seen_time is not None:
                underwater_time = max(0.0, video_time - last_seen_time)

            annotated = self._annotate_frame(
                frame,
                detected,
                last_seen_pos,
                bbox,
                underwater_time,
                threshold,
                alert_active,
            )

            jpeg = encode_jpeg(annotated)
            with self.lock:
                if jpeg:
                    self.latest_jpeg = jpeg
                self.frame_index = frame_index
                self.video_time = video_time

            next_frame_time = time.time() + (1.0 / fps)


ensure_dirs()

cameras = {cam_id: CameraProcessor(cam_id) for cam_id in range(CAMERA_COUNT)}


@app.route("/")
def index():
    return render_template(
        "index.html",
        camera_count=CAMERA_COUNT,
        default_threshold=DEFAULT_THRESHOLD,
    )


@app.route("/api/status")
def api_status():
    camera_states = [cameras[cam_id].status() for cam_id in range(CAMERA_COUNT)]
    with alerts_lock:
        alerts_payload = [
            {
                "id": alert.alert_id,
                "camera_id": alert.camera_id,
                "video_time": alert.video_time,
                "timestamp": datetime.fromtimestamp(alert.created_at).strftime("%Y-%m-%d %H:%M:%S"),
                "image_url": f"/alerts/{alert.image_name}",
            }
            for alert in alerts[:20]
        ]

    return jsonify(
        {
            "server_time": now_str(),
            "cameras": camera_states,
            "alerts": alerts_payload,
            "alerts_total": len(alerts),
        }
    )


@app.route("/api/camera/<int:cam_id>/upload", methods=["POST"])
def api_upload(cam_id: int):
    if cam_id not in cameras:
        return jsonify({"ok": False, "error": "Камера не найдена"}), 404

    file = request.files.get("video")
    if not file or not file.filename:
        return jsonify({"ok": False, "error": "Файл не выбран"}), 400

    dest_path = build_uploaded_video_path(cam_id, file.filename)
    if dest_path is None:
        return jsonify({"ok": False, "error": "Поддерживаются только видео: mp4, mov, avi, mkv, m4v, webm"}), 400

    file.save(str(dest_path))

    ok, error = cameras[cam_id].load(dest_path)
    if not ok:
        try:
            dest_path.unlink(missing_ok=True)
        except OSError:
            pass
        return jsonify({"ok": False, "error": error}), 400

    return jsonify({"ok": True, "filename": dest_path.name})


@app.route("/api/camera/<int:cam_id>/play", methods=["POST"])
def api_play(cam_id: int):
    if cam_id not in cameras:
        return jsonify({"ok": False, "error": "Камера не найдена"}), 404

    ok, error = cameras[cam_id].play()
    if not ok:
        return jsonify({"ok": False, "error": error}), 400
    return jsonify({"ok": True})


@app.route("/api/camera/<int:cam_id>/pause", methods=["POST"])
def api_pause(cam_id: int):
    if cam_id not in cameras:
        return jsonify({"ok": False, "error": "Камера не найдена"}), 404

    cameras[cam_id].pause()
    return jsonify({"ok": True})


@app.route("/api/camera/<int:cam_id>/threshold", methods=["POST"])
def api_threshold(cam_id: int):
    if cam_id not in cameras:
        return jsonify({"ok": False, "error": "Камера не найдена"}), 404

    payload = request.get_json(silent=True) or {}
    seconds = payload.get("seconds")
    if seconds is None:
        return jsonify({"ok": False, "error": "Не указано время"}), 400

    try:
        seconds_value = float(seconds)
    except (ValueError, TypeError):
        return jsonify({"ok": False, "error": "Некорректное время"}), 400

    cameras[cam_id].set_threshold(seconds_value)
    return jsonify({"ok": True, "seconds": seconds_value})


@app.route("/api/camera/<int:cam_id>/stream")
def api_stream(cam_id: int):
    if cam_id not in cameras:
        return Response(status=404)

    def generate():
        while True:
            frame = cameras[cam_id].get_latest_frame()
            if not frame:
                frame = make_placeholder("No frame")
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n"
                b"Content-Length: "
                + str(len(frame)).encode("utf-8")
                + b"\r\n\r\n"
                + frame
                + b"\r\n"
            )
            time.sleep(1.0 / STREAM_FPS)

    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/favicon.ico")
def favicon():
    if ICON_PATH.exists():
        return send_file(ICON_PATH, mimetype="image/vnd.microsoft.icon")
    return Response(status=404)


@app.route("/alerts/<path:filename>")
def alert_image(filename: str):
    return send_from_directory(ALERTS_DIR, filename)


if __name__ == "__main__":
    maybe_open_browser()
    app.run(host="0.0.0.0", port=APP_PORT, debug=False, threaded=True)
