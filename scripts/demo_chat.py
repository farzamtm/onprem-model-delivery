"""Talk to the model the Inference Server serves right now; used by ../demo.sh chat.

    python3 scripts/demo_chat.py <inference server url> <api key file> [text]

The server says which model it serves (GET /ready), and the client talks to that one:

- language model (task "generate"): a chat; the conversation is kept, so the model sees earlier
  messages. /reset starts a new conversation.
- classifier (task "classify"): each line you type is classified against the current labels.
  /labels shows them, /labels a, b, c sets them, /multi lets several labels fit at once.

/exit or Ctrl+D quits. With a text argument: one question or one text, then exit.
Standard library only. Texts and answers are printed to the terminal, never logged.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

SYSTEM_MESSAGE = {"role": "system", "content": "You are a helpful, concise assistant."}
MAX_HISTORY = 15  # the server accepts 16 messages per request; one is the system message
MAX_NEW_TOKENS = 200
DEFAULT_LABELS = ["finance", "technology", "sports", "complaint", "praise"]
MAX_LABELS = 10  # the server's default limit (INFERENCE_MAX_LABELS)
BUSY_RETRIES = 5
ERROR_HINTS = {
    401: "wrong API Key",
    409: "the server switched models meanwhile; start ./demo.sh chat again",
    422: "the request is outside the server's limits (too long, or labels empty or repeated)",
}


def get_ready(url: str) -> dict:
    """GET /ready: which model the server serves and whether it's loaded (open, no API Key)."""
    try:
        with urllib.request.urlopen(url + "/ready", timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:  # 503 while loading still has a JSON body
        return json.loads(error.read() or b"{}")


def post(url: str, api_key: str, path: str, payload: dict) -> dict:
    """POST a JSON request; waits and retries while the server answers 503 (busy or loading)."""
    request = urllib.request.Request(
        url + path,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
    )
    for _ in range(BUSY_RETRIES):
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code != 503:
                raise
            time.sleep(int(error.headers.get("Retry-After", "5")))
    raise TimeoutError("the server stayed busy; try again")


def send(url: str, api_key: str, path: str, payload: dict) -> dict | None:
    """post(), printing a short explanation instead of raising; None on failure."""
    try:
        return post(url, api_key, path, payload)
    except urllib.error.HTTPError as error:
        print(f"   error {error.code}: {ERROR_HINTS.get(error.code, error.reason)}")
    except (TimeoutError, urllib.error.URLError) as error:
        print(f"   error: {getattr(error, 'reason', error)}")
    return None


class LanguageModelChat:
    """A conversation with the language model (/v1/model/generative)."""

    intro = "Chat with the language model. It runs on your CPU, so an answer takes a few seconds."
    commands = "Commands: /reset starts a new conversation, /exit (or Ctrl+D) quits."
    prompt = "you"

    def __init__(self, url: str, api_key: str):
        self.url, self.api_key = url, api_key
        self.history: list[dict] = []

    def command(self, text: str) -> bool:
        """Handle a /command; True if it was one."""
        if text == "/reset":
            self.history.clear()
            print("   new conversation")
            return True
        return False

    def handle(self, text: str) -> None:
        self.history.append({"role": "user", "content": text})
        del self.history[:-MAX_HISTORY]
        started = time.time()
        payload = {"messages": [SYSTEM_MESSAGE, *self.history], "max_new_tokens": MAX_NEW_TOKENS}
        answer = send(self.url, self.api_key, "/v1/model/generative", payload)
        if answer is None:
            self.history.pop()
            return
        self.history.append({"role": "assistant", "content": answer["text"]})
        print(f"\nassistant ({answer['model']} {answer['version']}): {answer['text']}")
        print(
            f"   [{time.time() - started:.1f} s, {answer['usage']['completion_tokens']} tokens, "
            f"finish_reason={answer['finish_reason']}]"
        )


class ClassifierChat:
    """Classify each text against the current labels (/v1/model/classifier)."""

    intro = "Classify texts with the classifier: type a text, get a score for every label."
    commands = (
        "Commands: /labels shows the labels, /labels a, b, c sets them, "
        "/multi lets several labels fit at once, /exit (or Ctrl+D) quits."
    )
    prompt = "text"

    def __init__(self, url: str, api_key: str):
        self.url, self.api_key = url, api_key
        self.labels = list(DEFAULT_LABELS)
        self.multi_label = False

    def show_labels(self) -> None:
        mode = "several can fit" if self.multi_label else "exactly one fits"
        print(f"   labels: {', '.join(self.labels)}   ({mode})")

    def command(self, text: str) -> bool:
        """Handle a /command; True if it was one."""
        if text == "/multi":
            self.multi_label = not self.multi_label
            self.show_labels()
            return True
        if text == "/labels" or text.startswith("/labels "):
            new = [label.strip() for label in text[len("/labels") :].split(",") if label.strip()]
            unique = list(dict.fromkeys(new))
            if new and not 1 <= len(unique) <= MAX_LABELS:
                print(f"   give 1 to {MAX_LABELS} labels, separated by commas")
            elif unique:
                self.labels = unique
            self.show_labels()
            return True
        if text == "/reset":
            print("   nothing to reset: the classifier looks at each text on its own")
            return True
        return False

    def handle(self, text: str) -> None:
        started = time.time()
        payload = {"texts": [text], "labels": self.labels, "multi_label": self.multi_label}
        answer = send(self.url, self.api_key, "/v1/model/classifier", payload)
        if answer is None:
            return
        print(f"\nclassifier ({answer['model']} {answer['version']}):")
        for label in answer["results"][0]["labels"]:
            bar = "█" * round(label["score"] * 20)
            print(f"   {label['label']:<16} {label['score']:.2f}  {bar}")
        print(f"   [{time.time() - started:.1f} s]")


def interactive(session) -> None:
    print(session.intro)
    print(session.commands)
    if isinstance(session, ClassifierChat):
        session.show_labels()
    while True:
        try:
            text = input(f"\n{session.prompt}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if text in ("/exit", "/quit"):
            return
        if text and not session.command(text):
            session.handle(text)


def main() -> None:
    url, key_file = sys.argv[1], sys.argv[2]
    with open(key_file) as file:
        api_key = file.read().strip()
    ready = get_ready(url)
    if ready.get("status") != "ready":
        sys.exit("The Inference Server isn't ready yet. Check with ./demo.sh status.")
    sessions = {"generate": LanguageModelChat, "classify": ClassifierChat}
    if ready.get("task") not in sessions:
        sys.exit(f"Unknown model task {ready.get('task')!r}; can't chat with it.")
    session = sessions[ready["task"]](url, api_key)
    if len(sys.argv) > 3:
        text = " ".join(sys.argv[3:])
        print(f"{session.prompt}: {text}")
        if isinstance(session, ClassifierChat):
            session.show_labels()
        session.handle(text)
    else:
        interactive(session)


if __name__ == "__main__":
    main()
