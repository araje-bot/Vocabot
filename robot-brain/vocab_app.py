#!/usr/bin/env python3
"""
Vocabulary Improver -- UX prototype (pre-embodiment "vibe coding" build).

Runs the full PRD loop (deliver -> practice -> feedback -> spaced review ->
session summary) as a browser app, so the interaction design can be tested
and iterated on before any physical robot hardware is involved.

Cadence is COMPRESSED for rapid testing: new words unlock every 5 minutes
(not once/day), and Leitner review intervals are in MINUTES, not days
(1 / 3 / 7 / 14 / 30 min instead of the PRD's 1 / 3 / 7 / 14 / 30 days).
The scheduling algorithm is identical to the PRD's production version --
only the time unit changes.

Practice input is TYPED for now (no mic/speaker hardware yet). The
check/feedback/scheduling logic here is exactly what the spoken version
will use once ASR is wired in -- only the input source changes.
"""

import json
import logging
import os
import random
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Every module below uses logging.getLogger(...).info(...) for diagnostics,
# but without this, none of it goes anywhere -- Python's root logger drops
# INFO-level records with no configured handler.
logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")

import spacy
from flask import Flask, jsonify, render_template_string, request, send_file
from nltk.corpus import wordnet as wn

try:
    import speech_input
except ImportError:
    speech_input = None

try:
    import speech_output
except ImportError:
    speech_output = None

try:
    import llm_feedback
except ImportError:
    llm_feedback = None

try:
    import asr_repair
except ImportError:
    asr_repair = None

try:
    import servo_control
except ImportError:
    servo_control = None

try:
    import xiao_mic
except ImportError:
    xiao_mic = None

PORT = 5001
ROBOT_LISTEN = os.environ.get("ROBOT_LISTEN", "1") != "0"
ROBOT_LISTEN_DELAY_SEC = float(os.environ.get("ROBOT_LISTEN_DELAY_SEC", "2"))
# Mic-only mode: hide vocab UI, stream live captions to the display continuously.
MIC_ONLY = os.environ.get("MIC_ONLY", "0") != "0"
USE_LLM_FEEDBACK = os.environ.get("USE_LLM_FEEDBACK", "1") != "0"
USE_ASR_REPAIR = os.environ.get("USE_ASR_REPAIR", "1") != "0"
FEEDBACK_DISPLAY_SEC = float(os.environ.get("FEEDBACK_DISPLAY_SEC", "25"))
HEARD_DISPLAY_SEC = float(os.environ.get("HEARD_DISPLAY_SEC", "10"))

_nlp = spacy.load("en_core_web_sm")
SPACY_POS = {"noun": "NOUN", "verb": "VERB", "adjective": "ADJ", "adverb": "ADV"}

DATA_DIR = Path(__file__).parent
WORD_BANK_PATH = DATA_DIR / "word_bank.json"
PROGRESS_PATH = DATA_DIR / "progress.json"

NEW_WORDS_PER_CYCLE = 2
CYCLE_INTERVAL_SEC = 5 * 60
BUCKET_INTERVALS_SEC = [1 * 60, 3 * 60, 7 * 60, 14 * 60, 30 * 60]

def _word_family(word):
    """All words derivationally related to `word`, across parts of speech --
    e.g. 'assess' -> also 'assessment', 'assessing', 'assessor'. This is
    different from spaCy's lemmatizer, which only collapses inflections of
    the *same* word (assess/assessed/assessing all share one lemma) and
    won't connect 'assess' to 'assessment' since that's a distinct lemma,
    derived from it rather than an inflected form of it. WordNet records
    exactly this kind of derivational relation.
    """
    family = {word.lower()}
    for syn in wn.synsets(word):
        for lemma in syn.lemmas():
            if lemma.name().lower() != word.lower():
                continue
            for related in lemma.derivationally_related_forms():
                name = related.name().lower()
                if "_" not in name:   # skip multi-word forms
                    family.add(name)
    return family


_lock = threading.Lock()
_word_bank = json.loads(WORD_BANK_PATH.read_text())
_bank_by_id = {w["id"]: w for w in _word_bank}
_WORD_FAMILIES = {w["id"]: _word_family(w["word"]) for w in _word_bank}


def _default_progress():
    return {
        "words": {},          # id -> {bucket, next_review_at, times_practiced, times_passed}
        "delivered_ids": [],
        "last_cycle_at": 0,
        "session": {"learned": 0, "practiced": 0, "passed": 0, "streak": 0},
    }


def _load_progress():
    if PROGRESS_PATH.exists():
        try:
            return json.loads(PROGRESS_PATH.read_text())
        except Exception:
            pass
    return _default_progress()


def _save_progress(p):
    PROGRESS_PATH.write_text(json.dumps(p, indent=2))


_progress = _load_progress()

# ESP32 overlay while the Pi mic is listening / analyzing (robot mode).
_robot_display = {"text": None, "state": None, "until": 0.0}
_listen_trigger = threading.Event()
_last_practice_wid = None
_last_spoken_wid = None
_mic_test_active = False
_live_caption_stop = threading.Event()
_start_listen_event = threading.Event()
_stop_listen_event = threading.Event()
_recording_active = False
_session_stop = None  # set while a live session is running


def _live_caption_loop():
    """Mic-only mode: tap Listen to start, tap Stop to end; captions stream live."""
    global _recording_active, _session_stop
    if speech_input is None:
        print("mic-only: speech_input missing")
        return

    print(f"mic-only: continuous captions, mic={speech_input.mic_device()}")
    _set_robot_display("Ready\n\nTap Listen\nto speak", "idle")

    while not _live_caption_stop.is_set():
        # Wake quickly when Listen is tapped (was 0.5s — felt like a dead button).
        _start_listen_event.wait(timeout=0.05)
        if _live_caption_stop.is_set():
            break
        if not _start_listen_event.is_set():
            continue
        _start_listen_event.clear()
        _stop_listen_event.clear()
        if _session_stop is not None:
            continue

        # Never start recording while the robot's own playback is still
        # going -- the mic would pick up its own voice through the speaker.
        if speech_output:
            wait = speech_output.busy_until() - time.time()
            if wait > 0:
                time.sleep(min(wait, 2))
                continue

        _recording_active = True
        session_stop = threading.Event()
        _session_stop = session_stop

        def _watch_stop():
            while not session_stop.is_set():
                if _stop_listen_event.wait(timeout=0.2):
                    session_stop.set()
                    return

        threading.Thread(target=_watch_stop, daemon=True).start()
        _set_robot_display("Listening...", "live")
        print("mic-only: recording started (continuous until Stop)")

        final_text = {"value": ""}

        def _on_partial(text: str):
            safe = speech_input.display_safe(text, limit=500)
            if safe:
                # Keep a longer tail so the user can scroll back on the display.
                if len(safe) > 420:
                    safe = "…" + safe[-420:]
                final_text["value"] = safe
                _set_robot_display(safe, "live")

        try:
            speech_input.listen_live(_on_partial, stop_event=session_stop)
        except Exception as exc:
            print(f"mic-only: listen error: {exc}")
            _set_robot_display(
                "Mic trouble\n\nTap Listen\nto try again.",
                "error",
                ttl_sec=6,
            )
            _recording_active = False
            _session_stop = None
            time.sleep(2)
            _set_robot_display("Ready\n\nTap Listen\nto speak", "idle")
            continue

        heard = final_text["value"]
        _recording_active = False
        _session_stop = None
        if heard:
            _set_robot_display(heard, "pass", ttl_sec=4)
            print(f"mic-only: stopped, heard {heard!r}")
            if speech_output:
                speech_output.queue_speech_async(heard)
        else:
            _set_robot_display(
                "Nothing heard\n\nTap Listen\nand try again.",
                "fail",
                ttl_sec=3,
            )

        # Brief hold, but wake immediately if Listen is tapped again.
        deadline = time.time() + (2.5 if heard else 1.5)
        while time.time() < deadline:
            if _start_listen_event.is_set() or _live_caption_stop.is_set():
                break
            time.sleep(0.05)

        if not _start_listen_event.is_set():
            _set_robot_display("Ready\n\nTap Listen\nto speak", "idle")


