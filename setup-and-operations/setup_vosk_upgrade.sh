#!/usr/bin/env bash
# Upgrade Vosk to the larger, more accurate English model (~128 MB).
set -euo pipefail

VENV="${HOME}/venv-vocab"
MODEL_DIR="${HOME}/vosk-model-en-us-0.22-lgraph"
MODEL_URL="https://alphacephei.com/vosk/models/vosk-model-en-us-0.22-lgraph.zip"

source "${VENV}/bin/activate"
pip install -q vosk requests

if [[ ! -d "${MODEL_DIR}" ]]; then
  echo "==> Downloading vosk-model-en-us-0.22-lgraph (~128 MB)..."
  tmp="$(mktemp -d)"
  curl -L "${MODEL_URL}" -o "${tmp}/model.zip"
  unzip -q "${tmp}/model.zip" -d "${HOME}"
  rm -rf "${tmp}"
fi

export VOSK_MODEL_DIR="${MODEL_DIR}"
echo "==> Model ready at ${MODEL_DIR}"
echo "Restart vocab app: ~/start_vocab_robot.sh"
