"""Receives the XIAO ESP32S3's PDM mic audio over a dedicated TCP socket
(separate from the camera's UART-to-CYD link and separate from Flask).

The XIAO streams raw 16kHz 16-bit mono PCM continuously once connected.
This just accepts the connection and buffers incoming bytes; speech_input.py
reads from that buffer the same way it used to read from an `arecord`
subprocess's stdout, so the ASR code above it didn't need to change.
"""

from __future__ import annotations

import logging
import queue
import socket
import threading
import time

log = logging.getLogger("xiao_mic")

PORT = 5555
_lock = threading.Lock()
_conn: socket.socket | None = None
_last_data_at = 0.0
_audio_q: "queue.Queue[bytes]" = queue.Queue(maxsize=200)
_server_started = False


def is_connected() -> bool:
    with _lock:
        return _conn is not None and (time.time() - _last_data_at) < 5.0


def _handle_client(conn: socket.socket, addr) -> None:
    global _conn, _last_data_at
    log.info("xiao_mic: client connected from %s", addr)
    with _lock:
        _conn = conn
    try:
        while True:
            data = conn.recv(4096)
            if not data:
                break
            with _lock:
                _last_data_at = time.time()
            try:
                _audio_q.put_nowait(data)
            except queue.Full:
                try:
                    _audio_q.get_nowait()  # drop oldest -- keep it near-live
                except queue.Empty:
                    pass
                try:
                    _audio_q.put_nowait(data)
                except queue.Full:
                    pass
    except Exception as exc:
        log.warning("xiao_mic: client error: %s", exc)
    finally:
        with _lock:
            if _conn is conn:
                _conn = None
        conn.close()
        log.info("xiao_mic: client disconnected")


def _server_loop() -> None:
    global _conn
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PORT))
    srv.listen(1)
    log.info("xiao_mic: listening on :%d", PORT)
    while True:
        conn, addr = srv.accept()
        # Only one XIAO connection should ever be active. srv.listen(1) only
        # limits the PENDING queue, not concurrently accepted connections --
        # without this, a reconnect (e.g. after a WiFi hiccup) would leave
        # the old handler thread still running alongside the new one, both
        # writing into the same queue and interleaving audio from two
        # different sessions. Close the previous connection out first.
        with _lock:
            old = _conn
            _conn = conn
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        with _audio_q.mutex:
            _audio_q.queue.clear()
        threading.Thread(target=_handle_client, args=(conn, addr), daemon=True).start()


def start_server() -> None:
    global _server_started
    if _server_started:
        return
    _server_started = True
    threading.Thread(target=_server_loop, daemon=True).start()


def read(timeout: float = 0.3) -> bytes:
    """Return the next chunk of PCM bytes, or b"" if nothing arrived in time."""
    try:
        return _audio_q.get(timeout=timeout)
    except queue.Empty:
        return b""


def drain() -> None:
    """Discard whatever's buffered -- call before starting a fresh listen."""
    with _audio_q.mutex:
        _audio_q.queue.clear()
