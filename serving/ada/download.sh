#!/usr/bin/env bash
# Model files as plain files in our own folder (not the shared HF cache with symlinks).
set -euo pipefail
cd ~/ruhrops-ada
.venv/bin/hf download Qwen/Qwen2.5-Coder-32B-Instruct-AWQ --exclude "*.md" \
  --local-dir models/Qwen2.5-Coder-32B-Instruct-AWQ 2>&1 | tail -2
du -sh models/Qwen2.5-Coder-32B-Instruct-AWQ
echo DOWNLOAD_DONE
