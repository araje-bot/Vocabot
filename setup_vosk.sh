#!/usr/bin/env bash
# Install offline Vosk ASR for the Pi vocab robot.
set -euo pipefail

VENV="${HOME}/venv-vocab"
MODEL_DIR="${HOME}/vosk-model-small-en-us-0.15"
MODEL_URL="https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"

echo "==> Python venv: ${VENV}"
source "${VENV}/bin/activate"
pip install -q vosk

if [[ ! -d "${MODEL_DIR}" ]]; then
  echo "==> Downloading Vosk small English model (~40 MB)..."
  tmp="$(mktemp -d)"
  curl -L "${MODEL_URL}" -o "${tmp}/model.zip"
  unzip -q "${tmp}/model.zip" -d "${HOME}"
  rm -rf "${tmp}"
fi

echo "==> Model at ${MODEL_DIR}"
python3 - <<'PY'
from speech_input import mic_health_check
import json
print(json.dumps(mic_health_check(), indent=2))
PY

echo "Done. Restart vocab_app to enable robot listening."
