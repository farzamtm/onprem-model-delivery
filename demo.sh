#!/usr/bin/env bash
# Runs the whole project locally: a Model Hub and an Inference Server, both in Docker.
# Start with "./demo.sh up", then try "chat", "classifier", "chat" again, "update" and "rollback".
#
# Commands
#
#   ./demo.sh
#       Show this list.
#
#   ./demo.sh up
#       Set everything up and start it, then send one test request. In order:
#         1. download the active model from Hugging Face (only the first time; pinned revision,
#            safetensors weights, config and tokenizer only)
#         2. publish it as Model Version v1 on the local Model Hub (Manifest with every sha256)
#         3. create a Customer Token (for downloading) and an API Key (for using the server)
#         4. assign v1 to the demo customer
#         5. build and start both containers; the Inference Server downloads the model from the
#            Model Hub, checks every checksum and loads it
#         6. ask the language model a question, or classify a text with the classifier
#       The active model is the language model unless you switched with "classifier".
#       Safe to run again: steps already done are skipped, so a second run takes seconds.
#
#   ./demo.sh chat
#       Talk to the model that is active now, in the terminal. It never switches models.
#       - language model: a chat. The conversation is kept, so the model sees what was said
#         before; /reset starts a new one. An answer takes a few seconds on the CPU.
#       - classifier: type a text, get a score for every label. /labels shows the labels,
#         /labels a, b, c sets them, /multi lets several labels fit at once.
#       /exit or Ctrl+D quits.
#
#   ./demo.sh chat "text"
#       One question (language model) or one text with the current labels (classifier), then exit.
#
#   ./demo.sh llm
#       Serve the language model Qwen2.5-0.5B-Instruct: chat answers on /v1/model/generative.
#       Restarts the Inference Server with it; the first time downloads about 1 GB.
#       While it's active, /v1/model/classifier answers 409 and "chat" talks to the language model.
#
#   ./demo.sh classifier
#       Serve the classifier bart-large-mnli on /v1/model/classifier: you send texts and labels,
#       it scores how well each label fits each text. Restarts the Inference Server with it; the
#       first time downloads 1.6 GB. While it's active, /v1/model/generative answers 409 and
#       "chat" classifies.
#
#   ./demo.sh update
#       Roll out a new Model Version of the active model without downtime: publishes the next
#       version (the same files, for the demo), assigns it, and waits while the server downloads
#       and loads it in the background. The old version keeps answering until the switch.
#       Then sends a test request to the new version.
#
#   ./demo.sh rollback
#       Assign the version the server replaced at its last switch: the other version on its
#       volume, so it's only loaded, never downloaded. Not possible before the first switch.
#       Then sends a test request.
#
#   ./demo.sh status
#       Show the active model and where each version is: which one answers, which one is assigned
#       on the Model Hub, which ones are on the server's volume, and which are published.
#       Also shows the addresses of both services.
#
#   ./demo.sh down
#       Stop and remove both containers and the server's model volume. Downloads, published
#       versions, keys and ports stay in .demo/, so the next "./demo.sh up" is quick.
#
#   ./demo.sh clean
#       Like "down", and also delete .demo/ with everything in it, downloads included.
#       The next "./demo.sh up" starts from scratch.
#
# Needs Docker (with Compose v2), uv, curl and python3, about 10 GB of free disk space and 4 GB of
# memory for Docker. All demo data lives in .demo/ (not in git); hub/data is never touched.
# Ports: Model Hub 8080, Inference Server 8000. If one is taken, the script uses the next free one
# and remembers it in .demo/ports. To choose them yourself: HUB_PORT=… INFERENCE_PORT=… ./demo.sh up
set -euo pipefail

ROOT=$(cd "$(dirname "$0")" && pwd)
DEMO=$ROOT/.demo
CUSTOMER=demo
CLASSIFIER=bart-large-mnli
LLM=qwen2.5-0.5b-instruct

