#!/usr/bin/env python3
"""Quick microphone + Vosk test on the Pi."""

import json
import sys

from speech_input import listen_once, mic_health_check, record_wav, transcribe_wav


def main():
    print("=== Mic health ===")
    health = mic_health_check()
    print(json.dumps(health, indent=2))
    if not health.get("record_ok"):
        sys.exit(1)

    if not health.get("model_ready"):
        print("\nVosk model missing. Run: bash setup_vosk.sh")
        sys.exit(1)

    print("\n=== Speak now (up to 8 s, auto-stops on silence) ===")
    text = listen_once(max_seconds=8.0)
    print(f"Heard: {text!r}")

    if len(sys.argv) > 1 and sys.argv[1] == "--file":
        wav = "/tmp/mic_test_manual.wav"
        record_wav(wav, seconds=4)
        text2 = transcribe_wav(wav)
        print(f"File transcript: {text2!r}")


if __name__ == "__main__":
    main()
