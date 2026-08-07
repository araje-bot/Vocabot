"""
Offline speech capture for the desk-companion Pi.

Uses ALSA (arecord) — fully local, two recognizers with different jobs:

  * Vosk (small graph model) streams LIVE partial captions to the display
    while the user is still talking.
  * Whisper base.en transcribes the finished clip for the ACCURATE final
    text (faster-whisper in-process when available — ~1x realtime on this
    Pi 4 — falling back to the whisper.cpp CLI, ~2x slower).

Desk mic placement (webcam mic on desk, user seated):
  Ideal:  15–30 cm (6–12 in)
  OK:     30–45 cm (12–18 in)
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import struct
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Callable

log = logging.getLogger("speech_input")

try:
    import xiao_mic
except ImportError:
    xiao_mic = None

# Empty default = autodetect. USB sound-card numbers shuffle between boots,
# so a hard-coded "plughw:N,0" silently breaks after a reboot.
MIC_DEVICE = os.environ.get("MIC_DEVICE", "")
SAMPLE_RATE = 16000

WHISPER_BIN = Path(os.environ.get(
    "WHISPER_BIN", str(Path.home() / "whisper.cpp/build/bin/whisper-cli"),
))
WHISPER_MODEL = Path(os.environ.get(
    "WHISPER_MODEL", str(Path.home() / "whisper.cpp/models/ggml-base.en.bin"),
))
WHISPER_TIMEOUT_SEC = float(os.environ.get("WHISPER_TIMEOUT_SEC", "30"))
FASTER_WHISPER_MODEL = os.environ.get("FASTER_WHISPER_MODEL", "tiny.en")
WHISPER_LIVE_CORRECT = os.environ.get("WHISPER_LIVE_CORRECT", "0") == "1"

# Live-caption model (accuracy doesn't matter much here, latency does).
VOSK_MODEL_DIR = Path(os.environ.get(
    "VOSK_MODEL_DIR", str(Path.home() / "vosk-model-en-us-0.22-lgraph"),
))

RECORD_SECONDS = float(os.environ.get("RECORD_SECONDS", "7"))

_mic_lock = threading.Lock()
_mic_cache = {"dev": "", "at": 0.0}
_fw_model = None       # faster-whisper instance, False = tried and failed
_fw_lock = threading.Lock()
_vosk_model = None     # vosk instance, False = tried and failed


_XIAO_MIC_ENABLED = os.environ.get("XIAO_MIC_ENABLED", "0") == "1"


def using_xiao_mic() -> bool:
    """True only when the XIAO network mic is both wired in AND explicitly
    enabled via XIAO_MIC_ENABLED=1. Default is off -- a USB mic plugged
    into the Pi is the normal ALSA capture path (ChunkSource falls through
    to arecord below), and the XIAO's mic (flaky under Pi USB power) is
    opt-in only. The XIAO's camera is unaffected either way -- that's a
    separate UART link, not gated by this."""
    return _XIAO_MIC_ENABLED and xiao_mic is not None


class _ChunkSource:
    """Raw 16kHz 16-bit mono PCM, from either an `arecord` subprocess or the
    XIAO's network mic buffer -- callers just read chunks, they don't care
    which. Chunk sizes from the XIAO vary (whatever arrived over the
    socket); `read()` on the arecord path takes an explicit size, on the
    XIAO path it's ignored and whatever's queued is returned instead.

    Raises RuntimeError if the XIAO mic is the only source and it isn't
    connected within a short grace window -- better to surface "mic not
    connected" clearly than to silently capture nothing from a fallback
    device that no longer physically exists.
    """

    def __init__(self):
        self.use_xiao = using_xiao_mic()
        self.proc: subprocess.Popen | None = None
        if self.use_xiao:
            # A brief disconnect (WiFi hiccup, reconnect cycle) shouldn't
            # instantly fail the session -- give it a couple seconds.
            if not xiao_mic.is_connected():
                wait_start = time.time()
                while not xiao_mic.is_connected() and time.time() - wait_start < 3.0:
                    time.sleep(0.2)
                if not xiao_mic.is_connected():
                    raise RuntimeError("XIAO mic not connected")
            xiao_mic.drain()
            log.info("mic source: XIAO network mic")
        else:
            self.proc = subprocess.Popen(
                [
                    "arecord", "-D", mic_device(), "-q", "-t", "raw",
                    "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
            log.info("mic source: arecord on %s", mic_device())

    def read(self, size_hint: int) -> bytes:
        if self.use_xiao:
            return xiao_mic.read(timeout=0.5)
        if self.proc is None or self.proc.stdout is None:
            return b""
        return self.proc.stdout.read(size_hint)

    def close(self):
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1)
            except Exception:
                self.proc.kill()


def mic_device() -> str:
    if MIC_DEVICE:
        return MIC_DEVICE
    now = time.time()
    if _mic_cache["dev"] and now - _mic_cache["at"] < 30:
        return _mic_cache["dev"]
    dev = "plughw:1,0"
    try:
        out = subprocess.run(
            ["arecord", "-l"], capture_output=True, text=True, timeout=5
        ).stdout
        cards = re.findall(r"card (\d+): (\S+) \[[^\]]*\], device (\d+):", out)
        if cards:
            usb = [c for c in cards if re.search(r"webcam|usb|mic|camera", c[1], re.I)]
            card, _name, devno = (usb or cards)[0]
            dev = f"plughw:{card},{devno}"
    except Exception as exc:
        log.warning("mic autodetect failed, using %s: %s", dev, exc)
    _mic_cache.update(dev=dev, at=now)
    return dev


def model_path() -> Path:
    return WHISPER_MODEL


def model_ready() -> bool:
    return (WHISPER_BIN.is_file() and WHISPER_MODEL.is_file()) or _get_fast_whisper() is not None


def _get_fast_whisper():
    """In-process Whisper (ctranslate2) — about twice as fast as the CLI here."""
    global _fw_model
    if _fw_model is not None:
        return _fw_model or None
    with _fw_lock:
        if _fw_model is None:
            try:
                from faster_whisper import WhisperModel

                _fw_model = WhisperModel(
                    FASTER_WHISPER_MODEL, device="cpu",
                    compute_type="int8", cpu_threads=4,
                )
                log.info("faster-whisper loaded: %s", FASTER_WHISPER_MODEL)
            except Exception as exc:
                log.warning("faster-whisper unavailable, will use whisper-cli: %s", exc)
                _fw_model = False
    return _fw_model or None


def _get_vosk():
    """Vosk is only used for live captions while recording; final text is Whisper's."""
    global _vosk_model
    if _vosk_model is not None:
        return _vosk_model or None
    try:
        from vosk import Model

        if not VOSK_MODEL_DIR.is_dir():
            raise FileNotFoundError(f"no Vosk model at {VOSK_MODEL_DIR}")
        _vosk_model = Model(str(VOSK_MODEL_DIR))
        log.info("vosk loaded for live captions: %s", VOSK_MODEL_DIR.name)
    except Exception as exc:
        log.warning("vosk unavailable — no live captions: %s", exc)
        _vosk_model = False
    return _vosk_model or None