# One entry per model in scripts/models.json (shared with the Docker-only setup): Hugging Face
# repo, pinned revision, size, task, and the files to download (safetensors weights, config
# and tokenizer only: nothing that can run code).
model_info() { # model_info <model> <repo|revision|size|task|files>
  python3 -c "import json,sys
row = json.load(open(sys.argv[1])).get(sys.argv[2])
if row is None: sys.exit(1)
value = row[sys.argv[3]]
print(' '.join(value) if isinstance(value, list) else value)" "$ROOT/scripts/models.json" "$1" "$2"
}
src_dir() { echo "$DEMO/src/$1"; }

MODEL_FILE=$DEMO/model # the model the Inference Server serves (one at a time)
MODEL=$(cat "$MODEL_FILE" 2>/dev/null || echo "$LLM") # the language model by default
case $MODEL in
"$CLASSIFIER" | "$LLM") ;;
*) printf 'Error: unknown model %q in %s; delete the file to start with the language model.\n' "$MODEL" "$MODEL_FILE" >&2 && exit 1 ;;
esac

DEFAULT_HUB_PORT=8080 DEFAULT_INFERENCE_PORT=8000
PORTS_FILE=$DEMO/ports
saved_port() { if [ -f "$PORTS_FILE" ]; then sed -n "s/^$1=//p" "$PORTS_FILE"; fi; }
# Order: a variable you set yourself, then the remembered port, then the default.
EXPLICIT_HUB_PORT=${HUB_PORT:-} EXPLICIT_INFERENCE_PORT=${INFERENCE_PORT:-}
HUB_PORT=${HUB_PORT:-$(saved_port HUB_PORT)}
HUB_PORT=${HUB_PORT:-$DEFAULT_HUB_PORT}
INFERENCE_PORT=${INFERENCE_PORT:-$(saved_port INFERENCE_PORT)}
INFERENCE_PORT=${INFERENCE_PORT:-$DEFAULT_INFERENCE_PORT}
HUB_PORT_NOTE="" INFERENCE_PORT_NOTE="" # set by choose_ports when a port isn't the default
export HUB_PORT INFERENCE_PORT
INFERENCE_URL=http://127.0.0.1:$INFERENCE_PORT

