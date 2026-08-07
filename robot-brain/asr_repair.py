"""Fix noisy Vosk output using the local Ollama model."""

from __future__ import annotations

import json
import os
import re

import requests

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/chat")
MODEL = os.environ.get("ASR_REPAIR_MODEL", "gemma3:1b")
OPTIONS = {"num_ctx": 1024, "num_predict": 60, "temperature": 0.1}


def repair_transcript(raw: str, target_word: str, definition: str = "") -> str:
    """
    Correct ASR mistakes while staying close to what was heard.
    Falls back to raw text if Ollama is unavailable.
    """
    raw = (raw or "").strip()
    if not raw:
        return raw

    hint = f" Meaning: {definition}" if definition else ""
    messages = [
        {
            "role": "system",
            "content": (
                "You fix speech-recognition errors. Output ONLY the corrected sentence. "
                "Do not add quotes, labels, or explanation. Keep the same meaning and length."
            ),
        },
        {
            "role": "user",
            "content": (
                f"The student practiced the vocabulary word '{target_word}'.{hint}\n"
                f"Speech recognition heard: {raw}\n\n"
                f"Return the most likely correct English sentence they said, "
                f"using '{target_word}' if it fits."
            ),
        },
    ]

    try:
        resp = requests.post(
            OLLAMA_URL,
            json={"model": MODEL, "messages": messages, "stream": False, "options": OPTIONS},
            timeout=45,
        )
        resp.raise_for_status()
        text = resp.json().get("message", {}).get("content", "").strip()
        text = re.sub(r'^["\']|["\']$', "", text)
        text = re.sub(r"^(corrected|output|sentence):\s*", "", text, flags=re.I).strip()
        if not text:
            return raw
        # Small models sometimes echo the prompt template instead of repairing —
        # reject anything that looks like our own instructions, not a sentence
        # the student could have said.
        lowered = text.lower()
        if "vocabulary word" in lowered or "speech recognition" in lowered or "meaning:" in lowered:
            return raw
        return text
    except Exception as exc:
        print(f"asr_repair: failed ({exc}), using raw transcript")
        return raw