def preload_models():
    """Warm both recognizers in the background at app start."""
    def _warm():
        _get_vosk()
        _get_fast_whisper()

    threading.Thread(target=_warm, daemon=True).start()


def gate_settings() -> dict:
    return {
        "desk_range_cm": "15-45",
        "desk_range_in": "6-18",
        "record_seconds": RECORD_SECONDS,
    }


def display_safe(text: str, limit: int = 220) -> str:
    """Sanitize for ESP32 JSON display (no raw double-quotes)."""
    text = (text or "").replace('"', "'").replace("\\", " ")
    text = " ".join(text.split())
    return text[:limit] if len(text) > limit else text


def _rms(chunk: bytes) -> float:
    """AC RMS -- the DC offset (mean) is subtracted first. Some mic sources
    (the XIAO's PDM capture, notably) sit at a constant nonzero baseline
    even during true silence; raw RMS on that is dominated by the offset
    and barely moves when someone actually speaks, which silently breaks
    any voice-activity detection built on it. Measuring the variation
    around the chunk's own mean instead is robust to whatever baseline a
    given mic has."""
    import math

    count = len(chunk) // 2
    if not count:
        return 0.0
    samples = struct.unpack("<" + "h" * count, chunk)
    mean = sum(samples) / count
    return math.sqrt(sum((s - mean) ** 2 for s in samples) / count)