def _start_robot_listener():
    if MIC_ONLY:
        print("mic-only mode: vocab practice paused, tap Listen to record")
        threading.Thread(target=_live_caption_loop, daemon=True).start()
        return
    if not ROBOT_LISTEN:
        print("robot listen: disabled (ROBOT_LISTEN=0)")
        return
    threading.Thread(target=_robot_listen_loop, daemon=True).start()


def _display_json(**kwargs):
    if speech_output:
        kwargs["speak_seq"] = speech_output.speech_state()["seq"]
    else:
        kwargs["speak_seq"] = 0
    if "recording" not in kwargs:
        # Include the brief gap between button tap and mic thread wake-up.
        kwargs["recording"] = 1 if (_recording_active or _start_listen_event.is_set()) else 0
    return jsonify(**kwargs)


def _set_robot_display(text, state, ttl_sec=0):
    global _robot_display
    _robot_display = {
        "text": text,
        "state": state,
        "until": time.time() + ttl_sec if ttl_sec else 0.0,
    }


def _robot_display_active(now):
    if not _robot_display["text"]:
        return False
    until = _robot_display["until"]
    return until == 0 or now < until


def _wait_for_feedback_clear():
    """Hold feedback on screen until TTL expires (or user taps to skip)."""
    while _robot_display_active(time.time()):
        if _listen_trigger.wait(timeout=0.4):
            _listen_trigger.clear()
            return


def _submit_practice(wid, attempt, use_llm=None, on_llm_chunk=None):
    """Shared by browser /api/practice and the Pi mic robot loop."""
    word = _bank_by_id.get(wid)
    if not word or not attempt:
        return None
    passed, detail, matched_text = _check_usage(word, attempt.strip())
    baseline = _feedback_text(word, passed, detail, matched_text, attempt.strip())
    feedback = baseline

    if (use_llm if use_llm is not None else USE_LLM_FEEDBACK) and llm_feedback:
        feedback = llm_feedback.generate_feedback(
            word, attempt.strip(), passed, detail, matched_text, baseline,
            on_chunk=on_llm_chunk,
        )

    with _lock:
        now = time.time()
        progress = _progress
        _ensure_word_progress(progress, wid, now)
        _update_bucket(progress, wid, passed, now)
        progress["session"]["practiced"] += 1
        if passed:
            progress["session"]["passed"] += 1
            progress["session"]["streak"] += 1
        else:
            progress["session"]["streak"] = 0
        _save_progress(progress)
    return {"passed": passed, "feedback": feedback, "attempt": attempt.strip(), "word": word}


def _robot_listen_loop():
    """Background: mic -> offline ASR -> spaCy check -> ESP32 feedback."""
    if speech_input is None:
        print("robot listen: speech_input module missing")
        return
    if not speech_input.model_ready():
        print("robot listen: Vosk model not installed (run setup_vosk.sh)")
        return

    global _last_practice_wid
    print(f"robot listen: mic={speech_input.mic_device()}, model={speech_input.model_path()}")
    print(f"robot listen: desk range 15-45 cm (6-18 in) from mic")

    while True:
        with _lock:
            now = time.time()
            due_review, _ = _compute_pending(_progress, now)
            wid = due_review["id"] if due_review else None

        if _mic_test_active:
            time.sleep(0.3)
            continue

        if not due_review:
            _last_practice_wid = None
            _listen_trigger.wait(timeout=0.5)
            _listen_trigger.clear()
            continue

        if _robot_display_active(time.time()):
            _wait_for_feedback_clear()
            continue

        if wid != _last_practice_wid:
            _last_practice_wid = wid
            time.sleep(ROBOT_LISTEN_DELAY_SEC)

        # Never record while the robot is talking (or about to) — the mic
        # would pick up the robot's own voice and "practice" with it.
        if speech_output:
            wait = speech_output.busy_until() - time.time()
            if wait > 0:
                time.sleep(min(wait, 2))
                continue

        word = due_review
        live_partial = {"text": ""}

        def _on_partial(text: str):
            live_partial["text"] = text
            safe = speech_input.display_safe(text)
            _set_robot_display(
                f"{word['word']}\n\nYou said:\n{safe}",
                "heard",
            )

        def _on_status(status: str):
            # whisper.cpp has no live captions -- give a distinct cue while
            # it's transcribing so the screen doesn't sit on "Listening"
            # through the ~10s+ batch transcription pass.
            if status == "transcribing":
                _set_robot_display(
                    f"{word['word']}\n\nThinking\ntranscribing your answer...",
                    "thinking",
                )

        _set_robot_display(
            f"{word['word']}\n\nListening\nsay it in a sentence",
            "thinking",
        )

        try:
            attempt, peak = speech_input.listen_once(on_partial=_on_partial, on_status=_on_status)
        except Exception as exc:
            print(f"robot listen error: {exc}")
            _set_robot_display(
                "Microphone trouble\n\nGive me a moment,\nthen try again.",
                "error",
                ttl_sec=8,
            )
            time.sleep(2)
            continue

        heard = speech_input.display_safe((attempt or live_partial["text"] or "").strip())
        print(f"robot heard raw: {heard!r} peak={peak:.0f}")

        # Fragments like "the" are noise, not an attempt — never let them
        # reach the repair step, which would invent a sentence out of them.
        if heard and len(heard.split()) < 3:
            print(f"robot heard too little, ignoring: {heard!r}")
            heard = ""

        raw_heard = heard
        if heard and USE_ASR_REPAIR and asr_repair:
            _set_robot_display(
                f"Thinking\n\nI heard:\n{heard}",
                "thinking",
            )
            fixed = speech_input.display_safe(
                asr_repair.repair_transcript(
                    heard, word["word"], word.get("definition", "")
                )
            )
            # Repair may only correct words, not grow the sentence.
            if fixed and len(fixed.split()) <= len(raw_heard.split()) + 4:
                heard = fixed
            else:
                print(f"asr repair inflated the text, keeping raw: {fixed!r}")
            print(f"robot heard fixed: {raw_heard!r} -> {heard!r}")

        if heard:
            show = f"You said\n\n{heard}"
        else:
            show = (
                "I didn't hear you\n\n"
                "Speak a little louder,\n"
                "then try again."
            )

        _set_robot_display(show, "heard", ttl_sec=HEARD_DISPLAY_SEC)
        time.sleep(4)

        if not heard:
            continue

        _set_robot_display(
            f"Thinking\n\nYou said:\n{heard}",
            "thinking",
        )

        def _on_llm_chunk(partial: str):
            if partial:
                _set_robot_display(
                    f"Thinking\n\n{partial}",
                    "thinking",
                )

        result = _submit_practice(word["id"], heard, on_llm_chunk=_on_llm_chunk)
        if not result:
            continue

        header = "Well done" if result["passed"] else "Try again"
        state = "pass" if result["passed"] else "fail"
        _set_robot_display(
            f"{header}\n\n{result['feedback']}\n\nYou said:\n{speech_input.display_safe(result['attempt'])}",
            state,
            ttl_sec=FEEDBACK_DISPLAY_SEC,
        )
        print(f"robot feedback ({state}): {result['feedback']!r}")
        if speech_output:
            speech_output.queue_speech_async(result["feedback"])
        _wait_for_feedback_clear()


