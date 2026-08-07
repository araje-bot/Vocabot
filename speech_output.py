"""
Speech for the desk-companion — Pi synthesizes (espeak-ng), ESP32 CYD plays.

Audio is NOT played on the Pi. WAV is served at /speech.wav; the CYD
fetches it and plays through the onboard speaker (GPIO 26 / PAM8002A).
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path

SPEECH_WAV = Path("/tmp/vocab_tts.wav")
RAW_WAV = Path("/tmp/vocab_tts_raw.wav")
SPEAK_RATE = int(os.environ.get("SPEAK_RATE", "140"))
SPEAK_AMPLITUDE = int(os.environ.get("SPEAK_AMPLITUDE", "200"))  # espeak-ng max is 200
# en-us+m3 is one of espeak's clearer male variants on a small speaker
SPEAK_VOICE = os.environ.get("SPEAK_VOICE", "en-us+m3")

# Piper (neural TTS) — natural voice, replaces the robotic espeak-ng formant
# synthesizer. Falls back to espeak-ng if the piper binary/model isn't present.
# Reverted from en_US-ljspeech-medium + length_scale 1.1 -- that combination
# was reported to sound MORE mechanical/unnatural than plain Amy at normal
# speed, so clarity-over-warmth and artificial slowdown were both net
# negatives here despite the reasoning for trying them.
PIPER_BIN = Path(os.environ.get("PIPER_BIN", str(Path.home() / "piper/piper/piper")))
PIPER_MODEL = Path(os.environ.get("PIPER_MODEL", str(Path.home() / "piper/voices/en_US-hfc_female-medium.onnx")))
PIPER_LENGTH_SCALE = os.environ.get("PIPER_LENGTH_SCALE", "1.0")

_lock = threading.Lock()        # guards the _speech state dict (short holds)
_synth_lock = threading.Lock()  # serializes actual synthesis (seconds-long holds)
_speech = {"seq": 0, "text": "", "busy_until": 0.0, "full_text": ""}


def already_synthesized(text: str) -> bool:
    """True when SPEECH_WAV already holds exactly this text.

    Lets callers skip a redundant re-synthesis (several seconds of Piper)
    when the clip they want is already on disk -- used by Learning Mode to
    pre-render a word's audio while it's on screen so the speaker button
    plays instantly instead of waiting for synthesis on tap."""
    text = (text or "").strip()
    if not text:
        return False
    with _lock:
        return _speech.get("full_text") == text and SPEECH_WAV.is_file()


def wav_path() -> Path:
    return SPEECH_WAV


def speech_state() -> dict:
    with _lock:
        return dict(_speech)


def busy_until() -> float:
    """Time until the robot is done talking (synth + ESP32 playback).
    The mic must not record before this — it would hear the robot itself."""
    with _lock:
        return _speech["busy_until"]


def _wav_seconds(path: Path) -> float:
    # Output WAV is 16 kHz, 16-bit mono → 32000 bytes per second.
    try:
        return max(0.0, (path.stat().st_size - 44) / 32000.0)
    except OSError:
        return 0.0


# Words quoted for emphasis on the display, e.g. 'mitigate' — spoken without quotes.
# Must not match across whitespace: without \S, a sentence with two ordinary
# contractions (e.g. "I'm speaking and you're right") gets its two apostrophes
# treated as one big fake quoted span, mangling both words and everything
# between them ("I'm speaking and you're right" -> "Im speaking and youre
# right") -- the likely cause of "I'm" coming out mispronounced.
_QUOTED_WORD_RE = re.compile(r"'([^'\s]{1,40})'")


def _speakable(text: str) -> str:
    """Make display text sound natural when read aloud: no quotes, dashes,
    slashes, ellipses, or parenthetical asides — espeak would read them out."""
    text = _QUOTED_WORD_RE.sub(r"\1", text)
    text = re.sub(r'["“”]', "", text)
    text = text.replace("…", ".")
    text = re.sub(r"\s*[—–]\s*", ", ", text)
    text = re.sub(r"\s*/\s*", " or ", text)
    text = re.sub(r"[()\[\]*_#]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = re.sub(r",\s*([.!?])", r"\1", text)
    # Piper (like most neural TTS) plans pitch/rhythm across a whole
    # punctuated clause -- text with no punctuation at all (e.g. raw ASR
    # transcripts, which come out as one unbroken run of words) gets read
    # as a flat list of isolated words instead of a cohesive sentence with
    # natural rise/fall. A trailing period is the minimum fix; it gives the
    # model a sentence boundary to plan the whole utterance's intonation
    # around, even when we have no real internal clause structure to add.
    if text and text[-1] not in ".!?":
        text += "."
    return text


def _synthesize_piper(text: str) -> bool:
    result = subprocess.run(
        [
            str(PIPER_BIN), "--model", str(PIPER_MODEL),
            "--length_scale", PIPER_LENGTH_SCALE,
            "--output_file", str(RAW_WAV),
        ],
        input=text,
        text=True,
        timeout=45,
        capture_output=True,
    )
    if result.returncode != 0:
        print(f"speech_output: piper failed: {result.stderr.strip()[-300:]}")
        return False
    return RAW_WAV.is_file() and RAW_WAV.stat().st_size > 44


def _synthesize_espeak(text: str) -> bool:
    try:
        subprocess.run(
            ["espeak-ng", "-v", SPEAK_VOICE, "-s", str(SPEAK_RATE),
             "-a", str(SPEAK_AMPLITUDE), "-w", str(RAW_WAV), text],
            check=True,
            timeout=45,
            capture_output=True,
        )
        return RAW_WAV.is_file() and RAW_WAV.stat().st_size > 44
    except FileNotFoundError:
        print("speech_output: install espeak-ng (sudo apt install espeak-ng)")
        return False
    except subprocess.CalledProcessError as exc:
        print(f"speech_output: espeak failed: {exc}")
        return False


def _enhance_for_speaker() -> bool:
    """Tune the WAV for the CYD's tiny speaker + 8-bit DAC at max volume:
    cut bass the speaker can't reproduce, and normalize with headroom.
    Resample to the ESP32's install-time rate.

    Deliberately NOT using dynamic-range compression (compand) anymore --
    it was reported consistently, across every Piper voice tried, as
    making speech sound like disconnected individual words instead of a
    flowing sentence. That's compression doing exactly what it's for:
    flattening loud/soft variation -- but that variation between stressed
    and unstressed syllables is also what makes speech sound *connected*
    rather than evenly-processed. norm alone scales the whole clip by one
    gain, which preserves that natural contour instead of erasing it."""
    # Build into a scratch file, then swap it into place in one atomic
    # rename. The ESP32 streams SPEECH_WAV over HTTP, so writing sox output
    # directly to that path let it fetch a half-written file -- audible as
    # truncated or garbled playback.
    tmp = SPEECH_WAV.with_suffix(".tmp.wav")
    try:
        subprocess.run(
            [
                # 44100 Hz matches the ESP32 I2S driver's install-time rate —
                # the internal-DAC path ignores later sample-rate changes, so
                # anything else plays back sped up (chipmunk voice).
                "sox", str(RAW_WAV), "-r", "44100", "-c", "1", str(tmp),
                "highpass", "180",
                "norm", "-4",
            ],
            check=True,
            timeout=30,
            capture_output=True,
        )
        if not (tmp.is_file() and tmp.stat().st_size > 44):
            return False
        tmp.replace(SPEECH_WAV)   # atomic within the same filesystem
        return True
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"speech_output: sox failed ({exc}), serving raw synth output")
        try:
            RAW_WAV.replace(SPEECH_WAV)
            return SPEECH_WAV.is_file() and SPEECH_WAV.stat().st_size > 44
        except OSError:
            return False
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def synthesize(text: str) -> bool:
    text = _speakable((text or "").strip())
    if not text:
        return False
    ok = False
    if PIPER_BIN.is_file() and PIPER_MODEL.is_file():
        try:
            ok = _synthesize_piper(text)
            if not ok:
                print("speech_output: piper failed, falling back to espeak-ng")
        except subprocess.TimeoutExpired:
            print("speech_output: piper timed out, falling back to espeak-ng")
    if not ok:
        ok = _synthesize_espeak(text)
    if not ok:
        return False
    return _enhance_for_speaker()


def queue_speech(text: str) -> int:
    """Synthesize and bump sequence so ESP32 fetches /speech.wav.

    Serialized: Piper and sox both write fixed paths (RAW_WAV, SPEECH_WAV),
    so two overlapping calls used to interleave their writes and produce
    garbled audio. That was easy to hit in Learning Mode -- tapping the
    speaker while the pre-render for the same word was still running
    started a second synthesis of identical text, and finishing a practice
    round queued feedback audio that could overlap the next word's
    pre-render.
    """
    text = (text or "").strip()
    if not text:
        return _speech["seq"]
    # Block the mic right away — synthesis itself takes a few seconds.
    with _lock:
        _speech["busy_until"] = time.time() + 10.0

    with _synth_lock:
        # Whoever held the lock may have just produced exactly this clip
        # (the tap-while-preparing case above). Reuse it instead of
        # re-rendering and overwriting a file that's already correct.
        if already_synthesized(text):
            with _lock:
                _speech["busy_until"] = time.time() + _wav_seconds(SPEECH_WAV) + 1.5
                return _speech["seq"]

        if not synthesize(text):
            with _lock:
                _speech["busy_until"] = 0.0
            return _speech["seq"]

        with _lock:
            _speech["seq"] += 1
            _speech["text"] = text[:120]
            _speech["full_text"] = text   # untruncated, for already_synthesized()
            # ESP32 polls ~4x/sec, then streams; small margin on top of clip length.
            _speech["busy_until"] = time.time() + _wav_seconds(SPEECH_WAV) + 1.5
            return _speech["seq"]


def queue_speech_async(text: str) -> None:
    threading.Thread(target=queue_speech, args=(text,), daemon=True).start()


speak_async = queue_speech_async  # legacy name
