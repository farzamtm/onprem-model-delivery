#!/usr/bin/env bash
# End-to-end check of the Model Hub, from an empty data folder to verified downloads.
#
#   hub/scripts/e2e_hub.sh <model-folder>
#
# <model-folder> is a save_pretrained() folder, e.g. facebook/bart-large-mnli downloaded
# with the command in hub/README.md. Needs Docker, uv, curl, python3, shasum.
# Uses port 8088 (HUB_PORT to change) and a throwaway data folder.
# Every check prints PASS or FAIL; the script exits 1 if any check fails.
set -euo pipefail

MODEL_SRC=${1:?usage: e2e_hub.sh <model-folder>}
HUB_DIR=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d -t hub-e2e)
HUB_UID=$(id -u)
HUB_GID=$(id -g)
export HUB_DATA_DIR=$WORK/data HUB_PORT=${HUB_PORT:-8088} HUB_UID HUB_GID
export MODEL_HUB_STORAGE_DIR=$HUB_DATA_DIR/models MODEL_HUB_TOKENS_FILE=$HUB_DATA_DIR/tokens/tokens.json
H=http://127.0.0.1:$HUB_PORT
M=bart-large-mnli
FAILED=0
cd "$HUB_DIR"

hub() { uv run -q model-hub "$@"; }
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
step() { printf '\n== %s\n' "$1"; }
check() { # check <label> <expected> <actual>
  if [ "$2" = "$3" ]; then printf 'PASS  %-40s %s\n' "$1" "$3"
  else printf 'FAIL  %-40s expected %s, got %s\n' "$1" "$2" "$3"; FAILED=$((FAILED + 1)); fi
}
contains() { # contains <label> <needle> <text>
  case "$3" in *"$2"*) check "$1" yes yes ;; *) check "$1" "text containing '$2'" "$3" ;; esac
}
cleanup() { docker compose down >/dev/null 2>&1 || true; docker rm -f hub-e2e-prod >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

step "1. Publish (empty data folder)"
summary=$(hub publish "$MODEL_SRC" --model $M --version v1)
check "publish v1: files" 6 "$(python3 -c 'import json,sys; print(json.load(sys.stdin)["files"])' <<<"$summary")"
contains "publish v1 again is refused" "already exists" "$(hub publish "$MODEL_SRC" --model $M --version v1 2>&1 || true)"
cp -r "$MODEL_SRC" "$WORK/unsafe" && printf x > "$WORK/unsafe/pytorch_model.bin"
contains "pickle weights are refused" "file type not allowed" "$(hub publish "$WORK/unsafe" --model $M --version v2 2>&1 || true)"

step "2. Customer Tokens"
ACME=$(hub token add --customer acme --models $M 2>/dev/null | tail -1)
GLOBEX=$(hub token add --customer globex --models other-model 2>/dev/null | tail -1)
check "tokens.json is private" 600 "$(stat -f '%Lp' "$MODEL_HUB_TOKENS_FILE" 2>/dev/null || stat -c '%a' "$MODEL_HUB_TOKENS_FILE")"
check "plain token is not stored" 0 "$(grep -c "$ACME" "$MODEL_HUB_TOKENS_FILE" || true)"

step "3. Start the hub (docker compose)"
docker compose up -d --build --wait >/dev/null 2>&1
CID=$(docker compose ps -q model-hub)
check "health" '{"status":"ok"}' "$(curl -s "$H"/health)"
check "runs as the data owner" "$HUB_UID:$HUB_GID" "$(docker inspect "$CID" --format '{{.Config.User}}')"
check "read-only root filesystem" true "$(docker inspect "$CID" --format '{{.HostConfig.ReadonlyRootfs}}')"
check "all capabilities dropped" "[ALL]" "$(docker inspect "$CID" --format '{{.HostConfig.CapDrop}}')"
echo "      image size: $(docker image ls model-hub:dev --format '{{.Size}}') (no model inside)"

step "4. API docs: on in compose, off in the plain image"
check "compose /docs" 200 "$(code "$H"/docs)"
docker run -d --name hub-e2e-prod -u "$HUB_UID:$HUB_GID" -p 127.0.0.1:8099:8080 \
  -v "$HUB_DATA_DIR/models:/data/models:ro" -v "$HUB_DATA_DIR/tokens:/data/tokens:ro" model-hub:dev >/dev/null
for _ in $(seq 1 30); do curl -sf http://127.0.0.1:8099/health >/dev/null && break; sleep 0.5; done
check "image /docs" 404 "$(code http://127.0.0.1:8099/docs)"
check "image /openapi.json" 404 "$(code http://127.0.0.1:8099/openapi.json)"
docker rm -f hub-e2e-prod >/dev/null

step "5. Access control"
A="Authorization: Bearer $ACME"
check "no token" 401 "$(code "$H"/v1/models)"
check "wrong token" 401 "$(code -H 'Authorization: Bearer mht_wrong' "$H"/v1/models)"
check "token for another model" 403 "$(code -H "Authorization: Bearer $GLOBEX" "$H"/v1/models/$M/versions)"
check "unknown version" 404 "$(code -H "$A" "$H"/v1/models/$M/v9/manifest)"
check "../ path trick" 404 "$(code -H "$A" "$H/v1/models/$M/v1/files/..%2F..%2Ftokens%2Ftokens.json")"
check "file not in Manifest" 404 "$(code -H "$A" "$H"/v1/models/$M/v1/files/manifest.json)"

step "6. Listing and Manifest"
check "models for acme" '{"models":["bart-large-mnli"]}' "$(curl -s -H "$A" "$H"/v1/models)"
check "versions" '{"model":"bart-large-mnli","versions":["v1"]}' "$(curl -s -H "$A" "$H"/v1/models/$M/versions)"
curl -s -H "$A" "$H"/v1/models/$M/v1/manifest > "$WORK/manifest.json"

step "7. Download every file like an on-prem client (weights interrupted at 500 MB, then resumed)"
mkdir -p "$WORK/client"
while read -r path sha size; do
  out="$WORK/client/$path"; mkdir -p "$(dirname "$out")"
  url=$H/v1/models/$M/v1/files/$path
  if [ "$path" = model.safetensors ]; then
    check "weights part 1 (status, bytes)" "206 500000000" \
      "$(curl -s -H "$A" -H 'Range: bytes=0-499999999' -o "$out" -w '%{http_code} %{size_download}' "$url")"
    check "weights resumed (status, bytes)" "206 $((size - 500000000))" \
      "$(curl -s -H "$A" -C - -o "$out" -w '%{http_code} %{size_download}' "$url")"
  else
    curl -s -H "$A" -o "$out" "$url"
  fi
  check "sha256 $path" "$sha" "$(shasum -a 256 "$out" | cut -d' ' -f1)"
done < <(python3 -c "import json,sys; [print(f['path'], f['sha256'], f['size']) for f in json.load(open(sys.argv[1]))['files']]" "$WORK/manifest.json")
check "range past the end" 416 "$(code -H "$A" -H 'Range: bytes=99999999999-' "$H"/v1/models/$M/v1/files/model.safetensors)"
head=$(curl -sI -H "$A" "$H"/v1/models/$M/v1/files/model.safetensors | tr -d '\r')
contains "HEAD gives size" "content-length: 1629437147" "$head"
case "$head" in *location:*) check "never redirects" "no Location header" "Location header" ;; *) check "never redirects" ok ok ;; esac