def _due_review_ids(progress, now):
    due = [
        wid for wid in progress["delivered_ids"]
        if progress["words"].get(wid, {}).get("next_review_at", 0) <= now
    ]
    due.sort(key=lambda wid: progress["words"][wid]["next_review_at"])
    return due


def _check_usage(word_entry, attempt):
    """Lemma + part-of-speech match via spaCy, plus WordNet-derived word
    family matching, instead of a crude substring check.

    Three layers:
      1. Same lemma (inflection): mitigate/mitigated/mitigating all match
         the lemma 'mitigate', and must be used as the taught part of
         speech -- using it as the wrong POS is flagged, not silently passed.
      2. Same word family (derivation): 'assessment' or 'assessor' for
         target 'assess' -- a genuinely different word, so its part of
         speech is expected to differ and isn't penalized.
      3. Neither: word wasn't used at all.

    Returns (passed, detail, matched_text). detail is "match", "missing", or
    "wrong_pos:<ACTUAL_POS>" so the feedback can be specific about what to
    fix, per the PRD's "roughly correct grammatical context" requirement.
    matched_text is the actual surface word that satisfied the match (e.g.
    "assessment" when the target was "assess"), so feedback can reference
    what the user specifically said instead of a generic response.
    """
    target_lemma = _nlp(word_entry["word"])[0].lemma_.lower()
    target_pos = SPACY_POS.get(word_entry["part_of_speech"])
    family = _WORD_FAMILIES.get(word_entry["id"], {word_entry["word"].lower()})

    doc = _nlp(attempt)
    lemma_hit_pos = None
    for token in doc:
        tok_lemma = token.lemma_.lower()

        if tok_lemma == target_lemma:
            if target_pos is None or token.pos_ == target_pos:
                return True, "match", token.text
            lemma_hit_pos = token.pos_
            continue

        if tok_lemma in family or token.text.lower() in family:
            return True, "match", token.text   # derived form (assessment, assessor, ...) -- always fine

    if lemma_hit_pos:
        return False, f"wrong_pos:{lemma_hit_pos}", None
    return False, "missing", None


# Rule-based (not SLM-generated) feedback -- fast, predictable, and matches
# the PRD's own baseline recommendation (keyword-match feedback first, SLM
# text as an optional stretch, not the default). Still references specifics
# from _check_usage's analysis (which word form was used, which part of
# speech was wrong) rather than being purely generic, and the phrasing pool
# gives it variety without needing a model call.
_POS_READABLE = {"NOUN": "a noun", "VERB": "a verb", "ADJ": "an adjective", "ADV": "an adverb"}

PASS_TEMPLATES = [
    "Nice — '{used}' fits naturally there.",
    "'{used}' works well in that sentence.",
    "That line makes good use of '{used}'.",
    "Solid — '{used}' reads clearly in context.",
]
WRONG_POS_TEMPLATES = [
    "Almost — '{word}' needs to be {target_pos}, not {actual_pos}.",
    "Close. Use '{word}' as {target_pos} this time.",
]
MISSING_TEMPLATES = [
    "I didn't catch '{word}' — weave it into your next try.",
    "'{word}' didn't come through; give it another go.",
    "Almost — work '{word}' into the sentence.",
]


def _short_snippet(attempt: str, max_words: int = 6) -> str:
    words = attempt.strip().split()
    if not words:
        return ""
    if len(words) <= max_words:
        return attempt.strip()
    return " ".join(words[:max_words]) + "…"


def _feedback_text(word_entry, passed, detail, matched_text, attempt=""):
    word = word_entry["word"]
    snippet = _short_snippet(attempt)
    if passed:
        used = matched_text or word
        if snippet:
            return random.choice([
                f"Nice — '{used}' works well in \"{snippet}\".",
                f"'{used}' fits naturally in that line — \"{snippet}\".",
                f"Solid — you used '{used}' clearly when you said \"{snippet}\".",
            ])
        return random.choice(PASS_TEMPLATES).format(used=used)
    if detail.startswith("wrong_pos:"):
        actual_pos = _POS_READABLE.get(detail.split(":", 1)[1], "a different form")
        target_pos = _POS_READABLE.get(SPACY_POS.get(word_entry["part_of_speech"]), "different")
        if snippet:
            return random.choice([
                f"In \"{snippet}\", use '{word}' as {target_pos}, not {actual_pos}.",
                f"Almost — '{word}' should be {target_pos} there, not {actual_pos} (you said \"{snippet}\").",
            ])
        return random.choice(WRONG_POS_TEMPLATES).format(
            word=word, actual_pos=actual_pos, target_pos=target_pos
        )
    if snippet:
        return random.choice([
            f"I didn't hear '{word}' — you said \"{snippet}\"; try weaving it in.",
            f"'{word}' didn't come through; you went with \"{snippet}\" instead.",
            f"Almost — try '{word}' in a sentence like \"{snippet}\".",
        ])
    return random.choice(MISSING_TEMPLATES).format(word=word)


