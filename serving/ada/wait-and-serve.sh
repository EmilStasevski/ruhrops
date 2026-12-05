#!/usr/bin/env bash
# Runs on the shared Ada server (RTX 6000 Ada, 48 GB) as a normal user.
# Waits until enough GPU memory is free, then starts vLLM with the large model,
# capped at ~30 GB, listening on localhost only (reach it through SSH).
#
#   nohup setsid ./wait-and-serve.sh > watch.log 2>&1 < /dev/null &
set -uo pipefail
cd "$(dirname "$0")"

MODEL="${MODEL:-$HOME/ruhrops-ada/models/Qwen2.5-Coder-32B-Instruct-AWQ}"  # plain files, see download.sh
NEED_MIB="${NEED_MIB:-31000}"   # free memory required before starting
UTIL="${UTIL:-0.62}"            # 0.62 x 48 GB = ~30 GB for weights + KV cache
PORT="${PORT:-8001}"
CHECKS="${CHECKS:-3}"           # consecutive checks above NEED_MIB
INTERVAL="${INTERVAL:-30}"

[ -s api_key ] || { umask 077; head -c 24 /dev/urandom | base64 | tr -d '/+=' > api_key; }

log() { echo "$(date -Is) $*"; }

# Model must be fully downloaded first (download.sh prints DOWNLOAD_DONE).
until grep -q DOWNLOAD_DONE download.log 2>/dev/null; do
  echo "downloading" > state
  sleep 60
done

echo "waiting" > state

ok=0
while true; do
  free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1 | tr -d ' ')
  if [ "${free:-0}" -ge "$NEED_MIB" ]; then ok=$((ok + 1)); else ok=0; fi
  log "free=${free}MiB ok=${ok}/${CHECKS}"
  [ "$ok" -ge "$CHECKS" ] && break
  sleep "$INTERVAL"
done

log "starting vLLM: $MODEL"
echo "starting" > state
export VLLM_API_KEY="$(cat api_key)"
export VLLM_USE_FLASHINFER_SAMPLER=0  # its JIT needs nvcc, not installed for users here
.venv/bin/vllm serve "$MODEL" \
  --host 127.0.0.1 --port "$PORT" \
  --served-model-name ruhrops-large \
  --gpu-memory-utilization "$UTIL" \
  --max-model-len 8192 \
  --max-num-seqs 32 \
  --enable-prefix-caching --generation-config vllm \
  --disable-log-requests > vllm.log 2>&1 &
pid=$!
echo "$pid" > vllm.pid

for _ in $(seq 1 120); do
  if curl -sf -H "Authorization: Bearer $VLLM_API_KEY" "http://127.0.0.1:$PORT/v1/models" > /dev/null; then
    log "vLLM ready on 127.0.0.1:$PORT (pid $pid)"
    echo "ready" > state
    wait "$pid"
    log "vLLM exited with $?"
    echo "stopped" > state
    exit 0
  fi
  kill -0 "$pid" 2>/dev/null || break
  sleep 10
done
log "vLLM failed to start, see vllm.log"
echo "failed" > state
kill "$pid" 2>/dev/null
exit 1
