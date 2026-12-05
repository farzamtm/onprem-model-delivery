#!/usr/bin/env bash
# End-to-end check of the language model (Stage 3.5): an Inference Server whose Model
# Version is a causal language model downloads it from the Model Hub, answers
# /v1/model/generative, refuses /v1/model/classifier, and switches to a new Model Version without
# downtime while generate requests keep coming.
#
#   inference/scripts/e2e_generate.sh <model-folder>
#
# <model-folder> holds Qwen/Qwen2.5-0.5B-Instruct (see hub/README.md for the download).
# It is published twice (v1, v2, same weights) into a throwaway Model Hub data folder;
# the real hub/data is not touched. Needs Docker, uv, curl, python3.
# Uses ports 8089 (hub) and 8001 (Inference Server). Every check prints PASS or FAIL;
# the script exits 1 if any check fails.
set -euo pipefail

MODEL_SRC=$(cd "${1:?usage: e2e_generate.sh <model-folder>}" && pwd)
INF_DIR=$(cd "$(dirname "$0")/.." && pwd)
HUB_DIR=$(cd "$INF_DIR/../hub" && pwd)
WORK=$(mktemp -d -t inference-e2e-gen)
HUB_UID=$(id -u)
HUB_GID=$(id -g)
M=qwen2.5-0.5b-instruct
export COMPOSE_PROJECT_NAME=inference-e2e-gen COMPOSE_PROFILES=local-hub
export HUB_DATA_DIR=$WORK/data HUB_PORT=8089 INFERENCE_PORT=8001 HUB_UID HUB_GID
export MODEL_HUB_STORAGE_DIR=$HUB_DATA_DIR/models MODEL_HUB_TOKENS_FILE=$HUB_DATA_DIR/tokens/tokens.json
export MODEL_HUB_ASSIGNMENTS_FILE=$HUB_DATA_DIR/tokens/assignments.json
export INFERENCE_HUB_URL=http://model-hub:8080 INFERENCE_HUB_ALLOW_HTTP=true INFERENCE_HUB_TOKEN_FILE=$WORK/hub_token
export INFERENCE_MODEL_NAME=$M INFERENCE_MODEL_VERSION= INFERENCE_UPDATE_INTERVAL_SECONDS=3
INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export INFERENCE_API_KEY
I=http://127.0.0.1:$INFERENCE_PORT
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
inference_logs() { docker compose logs --no-log-prefix inference 2>/dev/null; }
ready() { curl -s -o /dev/null -w '%{http_code}' "$I"/ready; }
ready_version() { curl -s "$I"/ready | python3 -c 'import json,sys; print(json.load(sys.stdin).get("version"))' 2>/dev/null || echo none; }
wait_ready() { for _ in $(seq 1 600); do [ "$(ready)" = 200 ] && return 0; sleep 0.5; done; return 1; }
wait_version() { for _ in $(seq 1 600); do [ "$(ready_version)" = "$1" ] && return 0; sleep 0.5; done; return 1; }
field() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(eval("d"+sys.argv[1]))' "$1"; }
CHAT='{"messages": [{"role": "system", "content": "You are a concise assistant."}, {"role": "user", "content": "Summarise in one sentence: Our invoice #4411 is overdue, please pay within 7 days."}], "max_new_tokens": 64}'
generate() { curl -s -m 120 -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' -d "$CHAT" "$I"/v1/model/generative; }

load_start() {
  rm -f "$WORK/stop" "$WORK/answers"
  ( while [ ! -f "$WORK/stop" ]; do
      body=$(curl -s -m 120 -w ' %{http_code}' -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
        -d "$CHAT" "$I"/v1/model/generative || echo ' 000')
      version=$(grep -o '"version":"[^"]*"' <<<"$body" | cut -d'"' -f4 || true)
      echo "${body##* } ${version:-none}" >> "$WORK/answers"
    done ) &
  LOAD_PID=$!
}
# Answers take seconds each, so keep the load running well before and after the switch.
load_stop() { sleep 12; touch "$WORK/stop"; wait "$LOAD_PID" 2>/dev/null || true; }
answers() { sort "$WORK/answers" | uniq -c | awk '{printf "%s×%s/%s ", $1, $2, $3}' | sed 's/ $//'; }

cleanup() { touch "$WORK/stop" 2>/dev/null || true; docker compose down -v >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

step "0. A throwaway Model Hub with $M v1 and v2 (same weights)"
mkdir -p "$WORK/src"
for f in "$MODEL_SRC"/*; do [ "$(basename "$f")" = manifest.json ] || cp "$f" "$WORK/src/"; done
for v in v1 v2; do hub publish "$WORK/src" --model $M --version $v >/dev/null; done
hub token add --customer acme --models $M 2>/dev/null | tail -1 > "$INFERENCE_HUB_TOKEN_FILE"
hub assign --customer acme --model $M --version v1
echo "      published: $(ls "$WORK/src" | tr '\n' ' ')($(du -sh "$WORK/src" | cut -f1))"

step "1. First start: downloads the language model, loads it offline"
docker compose build -q >/dev/null 2>&1
started=$(date +%s)
docker compose up -d >/dev/null 2>&1
wait_ready || true
check "/ready" 200 "$(ready)"
echo "      empty volume to ready: $(( $(date +%s) - started )) s"
check "task" generate "$(curl -s "$I"/ready | field '["task"]')"
contains "log: every sha256 matches" "model=$M/v1 downloaded, every sha256 matches" "$(inference_logs)"

step "2. /v1/model/generative answers; /v1/model/classifier is refused"
answer=$(generate)
echo "      $answer"
check "finish_reason" stop "$(field '["finish_reason"]' <<<"$answer")"
check "answer mentions the invoice" yes "$(python3 -c 'import json,sys; t=json.load(sys.stdin)["text"]; print("yes" if "4411" in t or "invoice" in t.lower() else "no: " + t)' <<<"$answer")"
check "same request, same answer (greedy)" "$(field '["text"]' <<<"$answer")" "$(generate | field '["text"]')"
check "classify on a language model" 409 "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' -d '{"texts": ["x"], "labels": ["a"]}' "$I"/v1/model/classifier)"
line=$(inference_logs | grep " generated model=" | tail -1 | sed 's/.* generated /generated /')
echo "      log: $line"
check "request or answer texts in logs" 0 "$(inference_logs | grep -cE '4411|overdue' || true)"

step "3. Assign v2 while generate requests keep coming: switched without downtime"
load_start
sleep 12
hub assign --customer acme --model $M --version v2
started=$(date +%s)
wait_version v2 || true
echo "      assigned to serving v2: $(( $(date +%s) - started )) s"
load_stop
check "serves v2" v2 "$(ready_version)"
check "failed requests during the switch" 0 "$(grep -vc '^200 ' "$WORK/answers" || true)"
echo "      answers (count×status/version): $(answers)"
check "answered by v1, then by v2" "v1 v2" "$(awk '{print $2}' "$WORK/answers" | uniq | tr '\n' ' ' | sed 's/ $//')"
inference_logs | grep -E "Assigned Version changed|downloaded, every|model ready|switched" | sed 's/^/      /'

step "4. Secrets"
check "Customer Token not in logs" 0 "$(inference_logs | grep -c "$(cat "$INFERENCE_HUB_TOKEN_FILE")" || true)"
check "API Key not in logs" 0 "$(inference_logs | grep -c "$INFERENCE_API_KEY" || true)"

printf '\n%s\n' "$([ $FAILED -eq 0 ] && echo 'ALL CHECKS PASSED' || echo "$FAILED CHECK(S) FAILED")"
[ $FAILED -eq 0 ]