def _ensure_word_progress(progress, wid, now):
    if wid not in progress["words"]:
        progress["words"][wid] = {
            "bucket": 0,
            "next_review_at": now + BUCKET_INTERVALS_SEC[0],
            "times_practiced": 0,
            "times_passed": 0,
        }


def _update_bucket(progress, wid, passed, now):
    rec = progress["words"][wid]
    bucket = rec.get("bucket", 0)
    bucket = min(bucket + 1, len(BUCKET_INTERVALS_SEC) - 1) if passed else max(bucket - 1, 0)
    rec["bucket"] = bucket
    rec["next_review_at"] = now + BUCKET_INTERVALS_SEC[bucket]
    rec["times_practiced"] = rec.get("times_practiced", 0) + 1
    if passed:
        rec["times_passed"] = rec.get("times_passed", 0) + 1


# ---------------------------------------------------------------- web

app = Flask(__name__)

PAGE = """<!doctype html>
<html><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vocabulary Improver</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin:0; min-height:100vh; background:#0f1115; color:#eee;
         font:16px/1.5 system-ui,-apple-system,sans-serif;
         display:flex; flex-direction:column; align-items:center; justify-content:center;
         padding:24px; gap:18px; }
  /* .display simulates the physical robot's actual screen: the 3.2" 320x240
     rectangular panel we're building against, at the same 17px font size
     already deployed on that hardware -- so what fits here is what fits
     there, not a rough approximation. */
  .display { width:320px; height:240px; border-radius:12px; background:#000;
             border:1px solid #262a33;
             display:flex; align-items:center; justify-content:center; overflow:hidden; }
  .display-inner { width:280px; max-height:220px; overflow:hidden;
                    font-size:17px; line-height:26px; color:#f2f2f2; text-align:center;
                    white-space:pre-wrap; }
  /* Variable-reward flourish: plain monospace ASCII motion, no color coding
     (colorless on purpose) -- the novelty is in which animation plays and
     how it moves, not in hue. */
  .display-inner.reward { font-family: 'Courier New', monospace; font-size:22px;
                           letter-spacing:2px; white-space:pre; }
  button { width:320px; padding:15px; font:inherit; font-weight:600;
           background:#4a6cf7; color:#fff; border:0; border-radius:10px; cursor:pointer; }
  button:disabled { background:#2a2f3b; color:#666; cursor:default; }
  button.secondary { background:#232838; color:#c7ccdb; margin-top:8px; }
  .center { text-align:center; }
  .muted { color:#8a8f9c; font-size:14px; }
  .stat-grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; width:320px; }
  .stat { background:#12141a; border-radius:10px; padding:16px; text-align:center; }
  .stat .num { font-size:28px; font-weight:700; }
  .stat .label { font-size:12px; color:#8a8f9c; margin-top:4px; }
  .countdown { font-variant-numeric: tabular-nums; }
  .mic-btn-big { background:#4a6cf7; color:#fff; padding:20px; font-size:17px;
                 display:flex; align-items:center; justify-content:center; gap:10px; }
  .mic-btn-big.listening { background:#c43d5c; }
  .wave { display:inline-flex; align-items:center; justify-content:center; gap:4px; height:18px; }
  .wave span { width:4px; height:6px; background:#fff; border-radius:2px;
               animation: wave 0.9s ease-in-out infinite; }
  .wave span:nth-child(2) { animation-delay: 0.15s; }
  .wave span:nth-child(3) { animation-delay: 0.3s; }
  .wave span:nth-child(4) { animation-delay: 0.45s; }
  @keyframes wave { 0%,100% { height:6px; } 50% { height:18px; } }
  .live-transcript { min-height:22px; text-align:center; font-size:14px; color:#8a8f9c;
                      font-style:italic; width:320px; }
</style>
</head><body>
<div id="content" class="center muted">Connecting...</div>
<script>
let state = null;
let pending = null;   // the word currently being shown for practice
let mode = null;       // "review" | "new" | "waiting" | "summary"
let currentDisplayText = '';   // what the .display box shows when not mid-feedback

function esc(s) { return (s || "").replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

async function fetchState() {
  const r = await fetch('/api/state');
  state = await r.json();
  render();
}

function render() {
  const content = document.getElementById('content');

  if (state.due_review) {
    mode = 'review';
    pending = state.due_review;
    content.innerHTML = wordCard(pending);
    wireForm();
    return;
  }

  if (state.new_words && state.new_words.length) {
    mode = 'new';
    pending = state.new_words[0];
    content.innerHTML = wordCard(pending);
    wireForm();
    return;
  }

  mode = 'waiting';
  content.innerHTML = waitingCard();
  wireCountdown();
}

function wordCard(w) {
  currentDisplayText = `${w.word}\n${w.definition}\n\nE.g. "${w.example_sentence}"`;
  return `
    <div class="display"><div class="display-inner" id="displayInner">${esc(currentDisplayText)}</div></div>
    <button type="button" id="micBtn" class="mic-btn-big">Tap to speak</button>
    <div id="liveTranscript" class="live-transcript"></div>
    <div id="feedbackBox"></div>
  `;
}

function waitingCard() {
  const stats = state.session;
  return `
    <div class="stat-grid">
      <div class="stat"><div class="num">${stats.learned}</div><div class="label">words learned</div></div>
      <div class="stat"><div class="num">${stats.practiced}</div><div class="label">practiced</div></div>
    </div>
    <p class="muted">Next new words in <span class="countdown" id="cd">0:00</span></p>
    <p class="muted" style="font-size:13px">(Reviews will interrupt automatically the moment one comes due.)</p>
  `;
}

function wireCountdown() {
  clearInterval(window._cdTimer);
  let secs = state.seconds_until_next_cycle;
  const el = document.getElementById('cd');
  const tick = () => {
    if (!el) return;
    const m = Math.floor(secs / 60), s = secs % 60;
    el.textContent = `${m}:${String(s).padStart(2,'0')}`;
    if (secs <= 0) { clearInterval(window._cdTimer); fetchState(); }
    secs -= 1;
  };
  tick();
  window._cdTimer = setInterval(tick, 1000);
}

function wireForm() {
  document.getElementById('micBtn').addEventListener('click', toggleSpeech);
}

// --- Speech input (Web Speech API -- Chrome only, sends audio to Google's
// servers for transcription. This is a fast way to test the mic-button UX;
// it is NOT the offline path that ships to the Pi (that's Vosk, per the
// PRD). Swapping this out later doesn't change anything else in the flow.
//
// One button: tap to start listening. `continuous = false` means the
// browser's own pause/silence detection stops listening automatically the
// moment you stop talking -- no second tap needed -- and the result is
// submitted for analysis immediately.
//
// The browser's own built-in pause detection (what `continuous = false`
// relies on) is quite aggressive -- often well under 2 seconds -- and cuts
// people off mid-thought. Real speech has natural pauses (breathing,
// thinking of the next word), so instead we run `continuous = true` and
// implement our own adaptive silence timeout, in two tiers rather than one
// fixed number:
//   - Before any speech is heard: a long, generous window (people may need
//     a moment to start).
//   - After speech has started and then gone quiet: a much shorter window --
//     once someone is mid-flow, a couple seconds of silence is a strong
//     signal they're actually done, and waiting much longer than that just
//     reads as the app being stuck.
let recognition = null;
let recognizing = false;
let silenceTimer = null;
let hasHeardSpeech = false;
const INITIAL_SILENCE_MS = 6000;   // grace period before any speech at all
const TRAILING_SILENCE_MS = 2000;  // once talking has started, react promptly

function resetSilenceTimer() {
  clearTimeout(silenceTimer);
  const ms = hasHeardSpeech ? TRAILING_SILENCE_MS : INITIAL_SILENCE_MS;
  silenceTimer = setTimeout(() => {
    if (recognition && recognizing) recognition.stop();
  }, ms);
}

function toggleSpeech() {
  const micBtn = document.getElementById('micBtn');
  const liveEl = document.getElementById('liveTranscript');

  if (recognizing) {
    clearTimeout(silenceTimer);
    recognition && recognition.stop();
    return;
  }

  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    micBtn.textContent = 'Speech not supported here, try Chrome';
    micBtn.disabled = true;
    return;
  }

  recognition = new SR();
  recognition.continuous = true;
  recognition.interimResults = true;
  recognition.lang = 'en-US';

  let finalTranscript = '';
  hasHeardSpeech = false;

  recognition.onstart = () => {
    recognizing = true;
    micBtn.innerHTML = 'Listening <span class="wave"><span></span><span></span><span></span><span></span></span>';
    micBtn.classList.add('listening');
    liveEl.textContent = '';
    resetSilenceTimer();
  };

  recognition.onresult = (event) => {
    let interim = '';
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const transcript = event.results[i][0].transcript;
      if (event.results[i].isFinal) {
        finalTranscript += transcript + ' ';
      } else {
        interim += transcript;
      }
    }
    const combined = (finalTranscript + interim).trim();
    if (combined) hasHeardSpeech = true;   // switches to the shorter, snappier timeout
    liveEl.textContent = combined;
    resetSilenceTimer();
  };

  recognition.onerror = (event) => {
    clearTimeout(silenceTimer);
    recognizing = false;
    micBtn.classList.remove('listening');
    micBtn.textContent = event.error === 'not-allowed'
      ? 'Mic permission denied, check browser settings'
      : 'Tap to speak';
  };

  recognition.onend = () => {
    clearTimeout(silenceTimer);
    recognizing = false;
    micBtn.classList.remove('listening');
    const text = finalTranscript.trim();
    if (text) {
      submitAttempt(text);   // sustained silence -> auto-submit, no extra tap
    } else {
      micBtn.textContent = 'Tap to speak';
    }
  };

  recognition.start();
}

// Variable reward (Hook Model): a different short ASCII flourish each time
// you succeed -- the unpredictability of *which* animation plays is what
// makes it read as a reward rather than a static checkmark. Colorless by
// design; the motion carries the effect, not hue.
//
// The whole reward moment (flourish + settled feedback with a lingering
// pulse) runs for REWARD_TOTAL_MS ~3s, so it reads as a satisfying pause
// to enjoy rather than a blip you'd miss if you looked away. "Continue"
// only appears once it's done settling.
const REWARD_ANIMATIONS = [
  ['.', '*', '**', '*.*', '.:*:.', ' *  '],
  ['_', '\\_', "\\_/", "\\_/'", " \\_/' "],
  ['-', '->', '-->', '--->', '=D>'],
  ['o', 'o.', 'o.O', 'o.O.o', '.o.O.o.'],
];
const TRAIL_PULSE_FRAMES = ['.', '*', '.', ' '];
const REWARD_TOTAL_MS = 3000;
const BUILDUP_FRAME_MS = 220;
const TRAIL_FRAME_MS = 450;

function playBuildup(el) {
  return new Promise((resolve) => {
    const frames = REWARD_ANIMATIONS[Math.floor(Math.random() * REWARD_ANIMATIONS.length)];
    el.classList.add('reward');
    let i = 0;
    const iv = setInterval(() => {
      el.textContent = frames[i];
      i += 1;
      if (i >= frames.length) {
        clearInterval(iv);
        el.classList.remove('reward');
        resolve();
      }
    }, BUILDUP_FRAME_MS);
  });
}

// Feedback text stays visible and readable; a small pulse underneath keeps
// the moment feeling alive without competing with the text for attention.
function playSettledReward(el, feedbackHtml, durationMs) {
  return new Promise((resolve) => {
    el.innerHTML = `<div>${feedbackHtml}</div>` +
      `<div id="trailAccent" style="margin-top:10px;font-family:'Courier New',monospace;font-size:16px;"></div>`;
    const trailEl = document.getElementById('trailAccent');
    const start = Date.now();
    let i = 0;
    const iv = setInterval(() => {
      if (Date.now() - start >= durationMs) {
        clearInterval(iv);
        if (trailEl) trailEl.textContent = '';
        resolve();
        return;
      }
      if (trailEl) trailEl.textContent = TRAIL_PULSE_FRAMES[i % TRAIL_PULSE_FRAMES.length];
      i += 1;
    }, TRAIL_FRAME_MS);
  });
}

async function submitAttempt(text) {
  if (!text) return;
  const micBtn = document.getElementById('micBtn');
  const liveEl = document.getElementById('liveTranscript');
  const displayInner = document.getElementById('displayInner');
  micBtn.disabled = true;
  micBtn.textContent = 'Analyzing...';
  liveEl.textContent = '';

  const r = await fetch('/api/practice', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({word_id: pending.id, attempt: text}),
  });
  const result = await r.json();
  micBtn.style.display = 'none';   // analysis is done -- don't leave "Analyzing..." showing through the reward

  // Feedback renders inside the same .display box, at the same size, as
  // the word did -- this is exactly the text that would stream onto the
  // real screen, so seeing it clip (or not) here is the real answer.
  if (result.passed) {
    const buildupStart = Date.now();
    await playBuildup(displayInner);
    displayInner.style.color = '#8ee6b2';
    const remaining = Math.max(0, REWARD_TOTAL_MS - (Date.now() - buildupStart));
    await playSettledReward(displayInner, esc(result.feedback), remaining);
  } else {
    displayInner.textContent = result.feedback;
    displayInner.style.color = '#f0a7a7';
  }

  const box = document.getElementById('feedbackBox');
  box.innerHTML = `<button class="secondary" id="continueBtn">${result.passed ? 'Continue' : 'Try again'}</button>`;

  document.getElementById('continueBtn').addEventListener('click', () => {
    if (result.passed) {
      fetchState();
    } else {
      micBtn.style.display = 'flex';
      micBtn.disabled = false;
      micBtn.textContent = 'Tap to speak';
      displayInner.textContent = currentDisplayText;
      displayInner.style.color = '#f2f2f2';
      box.innerHTML = '';
    }
  });
}

fetchState();
// Only poll while idle/waiting (to catch a newly-due review or unlocked
// words). Never poll while a word card + textarea is showing -- re-render
// would wipe out whatever the user is mid-typing and steal focus.
setInterval(() => { if (mode === 'waiting') fetchState(); }, 4000);
</script>
</body></html>
"""


