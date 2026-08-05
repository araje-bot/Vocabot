"""USB webcam capture for the ESP32 camera-test live view.

Uses Picamera2 (works with the Logitech C270 via UVC). Keeps one latest
JPEG in memory so GET /camera.jpg stays fast for the ESP32.
"""

from __future__ import annotations

import io
import threading
import time

from PIL import Image

FRAME_W = 320
FRAME_H = 190
JPEG_QUALITY = 35
IDLE_STOP_SEC = 60.0
CAPTURE_INTERVAL_SEC = 0.08  # ~12 fps capture; ESP32 polls slower

_lock = threading.Lock()
_cam = None
_thread: threading.Thread | None = None
_stop = threading.Event()
_latest_jpeg = b""
_frame_seq = 0  # bumped on every new frame -- lets streamers skip re-sending
_last_fetch_at = 0.0
_streaming = False
_error: str | None = None


def status() -> dict:
    with _lock:
        return {
            "ok": _error is None,
            "streaming": _streaming,
            "jpeg_bytes": len(_latest_jpeg),
            "error": _error,
        }


def _import_picamera2():
    try:
        from picamera2 import Picamera2

        return Picamera2
    except ImportError:
        import sys

        for path in (
            "/usr/lib/python3/dist-packages",
            "/usr/local/lib/python3.13/dist-packages",
            "/usr/local/lib/python3.12/dist-packages",
            "/usr/local/lib/python3.11/dist-packages",
        ):
            if path not in sys.path:
                sys.path.append(path)
        from picamera2 import Picamera2

        return Picamera2


def start() -> tuple[bool, str | None]:
    """Open the camera and start the capture thread. Idempotent."""
    global _cam, _thread, _streaming, _error, _last_fetch_at
    with _lock:
        if _streaming and _thread is not None and _thread.is_alive():
            _last_fetch_at = time.time()
            return True, None
        _error = None
        _stop.clear()
        try:
            Picamera2 = _import_picamera2()

            cam = Picamera2(0)
            # USB webcams (C270) often prefer MJPEG; still config worked in testing.
            try:
                config = cam.create_preview_configuration(
                    main={"size": (FRAME_W, FRAME_H), "format": "RGB888"}
                )
                cam.configure(config)
            except Exception:
                config = cam.create_still_configuration(main={"size": (FRAME_W, FRAME_H)})
                cam.configure(config)
            cam.start()
            time.sleep(0.3)
            _cam = cam
        except Exception as exc:
            _error = str(exc)
            _cam = None
            _streaming = False
            return False, _error

        _streaming = True
        _last_fetch_at = time.time()
        _thread = threading.Thread(target=_capture_loop, name="camera-capture", daemon=True)
        _thread.start()
        return True, None


def stop() -> None:
    """Stop capture and release the webcam."""
    global _cam, _thread, _streaming, _latest_jpeg
    _stop.set()
    t = _thread
    if t is not None and t.is_alive():
        t.join(timeout=3.0)
    with _lock:
        cam = _cam
        _cam = None
        _thread = None
        _streaming = False
        _latest_jpeg = b""
    if cam is not None:
        try:
            cam.stop()
        except Exception:
            pass
        try:
            cam.close()
        except Exception:
            pass


def get_jpeg() -> bytes | None:
    """Return the latest JPEG bytes, or None if not ready."""
    global _last_fetch_at
    ok, err = start()
    if not ok:
        return None
    with _lock:
        _last_fetch_at = time.time()
        data = _latest_jpeg
    return data or None


def get_frame_seq() -> int:
    """Bumps whenever a new frame lands -- lets a streamer wait for change
    instead of re-sending an unchanged frame."""
    with _lock:
        return _frame_seq


def touch_fetch() -> None:
    """Mark the camera as actively wanted without pulling a frame (keeps
    the idle-timeout capture thread alive for a long-lived stream)."""
    global _last_fetch_at
    start()
    with _lock:
        _last_fetch_at = time.time()


def _capture_loop() -> None:
    global _latest_jpeg, _frame_seq, _streaming, _error, _cam, _thread
    while not _stop.is_set():
        # Auto-stop if nobody has fetched a frame recently.
        with _lock:
            idle = time.time() - _last_fetch_at
            cam = _cam
        if idle > IDLE_STOP_SEC:
            break
        if cam is None:
            break
        try:
            arr = cam.capture_array("main")
            # Picamera2 RGB888 arrays are sometimes HxWx3 already.
            img = Image.fromarray(arr).convert("RGB")
            if img.size != (FRAME_W, FRAME_H):
                img = img.resize((FRAME_W, FRAME_H))
            buf = io.BytesIO()
            # optimize=True costs CPU and increases latency; keep encoding cheap.
            img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=False)
            jpeg = buf.getvalue()
            with _lock:
                _latest_jpeg = jpeg
                _frame_seq += 1
        except Exception as exc:
            with _lock:
                _error = str(exc)
            time.sleep(0.5)
            continue
        time.sleep(CAPTURE_INTERVAL_SEC)

    # Idle timeout or stop — release hardware.
    with _lock:
        cam = _cam
        _cam = None
        _streaming = False
        _thread = None
    if cam is not None:
        try:
            cam.stop()
        except Exception:
            pass
        try:
            cam.close()
        except Exception:
            pass
