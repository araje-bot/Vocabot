"""Offline LLM feedback via Ollama (local on the Pi)."""

from __future__ import annotations

import json
import os
import re
from typing import Callable

import requests

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/chat")
# qwen2.5:1.5b — best speed/quality tradeoff on Pi 4 for short rewrites.
MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:1.5b")
LLM_TIMEOUT_SEC = float(os.environ.get("LLM_FEEDBACK_TIMEOUT_SEC", "30"))
OPTIONS = {
    "num_ctx": 1024,
    "num_predict": 35,
    "num_thread": 4,
    "temperature": 0.4,
    "top_p": 0.85,
}

_BAD_RE = re.compile(
    r"\b(good job|well done|great job|as an ai|the student|student said|"
    r"coach note|target word|vocabulary word|here(?:'s| is)|let me|i'?m ready)\b",
    re.I,
)


def _polish(text: str) -> str:
    text = text.strip().strip('"\'')
    text = re.sub(r"^(corrected|feedback|response|output|answer|rewrite):\s*", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text)
    m = re.match(r"^(.+?[.!?])(?:\s|$)", text)
    if m:
        text = m.group(1)
    if text and text[-1] not in ".!?":
        text += "."
    return text


def _acceptable(text: str, baseline: str, word: str) -> bool:
    if len(text) < 12 or len(text) > 160:
        return False
    if _BAD_RE.search(text):
        return False
    low = text.lower()
    if word.lower() in low:
        return True
    # Keep the rewrite if it still clearly relates to the baseline advice.
    base_words = {w.strip("'.\",—?!") for w in baseline.lower().split() if len(w) > 3}
    overlap = sum(1 for w in base_words if w in low)
    return overlap >= 2


def generate_feedback(
    word_entry: dict,
    attempt: str,
    passed: bool,
    detail: str,
    matched_text: str | None,
    baseline: str,
    on_chunk: Callable[[str], None] | None = None,
) -> str:
    """
    Lightly rephrase the rule-based baseline so it sounds natural.
    The baseline already quotes the student's words — the LLM only polishes tone.
    Falls back to baseline if Ollama is slow or off-topic.
    """
    word = word_entry["word"]
    messages = [
        {
            "role": "system",
            "content": (
                "Rewrite the coaching line in ONE short spoken sentence. "
                "Keep the same meaning and advice. Sound natural, not robotic. "
                "Do not add praise like 'good job'. Do not explain your task."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Word being practiced: {word}\n"
                f"Student said: {attempt}\n"
                f"Rewrite this line: {baseline}"
            ),
        },
    ]

    payload = {"model": MODEL, "messages": messages, "stream": True, "options": OPTIONS}
    parts: list[str] = []

    try:
        with requests.post(
            OLLAMA_URL, json=payload, stream=True, timeout=LLM_TIMEOUT_SEC
        ) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                piece = chunk.get("message", {}).get("content") or ""
                if piece:
                    parts.append(piece)
                    if on_chunk:
                        on_chunk(_polish("".join(parts)))
                if chunk.get("done"):
                    break
    except Exception as exc:
        print(f"llm_feedback: ollama failed ({exc}), using baseline")
        return baseline

    text = _polish("".join(parts))
    if not _acceptable(text, baseline, word):
        print(f"llm_feedback: kept baseline (model said: {text[:70]!r}...)")
        return baseline
    return text
