#!/usr/bin/env bash
# End-to-end check of zero-downtime updates: an Inference Server that follows its customer's
# Assigned Version switches to a new Model Version without downtime, while requests keep coming.
#
#   inference/scripts/e2e_updates.sh <model-folder>
#
# <model-folder> is a save_pretrained() folder of facebook/bart-large-mnli (see
# hub/README.md), or a published Model Version folder such as
# hub/data/models/bart-large-mnli/v1. It is published three times (v1, v2, v3) into a
# throwaway Model Hub data folder, next to a broken v4 whose weights can't be loaded;
# the real hub/data is not touched. Needs Docker, uv, curl, python3, about 10 GB of disk
# and 4 GB of memory for Docker (two models are in memory during a switch).
# Uses ports 8089 (hub) and 8001 (Inference Server). Every check prints PASS or FAIL;
# the script exits 1 if any check fails.
set -euo pipefail

MODEL_SRC=$(cd "${1:?usage: e2e_updates.sh <model-folder>}" && pwd)
INF_DIR=$(cd "$(dirname "$0")/.." && pwd)
HUB_DIR=$(cd "$INF_DIR/../hub" && pwd)
WORK=$(mktemp -d -t inference-e2e35)
HUB_UID=$(id -u)
HUB_GID=$(id -g)
export COMPOSE_PROJECT_NAME=inference-e2e35 COMPOSE_PROFILES=local-hub
export HUB_DATA_DIR=$WORK/data HUB_PORT=8089 INFERENCE_PORT=8001 HUB_UID HUB_GID
export MODEL_HUB_STORAGE_DIR=$HUB_DATA_DIR/models MODEL_HUB_TOKENS_FILE=$HUB_DATA_DIR/tokens/tokens.json
export MODEL_HUB_ASSIGNMENTS_FILE=$HUB_DATA_DIR/tokens/assignments.json
export INFERENCE_HUB_URL=http://model-hub:8080 INFERENCE_HUB_ALLOW_HTTP=true INFERENCE_HUB_TOKEN_FILE=$WORK/hub_token
export INFERENCE_MODEL_VERSION= INFERENCE_UPDATE_INTERVAL_SECONDS=3 # follow the Assigned Version
INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export INFERENCE_API_KEY
I=http://127.0.0.1:$INFERENCE_PORT
M=bart-large-mnli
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
hub() { (cd "$HUB_DIR" && uv run -q model-hub "$@"); }
hub_downloads() { docker compose logs model-hub 2>/dev/null | grep -c " download customer=" || true; }
inference_logs() { docker compose logs --no-log-prefix inference 2>/dev/null; }
in_container() { docker compose exec -T inference "$@"; }
ready() { curl -s -o /dev/null -w '%{http_code}' "$I"/ready; }
ready_version() { curl -s "$I"/ready | python3 -c 'import json,sys; print(json.load(sys.stdin).get("version"))' 2>/dev/null || echo none; }
wait_ready() { for _ in $(seq 1 600); do [ "$(ready)" = 200 ] && return 0; sleep 0.5; done; return 1; }
wait_version() { for _ in $(seq 1 600); do [ "$(ready_version)" = "$1" ] && return 0; sleep 0.5; done; return 1; }
wait_log() { for _ in $(seq 1 600); do inference_logs | grep -q "$1" && return 0; sleep 0.5; done; return 1; }
on_volume() { in_container sh -c "ls /models/$M" | tr '\n' ' ' | sed 's/ $//'; }

# Load: classify requests one after another until $WORK/stop exists; one line per answer:
# "<status> <version>". Started before each switch, stopped after it.
load_start() {
  rm -f "$WORK/stop" "$WORK/answers"
  ( while [ ! -f "$WORK/stop" ]; do
      body=$(curl -s -m 60 -w ' %{http_code}' -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
        -d '{"texts": ["Our invoice #4411 is overdue, please pay within 7 days."], "labels": ["technology", "finance", "sports"]}' "$I"/v1/model/classifier || echo ' 000')
      version=$(grep -o '"version":"[^"]*"' <<<"$body" | cut -d'"' -f4 || true)
      echo "${body##* } ${version:-none}" >> "$WORK/answers"
    done ) &
  LOAD_PID=$!
}
load_stop() { sleep 3; touch "$WORK/stop"; wait "$LOAD_PID" 2>/dev/null || true; }
answers() { sort "$WORK/answers" | uniq -c | awk '{printf "%s×%s/%s ", $1, $2, $3}' | sed 's/ $//'; }
failed_answers() { grep -vc '^200 ' "$WORK/answers" || true; }