export COMPOSE_PROJECT_NAME=onprem-model-delivery-demo COMPOSE_PROFILES=local-hub
export HUB_DATA_DIR=$DEMO/data INFERENCE_HUB_TOKEN_FILE=$DEMO/hub_token
export MODEL_HUB_STORAGE_DIR=$DEMO/data/models
export MODEL_HUB_TOKENS_FILE=$DEMO/data/tokens/tokens.json
export MODEL_HUB_ASSIGNMENTS_FILE=$DEMO/data/tokens/assignments.json
export INFERENCE_HUB_URL=http://model-hub:8080 INFERENCE_HUB_ALLOW_HTTP=true # local only: plain http
export INFERENCE_MODEL_NAME=$MODEL INFERENCE_MODEL_VERSION= # follow the Assigned Version
export INFERENCE_UPDATE_INTERVAL_SECONDS=${INFERENCE_UPDATE_INTERVAL_SECONDS:-10}
HUB_UID=$(id -u) HUB_GID=$(id -g)
export HUB_UID HUB_GID

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[31mError:\033[0m %s\n' "$*" >&2; exit 1; }
hub() { (cd "$ROOT/hub" && uv run -q model-hub "$@"); }
compose() { (cd "$ROOT/inference" && docker compose "$@"); }
api_key() { cat "$DEMO/api_key"; }
logs_hint() { echo "Logs: cd inference && docker compose -p $COMPOSE_PROJECT_NAME logs inference"; }

ready_json() { curl -s "$INFERENCE_URL/ready" 2>/dev/null || true; }
ready_field() { # ready_field <field>: one field of /ready, empty if the server doesn't answer
  ready_json | python3 -c "import json,sys
try: print(json.load(sys.stdin).get(sys.argv[1]) or '')
except Exception: print('')" "$1"
}
served_version() { # the version of $MODEL that answers right now; empty while loading or another model
  if [ "$(ready_field status)" = ready ] && [ "$(ready_field model)" = "$MODEL" ]; then ready_field version; fi
}
require_running() { [ -n "$(served_version)" ] || die "The demo isn't serving $MODEL. Run ./demo.sh up first."; }
wait_or_die() { wait_for_version "$1" 300 || die "Didn't switch to $1. $(logs_hint)"; }

sort_versions() { # stdin: names, one per line → only v1, v2, … sorted by number, space separated
  python3 -c "import re,sys
names = [l.strip() for l in sys.stdin if re.fullmatch(r'v[0-9]+', l.strip())]
print(' '.join(sorted(names, key=lambda n: int(n[1:]))))"
}
published() { # published versions of $MODEL on the Model Hub, e.g. "v1 v2 v3"
  local d
  for d in "$MODEL_HUB_STORAGE_DIR/$MODEL"/v*; do
    [ -d "$d" ] && basename "$d"
  done | sort_versions
}
latest_published() { published | awk '{print $NF}'; }
on_server() { # versions of $MODEL on the Inference Server's volume (only while it runs)
  compose exec -T inference ls "/models/$MODEL" 2>/dev/null | sort_versions || true
}
assigned_version() {
  hub assignments list | python3 -c "import json,sys
for a in json.load(sys.stdin):
    if a.get('customer') == sys.argv[1] and a.get('model') == sys.argv[2]: print(a.get('version') or '')" "$CUSTOMER" "$MODEL"
}

port_in_use() {
  python3 -c "import socket,sys
s = socket.socket(); s.settimeout(0.5)
sys.exit(0 if s.connect_ex(('127.0.0.1', int(sys.argv[1]))) == 0 else 1)" "$1"
}

free_port() { # free_port <service> <port> <set by you> <don't use>: print a free port
  local name=$1 port=$2 explicit=$3 avoid=$4 p
  if ! port_in_use "$port" && [ "$port" != "$avoid" ]; then
    echo "$port"
    return
  fi
  [ -z "$explicit" ] || die "Port $port ($name) is taken. Choose another one, or leave the variable unset and the script finds a free port."
  for p in $(seq $((port + 1)) $((port + 50))); do
    if ! port_in_use "$p" && [ "$p" != "$avoid" ]; then
      echo "   Port $port is taken by another program; the $name uses port $p." >&2
      echo "$p"
      return
    fi
  done
  die "No free port between $port and $((port + 50)) for the $name."
}

port_note() { # port_note <port> <default> <set by you> <changed now>: why a port isn't the default
  if [ "$1" = "$2" ]; then
    echo ""
  elif [ -n "$3" ]; then
    echo "   (set by you)"
  elif [ -n "$4" ]; then
    echo "   (port $2 is taken by another program)"
  else
    echo "   (remembered in .demo/ports from an earlier run)"
  fi
}

choose_ports() { # only while the demo isn't running; remembers the ports in .demo/ports
  local hub_before=$HUB_PORT inference_before=$INFERENCE_PORT
  if [ -z "$(compose ps -q 2>/dev/null)" ]; then
    HUB_PORT=$(free_port "Model Hub" "$HUB_PORT" "$EXPLICIT_HUB_PORT" "")
    INFERENCE_PORT=$(free_port "Inference Server" "$INFERENCE_PORT" "$EXPLICIT_INFERENCE_PORT" "$HUB_PORT")
    export HUB_PORT INFERENCE_PORT
    INFERENCE_URL=http://127.0.0.1:$INFERENCE_PORT
  fi
  HUB_PORT_NOTE=$(port_note "$HUB_PORT" "$DEFAULT_HUB_PORT" "$EXPLICIT_HUB_PORT" "$([ "$HUB_PORT" != "$hub_before" ] && echo y)")
  INFERENCE_PORT_NOTE=$(port_note "$INFERENCE_PORT" "$DEFAULT_INFERENCE_PORT" "$EXPLICIT_INFERENCE_PORT" "$([ "$INFERENCE_PORT" != "$inference_before" ] && echo y)")
  printf 'HUB_PORT=%s\nINFERENCE_PORT=%s\n' "$HUB_PORT" "$INFERENCE_PORT" >"$PORTS_FILE"
}

check_tools() {
  local tool
  for tool in docker uv curl python3; do
    command -v "$tool" >/dev/null || die "'$tool' is missing. Requirements: README.md, section 2."
  done
  docker info >/dev/null 2>&1 || die "Docker isn't running. Please start Docker."
  docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing ('docker compose version')."
}

wait_for_version() { # wait_for_version <version|any> <seconds>
  local want=$1 limit=$2 waited=0 v
  while [ "$waited" -lt "$limit" ]; do
    v=$(served_version)
    if [ -n "$v" ] && { [ "$want" = any ] || [ "$v" = "$want" ]; }; then return 0; fi
    sleep 2
    waited=$((waited + 2))
    if [ $((waited % 20)) -eq 0 ]; then printf '   … still waiting after %s s\n' "$waited"; fi
  done
  return 1
}

ensure_token() { # one Customer Token for both demo models; replaces older ones that lack a model
  local tokens covered old_ids out new_id id
  tokens=$(hub token list)
  covered=$(printf '%s' "$tokens" | python3 -c "import json,sys
customer, need = sys.argv[1], set(sys.argv[2:])
mine = [t for t in json.load(sys.stdin) if t['customer'] == customer and not t.get('revoked_at')]
print('yes' if any('*' in t['models'] or need <= set(t['models']) for t in mine) else '')
print(' '.join(t['id'] for t in mine))" "$CUSTOMER" "$CLASSIFIER" "$LLM")
  old_ids=$(printf '%s\n' "$covered" | sed -n 2p)
  if [ -s "$INFERENCE_HUB_TOKEN_FILE" ] && [ "$(printf '%s\n' "$covered" | head -1)" = yes ]; then
    echo "   Customer Token already there: $INFERENCE_HUB_TOKEN_FILE"
    return
  fi
  # prints "created tok_… for demo, models: …" and then the Customer Token itself, once
  out=$(hub token add --customer "$CUSTOMER" --models "$CLASSIFIER,$LLM" 2>/dev/null)
  new_id=$(printf '%s\n' "$out" | head -1 | awk '{print $2}')
  (umask 077 && printf '%s\n' "$out" | tail -1 >"$INFERENCE_HUB_TOKEN_FILE")
  for id in $old_ids; do hub token revoke "$id" >/dev/null; done
  echo "   Customer Token $new_id created for $CLASSIFIER and $LLM (the Model Hub stores only its hash)"
  if [ -n "$old_ids" ]; then echo "   older Customer Token revoked: $old_ids"; fi
}

chat() { # chat [text]: talk to the model the server serves now (scripts/demo_chat.py)
  python3 "$ROOT/scripts/demo_chat.py" "$INFERENCE_URL" "$DEMO/api_key" "$@"
}

test_model() {
  if [ "$MODEL" = "$LLM" ]; then
    chat "Summarise in one sentence: Our invoice #4411 is overdue, please pay within 7 days."
  else
    chat "Our invoice #4411 is overdue, please pay within 7 days."
  fi
}

next_steps() { # what to try next, for the model that is active now
  echo "Next:"
  if [ "$MODEL" = "$LLM" ]; then
    echo "  ./demo.sh chat         chat with the language model"
    echo "  ./demo.sh classifier   switch to the classifier"
  else
    echo "  ./demo.sh chat         classify your own texts (type a text, get a score per label)"
    echo "  ./demo.sh llm          switch to the language model"
  fi
  echo "  ./demo.sh update       roll out a new version without downtime"
  echo "  ./demo.sh rollback     go back to the previous version"
  echo "  ./demo.sh status       which model and version answer, which versions exist where"
  echo "  ./demo.sh down         stop everything"
}

cmd_up() {
  check_tools
  mkdir -p "$DEMO"
  chmod 700 "$DEMO"
  choose_ports
  local src assigned
  src=$(src_dir "$MODEL")

  say "1/6 Download the model $MODEL ($(model_info "$MODEL" size), only the first time)"
  if [ -f "$src/model.safetensors" ]; then
    echo "   already there: $src"
  else
    # shellcheck disable=SC2046 # the file list is meant to split into arguments
    uvx --from huggingface_hub hf download "$(model_info "$MODEL" repo)" \
      --revision "$(model_info "$MODEL" revision)" --local-dir "$src" $(model_info "$MODEL" files)
  fi

  say "2/6 Publish $MODEL as a Model Version on the Model Hub"
  if [ -n "$(published)" ]; then
    echo "   already published: $(published)"
  else
    hub publish "$src" --model "$MODEL" --version v1 >/dev/null
    echo "   published: v1 (Manifest with the size and sha256 of every file)"
  fi

  say "3/6 Create the Customer Token and the API Key"
  ensure_token
  if [ ! -s "$DEMO/api_key" ]; then
    (umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(32))' >"$DEMO/api_key")
  fi
  echo "   API Key for the Inference Server: $DEMO/api_key"

  say "4/6 Assign a version of $MODEL to the customer '$CUSTOMER'"
  assigned=$(assigned_version)
  if [ -n "$assigned" ]; then
    echo "   already assigned: $assigned"
  else
    hub assign --customer "$CUSTOMER" --model "$MODEL" --version v1
  fi

  say "5/6 Build and start the Model Hub and the Inference Server (the first build takes a few minutes)"
  echo "$MODEL" >"$MODEL_FILE"
  INFERENCE_API_KEY=$(api_key) compose up -d --build
  echo "   The Inference Server now downloads $MODEL from the Model Hub and checks every checksum."
  if ! wait_for_version any 900; then
    compose logs --tail 30 inference >&2 || true
    die "The Inference Server didn't become ready (logs above). $(logs_hint)"
  fi
  echo "   ready: $(ready_json)"

  say "6/6 Test the model: $(model_info "$MODEL" task)"
  test_model

  cat <<EOF

Done. Both services run in Docker on this machine:
  Model Hub:         http://127.0.0.1:$HUB_PORT$HUB_PORT_NOTE
  Inference Server:  $INFERENCE_URL$INFERENCE_PORT_NOTE
  Serving:           $MODEL, $(model_info "$MODEL" task)

EOF
  next_steps
}

cmd_switch() { # cmd_switch <model>: serve another model (restarts the Inference Server with it)
  local target=$1
  if [ "$MODEL" = "$target" ] && [ -n "$(served_version)" ]; then
    echo "   $target is already being served."
    return
  fi
  say "Switch the Inference Server to $target: $(model_info "$target" task)"
  echo "   One Inference Server serves one model at a time, so the server restarts with $target."
  MODEL=$target
  export INFERENCE_MODEL_NAME=$target
  cmd_up
}

cmd_chat() { # talks to the model that is active; switching is only done by llm and classifier
  check_tools
  require_running
  chat "$@"
}

cmd_update() {
  check_tools
  require_running
  local before next
  before=$(served_version)
  next=v$(($(latest_published | tr -d v) + 1))
  say "Publish Model Version $MODEL $next (the same files, for the demo) and assign it"
  hub publish "$(src_dir "$MODEL")" --model "$MODEL" --version "$next" >/dev/null
  hub assign --customer "$CUSTOMER" --model "$MODEL" --version "$next"
  say "Wait for the Inference Server to switch ($before keeps answering every request meanwhile)"
  echo "   The server asks every $INFERENCE_UPDATE_INTERVAL_SECONDS s and loads $next in the background."
  wait_or_die "$next"
  compose logs --no-log-prefix inference 2>/dev/null |
    grep -E "Assigned Version changed.*to=$next|$MODEL/$next downloaded|switched.*to=$next" | sed 's/^/   /' || true
  echo "   switched: $before → $next"
  test_model
}

cmd_rollback() {
  check_tools
  require_running
  local current previous
  current=$(served_version)
  # The server keeps the version it replaced next to the current one (ADR 0006). That one,
  # not "current minus one", is what a rollback loads without a download: update publishes
  # the next number after the highest on the Model Hub, so served versions can have gaps.
  previous=$(on_server | tr ' ' '\n' | grep -vx "$current" | tail -n 1 || true)
  [ -n "$previous" ] || die "The server has no previous version of $MODEL on its volume (only $current), so there's nothing to roll back to without a download. Run ./demo.sh update first."
  say "Back to $MODEL $previous (still on the volume, so it's only loaded)"
  hub assign --customer "$CUSTOMER" --model "$MODEL" --version "$previous"
  wait_or_die "$previous"
  echo "   switched: $current → $previous"
  test_model
}

cmd_status() {
  local status serving answering assigned server
  status=$(ready_field status)
  serving=$(ready_field model)
  answering=$(served_version)
  if [ -n "$answering" ]; then
    :
  elif [ "$status" = loading ]; then
    answering="– (the model is still loading)"
  elif [ -n "$serving" ]; then
    answering="– (the server serves $serving, not $MODEL; run ./demo.sh up to serve $MODEL again)"
  else
    answering="– (the demo isn't running; start it with ./demo.sh up)"
  fi
  assigned=$([ -f "$MODEL_HUB_ASSIGNMENTS_FILE" ] && assigned_version || true)
  server=$([ -n "$status" ] && on_server || true)
  printf '\n  %-17s %s\n' "Model:" "$MODEL, $(model_info "$MODEL" task)"
  printf '  %-17s %s\n' "Answering:" "$answering"
  printf '  %-17s %s\n' "Assigned:" "${assigned:-–}   (the version the server should use; change it with update/rollback)"
  printf '  %-17s %s\n' "On the server:" "${server:-–}   (the current one and, after a switch, the previous one for a quick rollback)"
  printf '  %-17s %s\n' "On the Model Hub:" "$(published || true)   (published; never change and are never deleted)"
  printf '\n  Model Hub: http://127.0.0.1:%s   Inference Server: %s\n' "$HUB_PORT" "$INFERENCE_URL"
  if [ -n "$assigned" ] && [ "$answering" != "${answering#v}" ] && [ "$answering" != "$assigned" ]; then
    printf '\n  Note: the server switches to %s soon; it asks every %s s.\n' "$assigned" "$INFERENCE_UPDATE_INTERVAL_SECONDS"
  fi
  echo
}

cmd_down() {
  say "Remove the containers and the model volume"
  compose down -v
  echo "   The downloaded models and the Model Hub's data stay in .demo/ (delete them: ./demo.sh clean)."
}

cmd_clean() {
  cmd_down
  rm -rf "$DEMO"
  echo "   .demo/ deleted."
}

usage() { awk 'NR > 1 && /^set -euo pipefail/ { exit } NR > 1' "$0" | sed 's/^# \{0,1\}//'; }

case "${1:-help}" in
up) cmd_up ;;
chat) shift && cmd_chat "$@" ;;
llm | classifier)
  [ $# -eq 1 ] || die "'$1' only switches the model and takes no text. To send a text: ./demo.sh chat \"your text\""
  check_tools
  if [ "$1" = llm ]; then cmd_switch "$LLM"; else cmd_switch "$CLASSIFIER"; fi
  ;;
update) cmd_update ;;
rollback) cmd_rollback ;;
status) cmd_status ;;
down) cmd_down ;;
clean) cmd_clean ;;
-h | --help | help) usage ;;
*) die "unknown command '$1'. List the commands: ./demo.sh" ;;
esac