@app.route("/")
def index():
    return render_template_string(PAGE)


def _compute_pending(progress, now):
    """Determine what should be shown right now: a due review, freshly
    unlocked new words, or neither (waiting). Mutates progress in place
    when new words unlock (marks them delivered) -- shared by both
    /api/state (browser) and /display_state (ESP32) so they never disagree
    about what's currently due.
    """
    due_ids = _due_review_ids(progress, now)
    due_review = None
    if due_ids:
        due_review = _bank_by_id[due_ids[0]]

    new_words = []
    if not due_review:
        elapsed_ok = (now - progress["last_cycle_at"]) >= CYCLE_INTERVAL_SEC
        first_time = progress["last_cycle_at"] == 0
        if elapsed_ok or first_time:
            undelivered = [w for w in _word_bank if w["id"] not in progress["delivered_ids"]]
            # Random, not bank order -- the bank was previously served
            # alphabetically, so every session opened with the same first
            # words and felt scripted rather than surprising.
            batch = random.sample(undelivered, min(NEW_WORDS_PER_CYCLE, len(undelivered)))
            if batch:
                for w in batch:
                    progress["delivered_ids"].append(w["id"])
                    _ensure_word_progress(progress, w["id"], now)
                progress["last_cycle_at"] = now
                progress["session"]["learned"] += len(batch)
                new_words = batch
                _save_progress(progress)

    return due_review, new_words