class _DCBlocker:
    """One-pole DC-blocking filter (y[n] = x[n] - x[n-1] + R*y[n-1]).

    _rms() already removes DC offset for the auto-stop timing calculation,
    but that correction never touched the actual audio handed to Vosk/
    Whisper -- it was raw the whole way through. Checked directly on a real
    saved phrase: the waveform swung +0.28/-0.73 (should be roughly
    symmetric around 0), i.e. a real bias eating a large chunk of the
    available dynamic range before ASR ever sees it. R close to 1 keeps the
    cutoff far below speech frequencies -- this removes DC/near-DC drift
    without touching the audible signal. Stateful across chunks (unlike a
    per-chunk mean subtraction) so there's no discontinuity at chunk
    boundaries."""

    def __init__(self, r: float = 0.995):
        self.r = r
        self.prev_x = 0.0
        self.prev_y = 0.0

    def process(self, chunk: bytes) -> bytes:
        count = len(chunk) // 2
        if not count:
            return chunk
        samples = struct.unpack("<" + "h" * count, chunk)
        out = [0] * count
        x1, y1 = self.prev_x, self.prev_y
        for i, x in enumerate(samples):
            y = x - x1 + self.r * y1
            out[i] = int(max(-32768, min(32767, y)))
            x1, y1 = x, y
        self.prev_x, self.prev_y = x1, y1
        return struct.pack("<" + "h" * count, *out)


def _mic_card() -> str:
    # mic_device() looks like "plughw:3,0" or "hw:3,0" -- extract the card number.
    try:
        return mic_device().split(":", 1)[1].split(",", 1)[0]
    except IndexError:
        return "0"


def boost_mic_gain():
    card = _mic_card()
    for args in (
        ["amixer", "-c", card, "set", "Mic", "100%", "unmute"],
        ["amixer", "-c", card, "set", "Capture", "100%", "cap"],
        # AGC constantly hunts to normalize gain -- on this USB mic that
        # made the noise floor jump around unpredictably (measured up to
        # ~750 RMS on pure silence with it on), which kept resetting the
        # auto-stop silence timer and let sessions run for minutes without
        # ever stopping on their own. A fixed gain is steadier.
        ["amixer", "-c", card, "set", "Auto Gain Control", "off"],
    ):
        try:
            subprocess.run(args, capture_output=True, timeout=3)
        except Exception:
            pass


