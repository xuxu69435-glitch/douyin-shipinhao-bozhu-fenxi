#!/usr/bin/env bash
# Run with bash from a prepared Linux build environment. No automatic dependency installation.
set -euo pipefail
cd "$(dirname "$0")/.."
python_bin="${PYTHON:-backend/.venv/bin/python}"
host="$(rustc -vV | awk '/^host: /{print $2}')"
[[ "$host" == *-linux-* ]] || { echo "A native Linux Rust host is required." >&2; exit 1; }
for tool in ffprobe ffmpeg tesseract; do command -v "$tool" >/dev/null; done
tesseract --list-langs | grep -qx chi_sim
"$python_bin" -c 'from pathlib import Path; from hashlib import sha256
import sys
sys.path.insert(0, "backend")
from app.soundtrack import SHA
if sha256(Path(".media/yamnet/yamnet.onnx").read_bytes()).hexdigest() != SHA:
    raise SystemExit("Check YAMNet files with scripts/prepare_soundtrack.py")'
opts=()
for dist in fastapi sqlalchemy uvicorn faster-whisper av ctranslate2 onnxruntime; do
    opts+=(--copy-metadata "$dist")
done
if "$python_bin" -c 'import importlib.util,sys; sys.exit(importlib.util.find_spec("f2") is None)'; then
    opts+=(--collect-all f2 --copy-metadata f2 --hidden-import f2.apps.douyin.crawler)
fi
for file in yamnet.onnx NOTICE.txt LICENSE yamnet_class_map.csv; do
    opts+=(--add-data ".media/yamnet/$file:yamnet")
done
"$python_bin" -m PyInstaller --onefile --paths backend --name "douyin-analyst-backend-$host" \
    --distpath frontend/src-tauri/binaries --workpath backend/build/linux --specpath . \
    --collect-all faster_whisper --collect-all ctranslate2 --collect-all tokenizers \
    --collect-binaries onnxruntime --collect-data onnxruntime \
    --hidden-import onnxruntime.capi.onnxruntime_pybind11_state "${opts[@]}" backend/sidecar.py
"frontend/src-tauri/binaries/douyin-analyst-backend-$host" --self-check
cd frontend
npm run tauri:build -- -- --locked