@app.route("/api/state")
def api_state():
    with _lock:
        now = time.time()
        progress = _progress
        due_review, new_words = _compute_pending(progress, now)

        seconds_until_next_cycle = max(
            0, int(CYCLE_INTERVAL_SEC - (now - progress["last_cycle_at"]))
        ) if progress["last_cycle_at"] else 0

        return jsonify(
            due_review=due_review,
            new_words=new_words,
            seconds_until_next_cycle=seconds_until_next_cycle,
            session=progress["session"],
        )


def _run_mic_test():
    """Record a few seconds, show and speak back what was heard."""
    global _mic_test_active
    try:
        _set_robot_display("Mic test\n\nSpeak now,\nI'm recording", "thinking")

        def _on_partial(text):
            if text:
                safe = speech_input.display_safe(text)
                _set_robot_display(f"Mic test\n\nI hear:\n{safe}", "heard")

        try:
            attempt, peak = speech_input.listen_once(on_partial=_on_partial)
        except Exception as exc:
            print(f"mic test error: {exc}")
            _set_robot_display(
                "Mic test\n\nThe microphone is busy\nor unavailable.\nTry again in a moment.",
                "error",
                ttl_sec=8,
            )
            return

        heard = speech_input.display_safe((attempt or "").strip())
        if heard:
            _set_robot_display(f"Mic test\n\nI heard:\n{heard}", "pass", ttl_sec=14)
            if speech_output:
                speech_output.queue_speech_async(f"I heard: {heard}")
        else:
            _set_robot_display(
                "Mic test\n\nI heard nothing.\nSpeak closer to the mic\nand try again.",
                "fail",
                ttl_sec=10,
            )
            if speech_output:
                speech_output.queue_speech_async(
                    "I heard nothing. Speak closer to the microphone and try again."
                )
    finally:
        _mic_test_active = False


@app.route("/start_listen", methods=["GET", "POST"])
def start_listen():
    """ESP32 Listen button: begin continuous live captions."""
    if speech_input is None:
        return jsonify(error="microphone unavailable"), 503
    if _recording_active:
        # Already listening — treat as success so a double-tap doesn't feel broken.
        return jsonify(ok=True, already=True)
    _stop_listen_event.clear()
    _start_listen_event.set()
    _set_robot_display("Listening...", "live")
    return jsonify(ok=True)


@app.route("/stop_listen", methods=["GET", "POST"])
def stop_listen():
    """ESP32 Stop button: end the current live-caption session."""
    _stop_listen_event.set()
    if _session_stop is not None:
        _session_stop.set()
    return jsonify(ok=True)


@app.route("/test_mic", methods=["GET", "POST"])
def test_mic():
    """ESP32 'Test mic' button: record, then show and speak back what was heard."""
    global _mic_test_active
    if speech_input is None or not speech_input.model_ready():
        return jsonify(error="microphone/ASR unavailable"), 503
    if _mic_test_active:
        return jsonify(ok=False, error="test already running"), 429
    _mic_test_active = True
    threading.Thread(target=_run_mic_test, daemon=True).start()
    return jsonify(ok=True)


@app.route("/test_speaker", methods=["GET", "POST"])
def test_speaker():
    """ESP32 'Test speaker' button: play a fixed phrase at full volume."""
    if speech_output is None:
        return jsonify(error="speech unavailable"), 503
    speech_output.queue_speech_async(
        "Speaker test. One, two, three. This is my voice at full volume."
    )
    return jsonify(ok=True)


@app.route("/say", methods=["GET", "POST"])
def say():
    """Speak arbitrary text on the ESP32 speaker — handy for volume tests.
    Usage: curl 'http://akash.local:5001/say?text=hello'"""
    if speech_output is None:
        return jsonify(error="speech unavailable"), 503
    text = (request.values.get("text") or "").strip()
    if not text:
        text = "This is a volume test. One, two, three. Can you hear me clearly?"
    speech_output.queue_speech_async(text)
    return jsonify(ok=True, text=text)


@app.route("/speech.wav")
def speech_wav():
    """Latest TTS clip for the ESP32 speaker (GPIO 26)."""
    if speech_output is None:
        return "", 503
    path = speech_output.wav_path()
    if not path.is_file():
        return "", 404
    return send_file(path, mimetype="audio/wav")