step "8. Revoke acme's token while the hub keeps running"
check "before revoke" 200 "$(code -H "$A" "$H"/v1/models)"
hub token revoke "$(hub token list | python3 -c "import json,sys; print([t['id'] for t in json.load(sys.stdin) if t['customer']=='acme'][0])")" >/dev/null
# Docker Desktop shares host files with a short delay, so allow up to 5 s.
start=$(date +%s); status=200
for _ in $(seq 1 50); do status=$(code -H "$A" "$H"/v1/models); [ "$status" = 401 ] && break; sleep 0.1; done
check "after revoke (no restart)" 401 "$status"
echo "      took about $(( $(date +%s) - start )) s to take effect"

step "9. Audit log (container stdout)"
logs=$(docker compose logs --no-log-prefix 2>&1)
contains "logs missing tokens" "missing token" "$logs"
contains "logs wrong tokens" "rejected token" "$logs"
contains "logs forbidden models" "forbidden customer=globex" "$logs"
contains "logs downloads with byte range" "file=model.safetensors bytes=500000000-1629437146/1629437147" "$logs"

echo
if [ "$FAILED" -eq 0 ]; then echo "MODEL HUB END-TO-END: ALL CHECKS PASSED"; else echo "MODEL HUB END-TO-END: $FAILED CHECK(S) FAILED"; exit 1; fi
