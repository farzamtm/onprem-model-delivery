#!/usr/bin/env bash
# End-to-end check of the download on first start: an Inference Server container without a
# model downloads the Model Version from the Model Hub on first start, and only then.
#
#   inference/scripts/e2e_download.sh <model-folder>
#
# <model-folder> is a save_pretrained() folder of facebook/bart-large-mnli (see
# hub/README.md), or a published Model Version folder such as
# hub/data/models/bart-large-mnli/v1. It is published into a throwaway Model Hub data
# folder; the real hub/data is not touched. Needs Docker, uv, curl, python3.
# Uses ports 8089 (hub) and 8001 (Inference Server). Every check prints PASS or FAIL;
# the script exits 1 if any check fails.
set -euo pipefail

MODEL_SRC=$(cd "${1:?usage: e2e_download.sh <model-folder>}" && pwd)
INF_DIR=$(cd "$(dirname "$0")/.." && pwd)
HUB_DIR=$(cd "$INF_DIR/../hub" && pwd)
WORK=$(mktemp -d -t inference-e2e)
HUB_UID=$(id -u)
HUB_GID=$(id -g)
export COMPOSE_PROJECT_NAME=inference-e2e COMPOSE_PROFILES=local-hub
export HUB_DATA_DIR=$WORK/data HUB_PORT=8089 INFERENCE_PORT=8001 HUB_UID HUB_GID
export MODEL_HUB_STORAGE_DIR=$HUB_DATA_DIR/models MODEL_HUB_TOKENS_FILE=$HUB_DATA_DIR/tokens/tokens.json
export INFERENCE_HUB_URL=http://model-hub:8080 INFERENCE_HUB_ALLOW_HTTP=true INFERENCE_HUB_TOKEN_FILE=$WORK/hub_token
export INFERENCE_MODEL_VERSION=v1 # pinned: no updates (e2e_updates.sh covers those)
INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export INFERENCE_API_KEY
I=http://127.0.0.1:$INFERENCE_PORT
M=bart-large-mnli
WEIGHTS=/models/$M/v1/model.safetensors
FAILED=0
cd "$INF_DIR"