@app.route("/display_state")
def display_state():
    """Polled by the ESP32 satellite display over Wi-Fi (~8x/sec).

    Shows word cards, and during robot practice overlays listening /
    analyzing / feedback from the Pi microphone (Vosk + spaCy).
    In MIC_ONLY mode the screen is only live captions.
    """
    global _last_spoken_wid
    with _lock:
        now = time.time()
        if _robot_display["until"] and now >= _robot_display["until"]:
            _robot_display["text"] = None
            _robot_display["state"] = None
            _robot_display["until"] = 0.0

        if _robot_display_active(now):
            return _display_json(text=_robot_display["text"], state=_robot_display["state"])

        if MIC_ONLY:
            return _display_json(text="Ready\n\nTap Listen\nto speak", state="idle")

        progress = _progress
        due_review, new_words = _compute_pending(progress, now)
        word = due_review or (new_words[0] if new_words else None)

        if word:
            # Dictionary entries chain clauses with semicolons — show only the
            # first clause so the screen reads like a person, not a dictionary.
            definition = word["definition"].split(";")[0].strip()
            text = f"{word['word']}\n{definition}\n\nFor example:\n{word['example_sentence']}"
            if due_review:
                text += "\n\nSay it in a sentence,\nI'm listening"
            wid = word["id"]
            if speech_output and wid != _last_spoken_wid:
                _last_spoken_wid = wid
                ex = word.get("example_sentence", "")
                if ex:
                    speech_output.queue_speech_async(
                        f"{word['word']}. For example: {ex}"
                    )
            return _display_json(text=text, state="review" if due_review else "new")

        _last_spoken_wid = None
        return _display_json(text="Ready when you are", state="idle")


@app.route("/touch_next", methods=["POST"])
def touch_next():
    """ESP32 touch: start listening immediately for the current review word."""
    _listen_trigger.set()
    return "", 204


@app.route("/api/mic_health")
def api_mic_health():
    if speech_input is None:
        return jsonify(error="speech_input not installed"), 503
    return jsonify(speech_input.mic_health_check())


@app.route("/api/practice", methods=["POST"])
def api_practice():
    body = request.get_json(force=True)
    wid = body.get("word_id")
    attempt = (body.get("attempt") or "").strip()
    result = _submit_practice(wid, attempt)
    if not result:
        return jsonify(error="bad request"), 400
    return jsonify(passed=result["passed"], feedback=result["feedback"])


@app.route("/test_servo", methods=["GET", "POST"])
def test_servo():
    """ESP32 Servo button: sweep the Pi-wired SG90 (GPIO18) so the user can
    visually confirm it's connected and moving."""
    if servo_control is None:
        return jsonify(ok=False, error="servo_control module missing"), 503
    result = servo_control.test_sweep()
    return jsonify(result), (200 if result.get("ok") else 503)


# ============================================================================
# LEARNING MODE
# ============================================================================
# Backend for the CYD's Learning Mode UI: word+synonyms+example delivery,
# on-demand TTS, a dedicated listen session (separate state from Testing
# Mode's, so the two can never cross-contaminate), and fast offline
# pass/fail feedback. Deliberately skips the LLM polish step
# (llm_feedback.generate_feedback) that Testing Mode's practice flow uses --
# that prompt is explicitly tuned to NOT praise good answers ("do not add
# praise like 'good job'"), which is the opposite of what this UX wants
# ("Great work!" on a good attempt), and adds latency/failure-mode risk
# (Ollama being slow or down) to the most demo-critical moment in the flow.
# The existing rule-based _check_usage()/_feedback_text() pipeline (spaCy,
# instant, offline) already produces exactly the kind of specific
# one-sentence feedback this needs.

_WN_POS = {"noun": "n", "verb": "v", "adjective": "a", "adverb": "r"}

# The CYD renders with fixed bitmap fonts and its JSON reader only decodes
# \n and \" -- a \uXXXX escape (which Flask's jsonify emits for any
# non-ASCII char) reaches the screen as literal garbage like "u2014".
# The feedback templates use typographic dashes and curly quotes, so fold
# those to ASCII before they ever go out.
_ASCII_FOLD = {
    "—": "--",   # em dash
    "–": "-",    # en dash
    "‘": "'",    # curly quotes
    "’": "'",
    "“": '"',
    "”": '"',
    "…": "...",  # ellipsis
}


def _ascii_safe(text: str) -> str:
    for bad, good in _ASCII_FOLD.items():
        text = text.replace(bad, good)
    return text.encode("ascii", "ignore").decode("ascii")


# The CYD shows the example on a fixed, non-scrolling area (~5 wrapped
# lines). Bank entries are mostly short, but a long one would run past the
# bottom edge -- and since the speaker reads the FULL text, the user would
# hear an ending that was never on screen. Trim here, once, so the spoken
# and displayed versions can't diverge.
_EXAMPLE_MAX_CHARS = 95


def _short_example(text: str) -> str:
    text = _ascii_safe((text or "").strip())
    if len(text) <= _EXAMPLE_MAX_CHARS:
        return text
    # Prefer cutting at a clause boundary, else at the last whole word.
    head = text[:_EXAMPLE_MAX_CHARS]
    for sep in ("; ", ", "):
        idx = head.rfind(sep)
        if idx > _EXAMPLE_MAX_CHARS // 2:
            return head[:idx].rstrip(" ,;") + "."
    idx = head.rfind(" ")
    return (head[:idx] if idx > 0 else head).rstrip(" ,;") + "."


def _synonyms_for(word_entry: dict, n: int = 2) -> list[str]:
    """Curated synonyms from the word bank, falling back to WordNet.

    The bank (see curate_word_bank.py) now ships two hand-checked synonyms
    per word, which is strongly preferred: WordNet's output was unusable
    for teaching -- it returned "analyse" as a synonym for "analyze" (a
    spelling variant that teaches nothing) and pulled in senses from the
    wrong domain entirely. The WordNet path stays only as a fallback for
    any entry lacking curated synonyms.
    """
    curated = word_entry.get("synonyms") or []
    curated = [s for s in curated if s and s.lower() != word_entry["word"].lower()]
    if len(curated) >= n:
        return curated[:n]

    try:
        from nltk.corpus import wordnet as wn
    except Exception:
        return []
    word = word_entry["word"]
    wn_pos = _WN_POS.get(word_entry.get("part_of_speech", ""))
    seen: list[str] = []
    try:
        synsets = wn.synsets(word, pos=wn_pos) if wn_pos else wn.synsets(word)
        for syn in synsets:
            for lemma in syn.lemmas():
                name = lemma.name()
                if "_" in name or "-" in name:
                    continue
                if name.lower() == word.lower():
                    continue
                if name not in seen:
                    seen.append(name)
    except Exception as exc:
        print(f"learning: wordnet lookup failed for {word!r}: {exc}")
    return seen[:n]


# Separate from Testing Mode's _recording_active/_start_listen_event/etc --
# kept fully isolated rather than shared, since the two flows have
# different completion semantics (no-speech abort, different feedback
# path) and only one is ever the active screen at a time anyway.
_learning_lock = threading.Lock()
_learning_listen_active = False
_learning_session_stop = None
_learning_state = {
    "status": "idle",      # idle | listening | no_speech | done
    "text": "",
    "word_id": None,
}


