#!/usr/bin/env bash
# Start the vocab robot brain on the Pi (mic + display server).
set -euo pipefail
pkill -f "python3 -P -u /home/akash/vocab_app.py" 2>/dev/null || true
sleep 1
source "${HOME}/venv-vocab/bin/activate"
unset MIC_DEVICE || true
export WHISPER_BIN="${WHISPER_BIN:-${HOME}/whisper.cpp/build/bin/whisper-cli}"
export WHISPER_MODEL="${WHISPER_MODEL:-${HOME}/whisper.cpp/models/ggml-base.en.bin}"
# Small Vosk = fast draft captions; Whisper (base.en, in-process) re-checks
# each finalized phrase in the background and swaps in the more accurate
# text -- this is what actually saves accented/non-native/British speech,
# since Vosk's tiny graph model alone is weak on pronunciation it wasn't
# trained on. base.en (not tiny.en) because the correction now runs in the
# background (doesn't block the reply anymore) so the accuracy is worth the
# extra second or two -- tiny.en wasn't accurate enough on real accents.
export VOSK_MODEL_DIR="${VOSK_MODEL_DIR:-${HOME}/vosk-model-small-en-us-0.15}"
export FASTER_WHISPER_MODEL="${FASTER_WHISPER_MODEL:-base.en}"
export WHISPER_LIVE_CORRECT="${WHISPER_LIVE_CORRECT:-1}"
# Smallest useful local LLM for feedback (when not in mic-only mode).
export OLLAMA_MODEL="${OLLAMA_MODEL:-gemma3:270m}"
export ASR_REPAIR_MODEL="${ASR_REPAIR_MODEL:-gemma3:270m}"
export USE_ASR_REPAIR="${USE_ASR_REPAIR:-0}"
export MIC_ONLY="${MIC_ONLY:-1}"
cd /tmp
exec python3 -P -u "${HOME}/vocab_app.py"