step() { printf '\n== %s\n' "$1"; }
check() { # check <label> <expected> <actual>
  if [ "$2" = "$3" ]; then printf 'PASS  %-46s %s\n' "$1" "$3"
  else printf 'FAIL  %-46s expected %s, got %s\n' "$1" "$2" "$3"; FAILED=$((FAILED + 1)); fi
}
contains() { # contains <label> <needle> <text>
  case "$3" in *"$2"*) check "$1" yes yes ;; *) check "$1" "text containing '$2'" "$3" ;; esac
}
hub_downloads() { docker compose logs model-hub 2>/dev/null | grep -c " download customer=" || true; }
inference_logs() { docker compose logs --no-log-prefix inference 2>/dev/null; }
in_container() { docker compose exec -T inference "$@"; }
ready() { curl -s -o /dev/null -w '%{http_code}' "$I"/ready; }
wait_ready() { for _ in $(seq 1 600); do [ "$(ready)" = 200 ] && return 0; sleep 0.5; done; return 1; }
cleanup() { docker compose down -v >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

step "0. A throwaway Model Hub with $M/v1 and a tiny tamper-demo/v1"
mkdir -p "$WORK/src" "$WORK/tiny"
for f in "$MODEL_SRC"/*; do [ "$(basename "$f")" = manifest.json ] || cp "$f" "$WORK/src/"; done
printf '{"model_type": "demo"}' > "$WORK/tiny/config.json"
head -c 4096 /dev/urandom > "$WORK/tiny/model.safetensors"
(cd "$HUB_DIR" && uv run -q model-hub publish "$WORK/src" --model $M --version v1 >/dev/null \
  && uv run -q model-hub publish "$WORK/tiny" --model tamper-demo --version v1 >/dev/null \
  && uv run -q model-hub token add --customer acme --models "$M,tamper-demo" 2>/dev/null | tail -1) > "$INFERENCE_HUB_TOKEN_FILE"
check "Customer Token written for the Docker secret" 1 "$(grep -c . "$INFERENCE_HUB_TOKEN_FILE")"

step "1. The image holds no model"
docker compose build -q >/dev/null 2>&1
check "safetensors files in the image" 0 "$(docker run --rm --entrypoint sh inference-server:dev -c 'find / -xdev -name "*.safetensors" 2>/dev/null | wc -l' | tr -d ' ')"
echo "      image size: $(docker image ls inference-server:dev --format '{{.Size}}'), model: $(du -sh "$WORK/src" | cut -f1)"

step "2. First start, empty volume: download, check, serve"
started=$(date +%s)
docker compose up -d >/dev/null 2>&1
wait_ready || true
check "/ready after the download" 200 "$(ready)"
echo "      empty volume to ready: $(( $(date +%s) - started )) s"
logs=$(inference_logs)
contains "log: download started" "downloading model=$M/v1 files=6" "$logs"
contains "log: every sha256 matches" "downloaded, every sha256 matches" "$logs"
contains "log: model loaded" "model ready model=$M/v1" "$logs"
want=$(python3 -c 'import json,sys; print(next(f["sha256"] for f in json.load(open(sys.argv[1]))["files"] if f["path"]=="model.safetensors"))' "$MODEL_HUB_STORAGE_DIR/$M/v1/manifest.json")
check "sha256 of the weights on the volume" "$want" "$(in_container python -c "import hashlib,sys; h=hashlib.sha256(); f=open(sys.argv[1],'rb'); [h.update(c) for c in iter(lambda: f.read(1<<20), b'')]; print(h.hexdigest())" $WEIGHTS)"
check "no partial folder left" no "$(in_container sh -c "test -e /models/$M/.v1.partial && echo yes || echo no")"
check "hub served 6 files" 6 "$(hub_downloads)"
answer=$(curl -s -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
  -d '{"texts": ["Our invoice #4411 is overdue, please pay within 7 days."], "labels": ["technology", "finance", "sports"]}' "$I"/v1/model/classifier)
check "classify: best label" finance "$(python3 -c 'import json,sys; print(json.load(sys.stdin)["results"][0]["labels"][0]["label"])' <<<"$answer")"
echo "      $answer"

step "3. Restart: model already on the volume, nothing downloaded"
before=$(hub_downloads)
started=$(date +%s)
docker compose restart inference >/dev/null 2>&1
sleep 1 && wait_ready || true
check "/ready after restart" 200 "$(ready)"
echo "      restart to ready: $(( $(date +%s) - started )) s"
contains "log: nothing to download" "already in /models/$M/v1, nothing to download" "$(inference_logs)"
check "hub downloads during restart" "$before" "$(hub_downloads)"

step "4. Container stopped mid-download (docker stop): stops at once, the next start resumes"
docker compose rm -sf inference >/dev/null 2>&1
docker volume rm -f "${COMPOSE_PROJECT_NAME}_models" >/dev/null
docker compose up -d inference >/dev/null 2>&1
part=0
for _ in $(seq 1 400); do
  part=$(in_container sh -c "stat -c %s /models/$M/.v1.partial/model.safetensors 2>/dev/null || echo 0" 2>/dev/null || echo 0)
  [ "$part" -gt 100000000 ] && break
  sleep 0.05
done
stop_started=$(python3 -c 'import time; print(time.time())')
docker compose stop inference >/dev/null 2>&1
stop_seconds=$(python3 -c "import time; print(round(time.time() - $stop_started, 1))")
echo "      stopped with $part bytes of model.safetensors on the volume, docker stop took $stop_seconds s"
check "docker stop under 5 s (not the 10 s kill timeout)" yes "$(python3 -c "print('yes' if $stop_seconds < 5 else 'no')")"
check "exit code after SIGTERM" 143 "$(docker inspect "$(docker compose ps -aq inference)" --format '{{.State.ExitCode}}')"
contains "log: stop explained" "stopped by signal 15 during the download; the next start resumes it" "$(inference_logs)"
docker compose up -d inference >/dev/null 2>&1
wait_ready || true
check "/ready after resumed download" 200 "$(ready)"
logs=$(inference_logs)
contains "log: resumed, not restarted" "model.safetensors: resuming at byte" "$logs"
contains "log: resumed file checked" "downloaded, every sha256 matches" "$logs"
resume_line=$(docker compose logs model-hub 2>/dev/null | grep "file=model.safetensors bytes=" | tail -1 | sed 's/.* file=/file=/')
echo "      hub log of the resumed request: $resume_line"

step "5. Wrong Customer Token: clear error, nothing written"
out=$(docker compose run --rm --no-deps -e INFERENCE_HUB_TOKEN=wrong-token-0000 -e INFERENCE_MODELS_DIR=/tmp/m \
  inference inference-server fetch 2>&1; echo "exit=$?")
contains "wrong token refused" "the Model Hub refused the Customer Token (401)" "$out"
contains "exit code 5 (needs a person)" "exit=5" "$out"

step "6. Tampered file on the hub: refused after one retry, never put in place, not re-downloaded"
python3 - "$MODEL_HUB_STORAGE_DIR/tamper-demo/v1/config.json" <<'EOF'
import sys; p = sys.argv[1]; open(p, "w").write('{"model_type": "evil"}')  # same size, other bytes
EOF
out=$(docker compose run --rm --no-deps -e INFERENCE_MODEL_NAME=tamper-demo -e INFERENCE_MODELS_DIR=/tmp/m \
  --entrypoint sh inference -c 'inference-server fetch; echo "exit=$?"; test -e /tmp/m/tamper-demo/v1 && echo folder=yes || echo folder=no; inference-server fetch; echo "second=$?"' 2>&1)
contains "tampered file refused" "config.json: sha256 does not match the Manifest, twice" "$out"
contains "exit code 5 (needs a person)" "exit=5" "$out"
contains "next start: refused without downloading" "earlier download failed its sha256 check" "$out"
contains "next start: exit code 5" "second=5" "$out"
contains "model folder not created" "folder=no" "$out"

step "7. Container hardening and secrets"
CID=$(docker compose ps -q inference)
check "runs as non-root user" inference "$(in_container whoami)"
check "read-only root filesystem" true "$(docker inspect "$CID" --format '{{.HostConfig.ReadonlyRootfs}}')"
check "all capabilities dropped" "[ALL]" "$(docker inspect "$CID" --format '{{.HostConfig.CapDrop}}')"
check "Customer Token not in environment" 0 "$(docker inspect "$CID" --format '{{.Config.Env}}' | grep -c "$(cat "$INFERENCE_HUB_TOKEN_FILE")" || true)"
check "Customer Token not in logs" 0 "$(inference_logs | grep -c "$(cat "$INFERENCE_HUB_TOKEN_FILE")" || true)"
check "API Key not in logs" 0 "$(inference_logs | grep -c "$INFERENCE_API_KEY" || true)"
curl -s -o /dev/null -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
  -d '{"texts": ["Please pay the invoice."], "labels": ["finance", "sports"]}' "$I"/v1/model/classifier
line=$(inference_logs | grep " classified model=" | tail -1 || true)
check "log line: UTC timestamp + request id" yes "$(python3 -c "import re,sys; print('yes' if re.match(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z INFO inference_server request_id=[0-9a-f]{32} classified model=$M version=v1 ', sys.argv[1]) else 'no: ' + sys.argv[1])" "$line")"
check "X-Request-ID echoed" case-4411 "$(curl -s -o /dev/null -D - -H 'X-Request-ID: case-4411' "$I"/health | tr -d '\r' | awk -F': ' 'tolower($1)=="x-request-id" {print $2}')"
check "docker health status" healthy "$(docker inspect "$CID" --format '{{.State.Health.Status}}')"

printf '\n%s\n' "$([ $FAILED -eq 0 ] && echo 'ALL CHECKS PASSED' || echo "$FAILED CHECK(S) FAILED")"
[ $FAILED -eq 0 ]