def record_wav(path: Path, seconds: float = 3.0, lock_timeout: float | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    dur = str(int(seconds) if seconds == int(seconds) else int(seconds + 0.999))
    cmd = [
        "arecord", "-D", mic_device(), "-q",
        "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1",
        "-d", dur, str(path),
    ]
    acquired = _mic_lock.acquire(timeout=lock_timeout) if lock_timeout is not None else _mic_lock.acquire()
    if not acquired:
        raise RuntimeError("microphone busy")
    try:
        subprocess.run(cmd, check=True, timeout=seconds + 5)
    finally:
        _mic_lock.release()
    return path


def _amplify_pcm_if_quiet(frames: bytes) -> tuple[bytes, float]:
    """Boost quiet 16-bit PCM before transcription. Returns (audio, peak-after-boost).
    Shared core for both listen_once (writes a WAV, boosts in place) and
    listen_live's per-phrase Whisper correction (has raw bytes already,
    boosts before ever touching disk)."""
    if len(frames) < 2:
        return frames, 0.0
    samples = list(struct.unpack("<" + "h" * (len(frames) // 2), frames))
    peak = max(abs(s) for s in samples) if samples else 0
    if peak < 40 or peak >= 8000:
        return frames, float(peak)
    gain = min(8.0, 6000 / peak)
    samples = [max(-32768, min(32767, int(s * gain))) for s in samples]
    peak = max(abs(s) for s in samples)
    return struct.pack("<" + "h" * len(samples), *samples), float(peak)


def _amplify_wav_if_quiet(path: Path) -> float:
    """Boost a quiet recording on disk before transcription. Returns peak RMS after boost."""
    with wave.open(str(path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    boosted, peak = _amplify_pcm_if_quiet(frames)
    if boosted is not frames:
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(boosted)
    return peak


# Whisper hallucinates sound-description tags on silence/non-speech audio
# (music, coughing, background noise) instead of returning empty text --
# a known quirk. Anything that's ENTIRELY one bracketed/parenthesized tag
# (not actual speech that merely contains a parenthetical) is noise, not
# an attempt.
_NONSPEECH_TAG_RE = re.compile(r"^[\(\[][^()\[\]]{1,60}[\)\]]$")


def _is_nonspeech_hallucination(text: str) -> bool:
    return bool(_NONSPEECH_TAG_RE.match(text.strip()))


def _transcribe_fast_whisper(path: Path) -> str | None:
    """Returns None when faster-whisper isn't usable (caller falls back to CLI)."""
    model = _get_fast_whisper()
    if model is None:
        return None
    try:
        segments, _info = model.transcribe(
            str(path), language="en", beam_size=1, vad_filter=False
        )
        return " ".join(s.text.strip() for s in segments)
    except Exception as exc:
        log.warning("faster-whisper transcribe failed, trying whisper-cli: %s", exc)
        return None


def _transcribe_whisper_cli(path: Path) -> str:
    if not (WHISPER_BIN.is_file() and WHISPER_MODEL.is_file()):
        raise FileNotFoundError(f"whisper.cpp not ready: bin={WHISPER_BIN} model={WHISPER_MODEL}")
    result = subprocess.run(
        [
            str(WHISPER_BIN), "-m", str(WHISPER_MODEL), "-f", str(path),
            "-nt", "-bs", "1", "-bo", "1", "-l", "en",
        ],
        capture_output=True,
        text=True,
        timeout=WHISPER_TIMEOUT_SEC,
    )
    if result.returncode != 0:
        log.warning("whisper-cli failed: %s", result.stderr.strip()[-300:])
        return ""
    # whisper-cli prints the transcript to stdout with a blank line before/after.
    return " ".join(line.strip() for line in result.stdout.splitlines() if line.strip())


def transcribe_wav(path: Path, on_partial: Callable[[str], None] | None = None) -> str:
    """Batch-transcribe a 16kHz mono WAV with Whisper (accurate final pass)."""
    text = _transcribe_fast_whisper(path)
    if text is None:
        text = _transcribe_whisper_cli(path)
    if _is_nonspeech_hallucination(text):
        log.info("whisper: dropping non-speech hallucination %r", text)
        return ""
    text = display_safe(text)
    if text and on_partial:
        on_partial(text)
    return text


AUTO_STOP_SILENCE_SEC = float(os.environ.get("AUTO_STOP_SILENCE_SEC", "4.0"))
# ^ Raised from 3.5s after confirmed premature cutoffs mid-sentence (log
# showed a real session ending on "...text and" -- clearly not done). This
# app is specifically for non-native speakers, who often pause longer than
# native speakers while recalling a word or forming a sentence -- 3.5s
# wasn't enough room for that, even though the mechanism itself was working
# correctly (waiting for genuine silence, just not long enough of it).
# Voice-activity detection: the threshold is CALIBRATED PER SESSION from
# the room's own noise floor, not a fixed constant.
#
# History, because the fixed-constant approach failed twice in opposite
# directions on this same hardware:
#   * 300 (tuned for the old XIAO mic) let ambient noise on the USB mic
#     constantly reset the silence timer -- sessions ran for minutes
#     without ever auto-stopping.
#   * 700 (set to clear that mic's measured ~750 noise peaks) then sat
#     ABOVE ordinary speech from even slightly away from the mic, so
#     quieter syllables read as silence and cut people off mid-sentence.
# Measured room silence on this mic spans ~30-750 RMS while speech from a
# normal distance can sit around 300-600 -- those ranges overlap, so no
# single fixed number can separate them. Calibrating against the actual
# floor each session, plus hysteresis below, is the fix.
_VOICE_CALIB_SEC = 0.6          # sample the room before trusting the threshold
_VOICE_CALIB_PERCENTILE = 30    # low percentile: robust if the user talks over calibration
_VOICE_NOISE_CEIL_PCT = 75      # upper percentile -- how loud the room gets on its own
_VOICE_NOISE_MULT = 2.2         # speech must clearly exceed the floor
_VOICE_RMS_MIN = 180.0          # never get so sensitive that hiss counts as speech
_VOICE_RMS_MAX = 900.0          # never get so deaf that normal speech is missed
# Speech has to SUSTAIN energy, not just spike once. Verified against a
# real recording of this room: isolated ambient bursts hit 665-673 RMS
# (well above any workable threshold) but never stayed there for 3
# consecutive 20ms chunks, while real speech easily does. Requiring
# persistence is what lets the threshold itself sit low enough to hear
# someone sitting slightly back from the mic -- raising the threshold
# instead (the previous approach) just made it deaf to them.
_VOICE_START_CHUNKS = 3
# Silence detection runs on a SMOOTHED energy level, not raw per-chunk RMS.
#
# Per-chunk RMS is far too spiky to threshold directly: measured against a
# real recording of this room, 52% of pure-silence chunks exceeded a
# reasonable continue-threshold, so "any loud chunk resets the timer" meant
# the timer never accumulated and the session literally never stopped.
# An exponential moving average (~100ms time constant) collapses those
# spikes while tracking sustained speech closely, which is the actual
# distinction that matters here. The threshold is set from the room's own
# upper noise percentile so it sits above how loud the room gets by itself.
_VOICE_EMA_ALPHA = 0.15
_VOICE_SILENCE_MULT = 1.45      # applied to the measured noise ceiling
# ^ 1.25 was verified insufficient: replaying the real room recording, the
# smoothed noise level still peaked at 398 against a 382 threshold, so
# noise alone kept nudging the timer. 1.45 clears the measured peak.
_VOICE_SILENCE_MIN = 220.0
_VOICE_RMS_THRESHOLD = float(os.environ.get("VOICE_RMS_THRESHOLD", "0")) or None
# ^ Set VOICE_RMS_THRESHOLD to a number to pin it and skip calibration
# entirely (debugging escape hatch); leave unset for the adaptive path.


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = int(len(ordered) * pct / 100.0)
    return ordered[min(idx, len(ordered) - 1)]


def listen_live(
    on_partial: Callable[[str], None],
    stop_event: threading.Event | None = None,
    auto_stop_silence_sec: float | None = AUTO_STOP_SILENCE_SEC,
    no_speech_timeout_sec: float | None = None,
    on_no_speech_timeout: Callable[[], None] | None = None,
) -> None:
    """Stream live captions until stop_event, OR until the user goes quiet.

    Vosk provides instant partials; each finished phrase is re-checked with
    Whisper (tiny.en) in the background so the locked-in text is accurate.

    auto_stop_silence_sec: once something has been said, a pause this long
    ends the session on its own (same as tapping Stop) -- lets the caller
    treat "went quiet" as "done speaking" without a manual stop. None
    disables auto-stop (manual stop_event only).

    no_speech_timeout_sec: a DIFFERENT check from the above -- if nothing
    has been said AT ALL within this many seconds of the session starting,
    end the session early (calling on_no_speech_timeout so the caller can
    tell "gave up, never spoke" apart from "spoke, then finished"). None
    disables this check. Learning mode uses this for its "did the user
    even attempt the sentence" abort; ordinary auto_stop_silence_sec alone
    can't express it since it only ever fires *after* speech was detected.
    """
    vosk = _get_vosk()
    if vosk is None:
        raise RuntimeError("Vosk model not available for live captions")

    from vosk import KaldiRecognizer

    acquired = _mic_lock.acquire(timeout=2.0)
    if not acquired:
        raise RuntimeError("microphone busy")

    # ~20 ms audio chunks for snappy partials (arecord path; XIAO chunks
    # arrive pre-sized from the network instead).
    chunk_bytes = 640
    source = None
    try:
        source = _ChunkSource()
        if not source.use_xiao:
            boost_mic_gain()  # ALSA-only; meaningless for the network mic
        rec = KaldiRecognizer(vosk, SAMPLE_RATE)
        rec.SetWords(False)

        finalized = ""
        last_shown = ""
        phrase_raw = bytearray()
        correct_lock = threading.Lock()
        phrase_id = {"n": 0}
        log.info("listen_live: streaming (vosk+whisper correct)")

        def _emit(text: str, force: bool = False) -> None:
            nonlocal last_shown
            text = display_safe(text, limit=300)
            if not text or text == last_shown:
                return
            last_shown = text
            on_partial(text)

        def _whisper_correct(audio: bytes, seq: int, vosk_piece: str) -> None:
            nonlocal finalized, last_shown
            if len(audio) < SAMPLE_RATE:  # <0.5s — not worth it
                return
            wav = Path(f"/tmp/vocab_phrase_{seq}.wav")
            try:
                # This path (live captions) never had the same quiet-audio
                # boost listen_once() has always had -- a real saved phrase
                # measured well under full scale (peak ~0.28 of max), which
                # is exactly the range this boosts.
                boosted, _peak = _amplify_pcm_if_quiet(audio)
                with wave.open(str(wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(SAMPLE_RATE)
                    wf.writeframes(boosted)
                # Prefer in-process tiny.en — much faster than base for short clips.
                text = ""
                model = _get_fast_whisper()
                if model is not None:
                    try:
                        # Temporarily use whatever is loaded; tiny is set via env.
                        segs, _ = model.transcribe(
                            str(wav), language="en", beam_size=1,
                            vad_filter=False, condition_on_previous_text=False,
                        )
                        text = " ".join(s.text.strip() for s in segs).strip()
                    except Exception as exc:
                        log.warning("whisper phrase correct failed: %s", exc)
                if _is_nonspeech_hallucination(text):
                    text = ""
                text = display_safe(text)
                if not text:
                    return
                with correct_lock:
                    # Replace the Vosk piece that was just appended with Whisper's.
                    if vosk_piece and finalized.endswith(vosk_piece):
                        finalized = (finalized[: -len(vosk_piece)] + text).strip()
                    elif vosk_piece and vosk_piece in finalized:
                        idx = finalized.rfind(vosk_piece)
                        finalized = (finalized[:idx] + text + finalized[idx + len(vosk_piece):]).strip()
                    elif not vosk_piece:
                        finalized = (finalized + " " + text).strip()
                    else:
                        return
                    if len(finalized) > 280:
                        finalized = finalized[-280:].lstrip()
                    last_shown = ""
                    _emit(finalized, force=True)
            finally:
                try:
                    wav.unlink(missing_ok=True)
                except Exception:
                    pass

        def _stop_watcher():
            if stop_event is None:
                return
            stop_event.wait()
            source.close()

        if stop_event is not None:
            threading.Thread(target=_stop_watcher, daemon=True).start()

        any_voice_detected = False
        last_voice_ms = time.time()
        last_data_ms = time.time()  # wall-clock of the last chunk actually received
        session_start = time.time()
        rms_log_counter = [0]  # TEMP -- calibration logging
        dc_blocker = _DCBlocker()

        # Per-session noise calibration (see the constants above for why a
        # fixed threshold can't work on this hardware).
        pinned = _VOICE_RMS_THRESHOLD is not None
        voice_threshold = _VOICE_RMS_THRESHOLD if pinned else _VOICE_RMS_MAX
        silence_threshold = _VOICE_RMS_MAX
        calibrated = pinned
        calib_samples: list[float] = []
        loud_run = 0   # consecutive chunks above threshold, for _VOICE_START_CHUNKS
        rms_ema = 0.0  # smoothed energy -- drives silence detection

        while stop_event is None or not stop_event.is_set():
            chunk = source.read(chunk_bytes)
            if not chunk:
                # arecord: empty means the process ended -- stop.
                # XIAO: empty just means nothing arrived within the read
                # timeout -- keep waiting unless it's actually disconnected.
                if source.use_xiao:
                    if not xiao_mic.is_connected():
                        break
                    continue
                break
            # Remove DC bias before this chunk goes anywhere -- into the RMS
            # check, Vosk, or the buffer that gets saved for Whisper. See
            # _DCBlocker's docstring for why (real recorded speech measured
            # significantly off-center).
            chunk = dc_blocker.process(chunk)
            phrase_raw.extend(chunk)

            # A stretch with no chunks at all (XIAO WiFi hiccup or brief
            # power dip -- known to happen on the Pi's USB power) isn't the
            # user going quiet, it's dead air from a flaky link. Without
            # this, that whole stall gets counted as silence below, and a
            # stall longer than the auto-stop timeout cuts the session off
            # mid-sentence even though the user never stopped talking.
            # Absorb the gap into last_voice_ms so only genuinely quiet
            # *received* audio accumulates toward auto-stop.
            now = time.time()
            gap = now - last_data_ms
            last_data_ms = now
            if gap > 0.75:
                log.info("listen_live: absorbed %.1fs mic stall (not counted as silence)", gap)
                last_voice_ms += gap

            chunk_rms = _rms(chunk)

            rms_ema = (
                chunk_rms if rms_ema == 0.0
                else rms_ema * (1.0 - _VOICE_EMA_ALPHA) + chunk_rms * _VOICE_EMA_ALPHA
            )

            if not calibrated:
                calib_samples.append(chunk_rms)
                if now - session_start >= _VOICE_CALIB_SEC:
                    floor = _percentile(calib_samples, _VOICE_CALIB_PERCENTILE)
                    ceil = _percentile(calib_samples, _VOICE_NOISE_CEIL_PCT)
                    voice_threshold = min(
                        max(floor * _VOICE_NOISE_MULT, _VOICE_RMS_MIN), _VOICE_RMS_MAX
                    )
                    silence_threshold = min(
                        max(ceil * _VOICE_SILENCE_MULT, _VOICE_SILENCE_MIN), _VOICE_RMS_MAX
                    )
                    calibrated = True
                    log.info(
                        "listen_live: noise p%d=%.0f p%d=%.0f -> start=%.0f silence=%.0f(ema)",
                        _VOICE_CALIB_PERCENTILE, floor, _VOICE_NOISE_CEIL_PCT, ceil,
                        voice_threshold, silence_threshold,
                    )
                # Don't run voice detection on the calibration window itself
                # -- but DO keep feeding Vosk below, so nothing spoken during
                # it is lost from the transcript.
                last_voice_ms = time.time()

            rms_log_counter[0] += 1
            if rms_log_counter[0] % 15 == 0:
                log.info(
                    "listen_live: rms=%.0f ema=%.0f (start=%.0f silence=%.0f)",
                    chunk_rms, rms_ema, voice_threshold, silence_threshold,
                )

            # Two separate decisions, deliberately using different signals:
            #  * STARTING speech keys off raw per-chunk RMS (needs several
            #    consecutive loud chunks) -- responsive to speech onset.
            #  * STAYING in speech keys off the smoothed EMA -- stable, so
            #    neither a noise spike nor a brief quiet syllable flips it.
            if calibrated and any_voice_detected:
                if rms_ema > silence_threshold:
                    last_voice_ms = time.time()
            elif calibrated and chunk_rms > voice_threshold:
                loud_run += 1
                if loud_run >= _VOICE_START_CHUNKS:
                    any_voice_detected = True
                    last_voice_ms = time.time()
            else:
                loud_run = 0   # run broken -- an isolated spike isn't speech

            # last_voice_ms only advances while the smoothed level is above
            # the silence threshold, so this fires exactly when the room has
            # genuinely been quiet for the full window.
            if (
                calibrated
                and auto_stop_silence_sec is not None
                and any_voice_detected
                and time.time() - last_voice_ms > auto_stop_silence_sec
            ):
                log.info("listen_live: auto-stop after %.1fs silence", auto_stop_silence_sec)
                break

            if (
                no_speech_timeout_sec is not None
                and not any_voice_detected
                and time.time() - session_start > no_speech_timeout_sec
            ):
                log.info("listen_live: no-speech timeout after %.1fs", no_speech_timeout_sec)
                if on_no_speech_timeout:
                    on_no_speech_timeout()
                break

            if rec.AcceptWaveform(chunk):
                piece = json.loads(rec.Result()).get("text", "").strip()
                audio_snap = bytes(phrase_raw)
                phrase_raw.clear()
                if piece:
                    with correct_lock:
                        finalized = (finalized + " " + piece).strip()
                        if len(finalized) > 280:
                            finalized = finalized[-280:].lstrip()
                        last_shown = ""
                        _emit(finalized, force=True)
                    if WHISPER_LIVE_CORRECT:
                        phrase_id["n"] += 1
                        threading.Thread(
                            target=_whisper_correct,
                            args=(audio_snap, phrase_id["n"], piece),
                            daemon=True,
                        ).start()
                partial = json.loads(rec.PartialResult()).get("partial", "").strip()
                if partial:
                    with correct_lock:
                        _emit((finalized + " " + partial).strip())
            else:
                partial = json.loads(rec.PartialResult()).get("partial", "").strip()
                if partial:
                    with correct_lock:
                        _emit((finalized + " " + partial).strip())
                elif finalized:
                    with correct_lock:
                        _emit(finalized)

        # Flush remaining audio through Whisper once at the end for accuracy.
        tail = json.loads(rec.FinalResult()).get("text", "").strip()
        audio_snap = bytes(phrase_raw)
        phrase_raw.clear()
        if tail:
            with correct_lock:
                finalized = (finalized + " " + tail).strip()
                last_shown = ""
                _emit(finalized, force=True)
            if WHISPER_LIVE_CORRECT:
                # Backgrounded like every other correction -- a blocking
                # call here after the silence-triggered stop was adding
                # several extra seconds before the caller (and therefore
                # TTS playback) ever got control back. The raw Vosk tail
                # is already emitted above, so playback isn't left silent
                # in the meantime -- occasionally the last phrase just
                # goes out uncorrected instead of waiting for accuracy.
                phrase_id["n"] += 1
                threading.Thread(
                    target=_whisper_correct,
                    args=(audio_snap, phrase_id["n"], tail),
                    daemon=True,
                ).start()
        if finalized:
            with correct_lock:
                last_shown = ""
                _emit(finalized, force=True)
    finally:
        if source is not None:
            source.close()
        _mic_lock.release()


def listen_once(
    on_partial: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> tuple[str, float]:
    """
    Record a fixed window (default 7 s) and transcribe.
    Returns (transcript, peak_level). Transcript may be empty if silent.
    """
    wav_path = Path("/tmp/vocab_listen.wav")
    seconds = RECORD_SECONDS

    acquired = _mic_lock.acquire(timeout=2.0)
    if not acquired:
        log.warning("listen_once: mic busy")
        return "", 0.0

    source = None
    reader_stop = None
    try:
        if on_status:
            on_status("recording")

        source = _ChunkSource()
        if not source.use_xiao:
            boost_mic_gain()  # ALSA-only; meaningless for the network mic

        audio_q: queue.Queue[bytes | None] = queue.Queue()
        reader_stop = threading.Event()

        def _reader():
            try:
                while not reader_stop.is_set():
                    chunk = source.read(4000)
                    if not chunk:
                        # arecord: EOF, really done. XIAO: just a quiet
                        # moment unless it's actually disconnected.
                        if source.use_xiao and xiao_mic.is_connected():
                            continue
                        break
                    audio_q.put(chunk)
            finally:
                audio_q.put(None)

        threading.Thread(target=_reader, daemon=True).start()

        # Vosk streams live captions while the user is still talking;
        # Whisper redoes the whole clip afterwards for the accurate text.
        vosk_rec = None
        if on_partial:
            vosk = _get_vosk()
            if vosk is not None:
                from vosk import KaldiRecognizer

                vosk_rec = KaldiRecognizer(vosk, SAMPLE_RATE)
                vosk_rec.SetWords(False)

        raw: list[bytes] = []
        peaks: list[float] = []
        vosk_parts: list[str] = []
        last_shown = ""
        deadline = time.time() + seconds
        dc_blocker = _DCBlocker()

        while time.time() < deadline:
            try:
                chunk = audio_q.get(timeout=0.3)
            except queue.Empty:
                continue
            if chunk is None:
                break
            chunk = dc_blocker.process(chunk)
            raw.append(chunk)
            peaks.append(_rms(chunk))

            if vosk_rec is not None:
                if vosk_rec.AcceptWaveform(chunk):
                    piece = json.loads(vosk_rec.Result()).get("text", "")
                    if piece:
                        vosk_parts.append(piece)
                else:
                    partial = json.loads(vosk_rec.PartialResult()).get("partial", "")
                    combined = display_safe((" ".join(vosk_parts) + " " + partial).strip())
                    if combined and combined != last_shown:
                        last_shown = combined
                        on_partial(combined)

        reader_stop.set()

        vosk_text = ""
        if vosk_rec is not None:
            vosk_parts.append(json.loads(vosk_rec.FinalResult()).get("text", ""))
            vosk_text = display_safe(" ".join(p for p in vosk_parts if p))

        if raw:
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(b"".join(raw))
            peak = _amplify_wav_if_quiet(wav_path)
        else:
            peak = max(peaks) if peaks else 0

        log.info("listen_once: %.1fs captured, peak=%.0f", seconds, peak)

        if on_status:
            on_status("transcribing")

        text = transcribe_wav(wav_path) if raw else ""
        if not text and vosk_text:
            log.info("whisper heard nothing, keeping vosk text %r", vosk_text)
            text = vosk_text
        log.info("listen_once: final=%r peak=%.0f", text, peak)

        if text and on_partial:
            on_partial(text)
        return text, peak

    finally:
        if reader_stop is not None:
            reader_stop.set()
        if source is not None:
            source.close()
        _mic_lock.release()


def mic_health_check() -> dict:
    out = {
        "mic_device": mic_device(),
        "model_path": str(WHISPER_MODEL),
        "model_ready": model_ready(),
        **gate_settings(),
    }
    try:
        boost_mic_gain()
        wav = Path("/tmp/mic_health.wav")
        record_wav(wav, seconds=2, lock_timeout=0.2)
        import math

        with wave.open(str(wav), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        samples = struct.unpack("<" + "h" * (len(frames) // 2), frames)
        peak = max(abs(s) for s in samples) if samples else 0
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0
        out["record_ok"] = True
        out["peak"] = peak
        out["rms"] = round(rms, 1)
        out["mic_live"] = peak > 200
    except RuntimeError:
        out["record_ok"] = False
        out["busy"] = True
        out["error"] = "microphone in use"
        return out
    except Exception as exc:
        out["record_ok"] = False
        out["error"] = str(exc)
        return out

    if out["model_ready"]:
        try:
            out["transcript"] = transcribe_wav(wav)
            out["whisper_ok"] = True
        except Exception as exc:
            out["whisper_ok"] = False
            out["whisper_error"] = str(exc)
    return out
