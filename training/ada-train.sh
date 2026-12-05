#!/usr/bin/env bash
# Train on the shared RTX 6000 Ada (no root, no Databricks credentials there).
#
#   training/ada-train.sh start qlora-v5 --llm-data --replay   # sync code + data, start in background
#   training/ada-train.sh status qlora-v5
#   training/ada-train.sh fetch  qlora-v5                     # copy the adapter back to runs/
#
# The run waits until the GPU has MIN_FREE_MIB free, so it never pushes other users' jobs out.
# It runs with --no-mlflow; the gate logs the run to MLflow when it registers the adapter.
set -euo pipefail
HOST=${ADA_HOST:-rtx48}
REMOTE=ruhrops-train
MIN_FREE_MIB=${MIN_FREE_MIB:-14000}
cd "$(dirname "$0")"
cmd=${1:?start|status|fetch}; name=${2:?run name}; shift 2

case $cmd in
start)
  rsync -a --delete src/ "$HOST:$REMOTE/src/"
  rsync -a data/ruhrops.duckdb data/schema.json "$HOST:$REMOTE/data/"
  rsync -a --delete data/dataset/ "$HOST:$REMOTE/data/dataset/"
  sha=$(git rev-parse HEAD)
  # shellcheck disable=SC2029  # expand locally on purpose
  ssh "$HOST" "cd $REMOTE && cat > run-$name.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd ~/$REMOTE
until [ "\$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1)" -ge $MIN_FREE_MIB ]; do
  echo "\$(date -Is) waiting for $MIN_FREE_MIB MiB free GPU memory"; sleep 60
done
export PYTHONPATH=src RUHROPS_GIT_SHA=$sha TOKENIZERS_PARALLELISM=false
.venv/bin/python -m ruhrops_train.train --out runs/$name --no-mlflow $*
echo TRAIN_DONE
EOF
  ssh "$HOST" "cd $REMOTE && chmod +x run-$name.sh && (setsid nohup ./run-$name.sh > $name.log 2>&1 < /dev/null &) && echo started $name"
  ;;
status)
  ssh "$HOST" "tail -c 1500 $REMOTE/$name.log; echo; nvidia-smi --query-gpu=memory.used,memory.free,utilization.gpu --format=csv,noheader"
  ;;
fetch)
  mkdir -p "runs/$name"
  rsync -a "$HOST:$REMOTE/runs/$name/adapter" "runs/$name/"
  rsync -a "$HOST:$REMOTE/$name.log" "runs/$name/train.log"
  echo "runs/$name/adapter"
  ;;
*) echo "unknown command $cmd" >&2; exit 2 ;;
esac