cleanup() { touch "$WORK/stop" 2>/dev/null || true; docker compose down -v >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

step "0. A throwaway Model Hub with $M v1, v2, v3 (same weights) and a broken v4"
mkdir -p "$WORK/src" "$WORK/broken"
for f in "$MODEL_SRC"/*; do [ "$(basename "$f")" = manifest.json ] || cp "$f" "$WORK/src/"; done
cp "$WORK/src/config.json" "$WORK/broken/"
head -c 4096 /dev/urandom > "$WORK/broken/model.safetensors" # passes every check, can't be loaded
for v in v1 v2 v3; do hub publish "$WORK/src" --model $M --version $v >/dev/null; done
hub publish "$WORK/broken" --model $M --version v4 >/dev/null
hub token add --customer acme --models $M 2>/dev/null | tail -1 > "$INFERENCE_HUB_TOKEN_FILE"
hub assign --customer acme --model $M --version v1
check "Customer Token written for the Docker secret" 1 "$(grep -c . "$INFERENCE_HUB_TOKEN_FILE")"

step "1. First start, nothing pinned: downloads the Assigned Version (v1)"
docker compose build -q >/dev/null 2>&1
docker compose up -d >/dev/null 2>&1
wait_ready || true
check "/ready" 200 "$(ready)"
check "serves the Assigned Version" v1 "$(ready_version)"
contains "log: asked the hub, first start" "Assigned Version model=$M/v1, first start" "$(inference_logs)"
check "pointer file" '{"version": "v1"}' "$(in_container cat /models/$M/.current)"

step "1b. Upgrade from a pinned setup: no pointer file, nothing assigned, Model Hub stopped"
in_container rm /models/$M/.current
hub unassign --customer acme --model $M
docker compose stop model-hub >/dev/null 2>&1
docker compose restart inference >/dev/null 2>&1
sleep 1 && wait_ready || true
check "starts offline on the version on the volume" v1 "$(ready_version)"
contains "log: adopted the version on the volume" "no pointer file, serving the newest model=$M/v1 on the volume" "$(inference_logs)"
check "pointer file written" '{"version": "v1"}' "$(in_container cat /models/$M/.current)"
docker compose start model-hub >/dev/null 2>&1
for _ in $(seq 1 60); do curl -s -o /dev/null "http://127.0.0.1:$HUB_PORT/v1/models" && break; sleep 0.5; done
hub assign --customer acme --model $M --version v1 >/dev/null

step "2. Assign v2 while requests keep coming: downloaded and switched without downtime"
load_start
sleep 2
hub assign --customer acme --model $M --version v2
started=$(date +%s)
wait_version v2 || true
echo "      assigned to serving v2: $(( $(date +%s) - started )) s"
load_stop
check "serves v2" v2 "$(ready_version)"
check "failed requests during the switch" 0 "$(failed_answers)"
echo "      answers (count×status/version): $(answers)"
check "answered by v1, then by v2" "v1 v2" "$(awk '{print $2}' "$WORK/answers" | uniq | tr '\n' ' ' | sed 's/ $//')"
logs=$(inference_logs)
contains "log: change noticed" "Assigned Version changed model=$M from=v1 to=v2, updating in the background" "$logs"
contains "log: every sha256 of v2 matches" "model=$M/v2 downloaded, every sha256 matches" "$logs"
contains "log: switched" "switched model=$M from=v1 to=v2" "$logs"
check "pointer file" '{"version": "v2"}' "$(in_container cat /models/$M/.current)"
check "on the volume (v1 kept for rollback)" "v1 v2" "$(on_volume)"
inference_logs | grep -E "Assigned Version changed|downloading model=|downloaded, every|loading model=|model ready|switched" | sed 's/^/      /'

step "3. Restart: serves v2 from the volume, nothing downloaded"
before=$(hub_downloads)
docker compose restart inference >/dev/null 2>&1
sleep 1 && wait_ready || true
check "serves v2 after restart" v2 "$(ready_version)"
contains "log: no network needed at startup" "serving model=$M/v2 from /models/$M; updates follow the Assigned Version" "$(inference_logs)"
check "hub downloads during restart" "$before" "$(hub_downloads)"

step "4. Roll back to v1 under load: still on the volume, so only loaded"
before=$(hub_downloads)
load_start
sleep 2
hub assign --customer acme --model $M --version v1
started=$(date +%s)
wait_version v1 || true
echo "      assigned to serving v1: $(( $(date +%s) - started )) s"
load_stop
check "serves v1" v1 "$(ready_version)"
check "failed requests during the rollback" 0 "$(failed_answers)"
echo "      answers (count×status/version): $(answers)"
check "answered by v2, then by v1" "v2 v1" "$(awk '{print $2}' "$WORK/answers" | uniq | tr '\n' ' ' | sed 's/ $//')"
check "hub downloads during the rollback" "$before" "$(hub_downloads)"
check "pointer file" '{"version": "v1"}' "$(in_container cat /models/$M/.current)"

step "5. Assign v3: downloaded and switched; v2 (neither served nor replaced) deleted"
hub assign --customer acme --model $M --version v3
wait_version v3 || true
check "serves v3" v3 "$(ready_version)"
contains "log: old version deleted" "deleted old model=$M/v2" "$(inference_logs)"
check "on the volume" "v1 v3" "$(on_volume)"

step "6. Assign the broken v4 under load: loading fails, v3 keeps serving, no restart loop"
load_start
sleep 2
hub assign --customer acme --model $M --version v4
wait_log "not switching to model=$M/v4: loading failed" || true
load_stop
check "still serves v3" v3 "$(ready_version)"
check "failed requests" 0 "$(failed_answers)"
check "container restarts" 0 "$(docker inspect "$(docker compose ps -q inference)" --format '{{.RestartCount}}')"
contains "log: not switching, still serving" "Still serving model=$M/v3; this version is skipped until the server restarts" "$(inference_logs)"
hub assign --customer acme --model $M --version v3 >/dev/null

step "7. Secrets"
check "Customer Token not in logs" 0 "$(inference_logs | grep -c "$(cat "$INFERENCE_HUB_TOKEN_FILE")" || true)"
check "API Key not in logs" 0 "$(inference_logs | grep -c "$INFERENCE_API_KEY" || true)"
# Every URL in the logs, except uvicorn's own listening address, must be the Model Hub's.
check "only the Model Hub was contacted" 0 "$(inference_logs | grep -E 'https?://' | grep -v 'Uvicorn running on http://0.0.0.0:8000' | grep -vc 'http://model-hub:8080' || true)"
inference_logs | grep -E 'https?://' | sed -E 's/.*(https?:\/\/[^ ]+).*/\1/' | sort | uniq -c | sed 's/^/     /'

printf '\n%s\n' "$([ $FAILED -eq 0 ] && echo 'ALL CHECKS PASSED' || echo "$FAILED CHECK(S) FAILED")"
[ $FAILED -eq 0 ]
