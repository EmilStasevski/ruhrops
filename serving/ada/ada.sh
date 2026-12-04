#!/usr/bin/env bash
# Control the large model on the shared Ada server (rtx48) from this machine.
#
#   serving/ada/ada.sh status        # state, GPU memory, disk, download, processes
#   serving/ada/ada.sh start         # start the watcher (waits for 31 GB free, then serves)
#   serving/ada/ada.sh stop          # stop watcher and vLLM, frees the GPU
#   serving/ada/ada.sh tunnel-start  # SSH tunnel: http://127.0.0.1:8001/v1 on this machine
#   serving/ada/ada.sh tunnel-stop
#   serving/ada/ada.sh test          # ask the model one question through the tunnel
#   serving/ada/ada.sh logs          # last lines of watcher and vLLM logs
#   serving/ada/ada.sh deploy        # copy the scripts in serving/ada/ to the server
set -euo pipefail
HOST="${ADA_HOST:-rtx48}"
DIR='~/ruhrops-ada'
HERE="$(cd "$(dirname "$0")" && pwd)"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST")

case "${1:-status}" in
  status)
    "${SSH[@]}" "cd $DIR; echo \"state:    \$(cat state 2>/dev/null)\"; \
      nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader | sed 's/^/gpu:      used, free = /'; \
      df -h ~ | tail -1 | awk '{print \"disk:     \" \$4 \" free (\" \$5 \" used)\"}'; \
      echo \"model:    \$(du -sh models 2>/dev/null | cut -f1) \$(grep -q DOWNLOAD_DONE download.log 2>/dev/null && echo complete || echo downloading)\"; \
      echo processes:; ps -u \"\$USER\" -o pid,etime,args | grep -E '[w]ait-and-serve|[v]llm serve|[h]f download' | cut -c1-110 || echo '  none'; \
      tail -1 watch.log 2>/dev/null | sed 's/^/last:     /'"
    echo "tunnel:   $(systemctl --user is-active ruhrops-ada-tunnel 2>/dev/null || true)"
    ;;
  start)
    "${SSH[@]}" "cd $DIR && if pgrep -u \"\$USER\" -f '[w]ait-and-serve\.sh' >/dev/null; then echo 'already running'; \
      else (nohup setsid ./\"wait\"-and-serve.sh > watch.log 2>&1 < /dev/null &); sleep 2; echo \"started: \$(cat state)\"; fi"
    ;;
  stop)
    # [w]/[v] bracket patterns never match this ssh session's own command line.
    "${SSH[@]}" "cd $DIR; pkill -u \"\$USER\" -f '[w]ait-and-serve\.sh' && echo 'stopped watcher'; \
      pkill -u \"\$USER\" -f '[v]llm serve .*ruhrops-large' && echo 'stopped vLLM'; echo stopped > state; true"
    ;;
  tunnel-start) systemctl --user start ruhrops-ada-tunnel && sleep 3 && systemctl --user is-active ruhrops-ada-tunnel ;;
  tunnel-stop)  systemctl --user stop ruhrops-ada-tunnel && echo stopped ;;
  test)
    key="$(cat ~/.config/ruhrops/ada_api_key)"
    curl -s -m 60 http://127.0.0.1:8001/v1/chat/completions -H "Authorization: Bearer $key" \
      -H 'Content-Type: application/json' \
      -d '{"model":"ruhrops-large","temperature":0,"max_tokens":60,"messages":[{"role":"user","content":"Antworte in einem Satz: Was ist Residuallast?"}]}' \
      | python3 -c 'import sys,json; print(json.load(sys.stdin)["choices"][0]["message"]["content"])'
    ;;
  logs) "${SSH[@]}" "cd $DIR; echo '== watch.log'; tail -5 watch.log; echo '== vllm.log'; tail -15 vllm.log 2>/dev/null" ;;
  deploy)
    scp -q "$HERE/wait-and-serve.sh" "$HOST:ruhrops-ada/wait-and-serve.sh.new"
    scp -q "$HERE/download.sh" "$HOST:ruhrops-ada/download.sh.new"
    "${SSH[@]}" "cd $DIR && chmod +x *.new && mv download.sh.new download.sh && mv wait-and-serve.sh.new wait-and-serve.sh && echo deployed"
    ;;
  *) sed -n '2,12p' "$0"; exit 1 ;;
esac