def _learning_listen_worker(word_id: str, session_stop: threading.Event) -> None:
    global _learning_listen_active

    def _on_partial(text: str) -> None:
        with _learning_lock:
            _learning_state["text"] = text

    def _on_no_speech() -> None:
        with _learning_lock:
            _learning_state["status"] = "no_speech"

    try:
        speech_input.listen_live(
            _on_partial,
            stop_event=session_stop,
            no_speech_timeout_sec=10.0,
            on_no_speech_timeout=_on_no_speech,
        )
    except Exception as exc:
        print(f"learning: listen error: {exc}")
        with _learning_lock:
            _learning_state["status"] = "no_speech"
        return

    with _learning_lock:
        if _learning_state["status"] == "listening":
            # Loop exited some other way (auto-stop-after-speech, manual
            # stop). Only call it a completed attempt if we actually got
            # words -- a stray noise burst can trip voice detection without
            # producing any transcript, and submitting an empty attempt
            # would just surface a confusing error instead of the normal
            # "didn't hear you" retry.
            if _learning_state["text"].strip():
                _learning_state["status"] = "done"
            else:
                _learning_state["status"] = "no_speech"
        _learning_listen_active = False


@app.route("/learning/word")
def learning_word():
    """Current word to teach: due review takes priority over a fresh word,
    same policy _compute_pending() already uses for Testing/browser UIs.

    ?force=1: bypass CYCLE_INTERVAL_SEC's normal pacing and hand back the
    next undelivered word immediately, regardless of when the last one
    went out. Entering Learning Mode is meant to show a word within ~10s
    every time (not just the very first time this progress.json is ever
    used) -- without this, that only worked once, since _compute_pending's
    own "first_time" fast-path gets consumed the first time anything calls
    it (including, as it turns out, curl testing during development)."""
    with _lock:
        now = time.time()
        due_review, new_words = _compute_pending(_progress, now)
        word = due_review or (new_words[0] if new_words else None)
        if not word and request.values.get("force") == "1":
            undelivered = [w for w in _word_bank if w["id"] not in _progress["delivered_ids"]]
            if undelivered:
                word = random.choice(undelivered)   # see _compute_pending: not bank order
                _progress["delivered_ids"].append(word["id"])
                _ensure_word_progress(_progress, word["id"], now)
                _progress["last_cycle_at"] = now
                _progress["session"]["learned"] += 1
                _save_progress(_progress)
    if not word:
        return jsonify(ok=False, error="no word available"), 404
    return jsonify(
        ok=True,
        word_id=word["id"],
        word=word["word"],
        part_of_speech=word.get("part_of_speech", ""),
        definition=word.get("definition", "").split(";")[0].strip(),
        example=_short_example(word.get("example_sentence", "")),
        synonyms=_synonyms_for(word),
    )


@app.route("/learning/speak", methods=["POST"])
def learning_speak():
    """Speaker-icon tap: speak the word + its example sentence."""
    if speech_output is None:
        return jsonify(ok=False, error="speech unavailable"), 503
    wid = (request.values.get("word_id") or "").strip()
    word = _bank_by_id.get(wid)
    if not word:
        return jsonify(ok=False, error="unknown word_id"), 400
    example = _short_example(word.get("example_sentence", ""))
    text = f"{word['word']}. For example: {example}" if example else word["word"]

    # ?prepare=1 -- fire-and-forget pre-render, issued as soon as the word
    # appears on screen. Piper takes a few seconds, so synthesizing on the
    # button tap made the speaker feel laggy; by the time the user actually
    # taps, this has usually already finished.
    if request.values.get("prepare") == "1":
        if not speech_output.already_synthesized(text):
            speech_output.queue_speech_async(text)
        return jsonify(ok=True, prepared=True)

    # Tap path. If the pre-render already produced exactly this clip,
    # there's nothing to do and we return instantly.
    if speech_output.already_synthesized(text):
        return jsonify(ok=True, cached=True)

    # Otherwise synthesize SYNCHRONOUSLY (unlike the _async used elsewhere):
    # only return once Piper has actually written the WAV. The async version
    # returns instantly, which left the CYD guessing when the file was ready
    # -- it raced synthesis and played the PREVIOUS clip instead (tapping the
    # speaker would say the last round's feedback line). Flask runs threaded,
    # so blocking this one request is harmless.
    speech_output.queue_speech(text)
    return jsonify(ok=True)


@app.route("/learning/listen/start", methods=["POST"])
def learning_listen_start():
    global _learning_listen_active, _learning_session_stop
    if speech_input is None:
        return jsonify(ok=False, error="speech_input unavailable"), 503
    wid = (request.values.get("word_id") or "").strip()
    with _learning_lock:
        if _learning_listen_active:
            return jsonify(ok=True, already=True)
        _learning_listen_active = True
        _learning_state["status"] = "listening"
        _learning_state["text"] = ""
        _learning_state["word_id"] = wid
        session_stop = threading.Event()
        _learning_session_stop = session_stop
    threading.Thread(
        target=_learning_listen_worker, args=(wid, session_stop), daemon=True
    ).start()
    return jsonify(ok=True)


@app.route("/learning/listen/status")
def learning_listen_status():
    with _learning_lock:
        return jsonify(dict(_learning_state))


@app.route("/learning/listen/stop", methods=["POST"])
def learning_listen_stop():
    with _learning_lock:
        if _learning_session_stop is not None:
            _learning_session_stop.set()
    return jsonify(ok=True)


@app.route("/learning/submit", methods=["POST"])
def learning_submit():
    """Fast offline pass/fail + one-sentence feedback for the practiced
    sentence -- see the module docstring above for why this skips the LLM
    polish step Testing Mode's practice flow uses."""
    wid = (request.values.get("word_id") or "").strip()
    attempt = (request.values.get("attempt") or "").strip()
    word = _bank_by_id.get(wid)
    if not word or not attempt:
        return jsonify(ok=False, error="bad request"), 400

    passed, detail, matched_text = _check_usage(word, attempt)
    if passed:
        feedback = "Great work!"
    else:
        feedback = _ascii_safe(_feedback_text(word, passed, detail, matched_text, attempt))

    with _lock:
        now = time.time()
        _ensure_word_progress(_progress, wid, now)
        _update_bucket(_progress, wid, passed, now)
        _progress["session"]["practiced"] += 1
        if passed:
            _progress["session"]["passed"] += 1
            _progress["session"]["streak"] += 1
        else:
            _progress["session"]["streak"] = 0
        _save_progress(_progress)

    if speech_output:
        speech_output.queue_speech_async(feedback)

    return jsonify(ok=True, passed=passed, feedback=feedback, attempt=attempt)


if __name__ == "__main__":
    if speech_input:
        speech_input.preload_models()
    if xiao_mic:
        xiao_mic.start_server()
    _start_robot_listener()
    print(f"vocab app: {len(_word_bank)} words in bank, cycle={CYCLE_INTERVAL_SEC}s, "
          f"buckets={BUCKET_INTERVALS_SEC}s")
    app.run(host="0.0.0.0", port=PORT, threaded=True)
