# On-Prem ML: Modelle über eine Domain ausliefern, Updates ohne Ausfall

Dieses Repository ist ein **Portfolio-Projekt**. Es gibt keinen produktiven Betrieb und keine echten Kunden; alles läuft und wird lokal getestet.

**Das Szenario:** Ein ML-Modell läuft auf dem Server eines Kunden, dessen Firewall nur die Docker-Registry und **eine** Domain von uns durchlässt. Die Lösung liefert das Modell getrennt von der Software aus: Das Docker-Image enthält kein Modell mehr. Der Server lädt das Modell einmal von unserer Domain, prüft jede Datei und wechselt später ohne Ausfall auf neue Modellversionen.

- **Die Lösung, erklärt und präsentiert:** [docs/task4-presentation.md](docs/task4-presentation.md) (Deutsch), [docs/task4-presentation-en.md](docs/task4-presentation-en.md) (Englisch), Folien in [slides/](slides/)
- **Diese Datei:** wie du das Projekt startest und benutzt, Schritt für Schritt; englische Fassung: [README.en.md](README.en.md)

## Inhalt

1. [Überblick: Architektur und Abläufe](#1-überblick)
2. [Voraussetzungen](#2-voraussetzungen)
3. [Schnellstart: ein Befehl](#3-schnellstart-ein-befehl)
4. [Schritt für Schritt: alles lokal ausprobieren](#4-schritt-für-schritt-alles-lokal-ausprobieren)
5. [Konzept: so liefe es beim Kunden](#5-konzept-so-liefe-es-beim-kunden)
6. [Ein anderes Modell verwenden](#6-ein-anderes-modell-verwenden)
7. [Benutzung: die Schnittstellen](#7-benutzung-die-schnittstellen)
8. [Häufige Probleme](#8-häufige-probleme)
9. [Entwicklung und Tests](#9-entwicklung-und-tests)
10. [Projektstruktur und Dokumentation](#10-projektstruktur-und-dokumentation)

## 1. Überblick

Das Projekt besteht aus zwei Diensten:

| Dienst | Ordner | Läuft bei | Aufgabe |
|---|---|---|---|
| **Model Hub** | [`hub/`](hub/) | uns, auf unserer Domain | stellt Modelle in festen Versionen bereit, nur mit Schlüssel (Customer Token) |
| **Inference Server** | [`inference/`](inference/) | dem Kunden, als Docker-Container | lädt das Modell vom Model Hub, beantwortet Anfragen der Anwendungen des Kunden |

### Architektur

```mermaid
flowchart LR
    subgraph uns["Bei uns: eine Domain, z. B. models.example.com"]
        team(["ML-Team"])
        cli["model-hub CLI<br/>publish · token add · assign"]
        hub["Model Hub<br/>FastAPI"]
        models[("Model Versions<br/>mit Manifest (sha256)")]
        keys[("Customer Tokens (nur Hash)<br/>Assigned Versions")]
    end
    subgraph kunde["Server des Kunden"]
        inf["Inference Server<br/>Docker, Image ohne Modell"]
        vol[("Volume /models<br/>Model Versions")]
        apps(["Anwendungen des Kunden"])
    end
    registry[["Docker-Registry"]]

    team --> cli
    cli --> models
    cli --> keys
    hub --- models
    hub --- keys
    inf -- "HTTPS + Customer Token<br/>nur ausgehend, keine Umleitung" --> hub
    inf <--> vol
    apps -- "/v1/model/classifier · /v1/model/generative<br/>mit API Key" --> inf
    registry -. "Image: nur Software" .-> inf
```

- **Nur ausgehend:** Der Inference Server fragt, der Model Hub antwortet. Beim Kunden muss kein Port geöffnet werden, und jedes Byte kommt von unserer einen Domain.
- **Zwei Schlüssel:** Der **Customer Token** erlaubt dem Server das Herunterladen vom Model Hub. Der **API Key** erlaubt den Anwendungen des Kunden, den Server zu benutzen.
- **Modell und Software getrennt:** Die Docker-Registry liefert nur das Image. Das Modell kommt einmal vom Model Hub und bleibt auf dem Volume.

### Ablauf: erster Start und Neustart

```mermaid
sequenceDiagram
    autonumber
    participant I as Inference Server
    participant V as Volume /models
    participant H as Model Hub
    I->>V: Ist die Model Version schon da?
    alt Neustart: schon da
        V-->>I: ja
        I->>I: Modell laden, bereit nach ca. 5 s
    else erster Start: fehlt
        I->>H: GET …/assigned: welche Version?
        H-->>I: v1
        I->>H: GET …/v1/manifest
        H-->>I: Dateien mit Größe und sha256
        loop jede Datei
            I->>H: GET …/v1/files/… (abgebrochen? dort weitermachen)
            H-->>I: Datei, vom Model Hub selbst gesendet
            I->>I: sha256 prüfen
        end
        I->>V: versteckten Teilordner in einem Schritt umbenennen
        I->>I: Modell laden, bereit (lokal 10 bis 40 s bei 1,6 GB)
    end
```

Ein halb geladenes Modell wird nie benutzt: Der Ordner der Model Version entsteht erst, wenn jede Prüfsumme stimmt.

### Ablauf: Update ohne Ausfall

```mermaid
sequenceDiagram
    participant W as wir
    participant H as Model Hub
    participant I as Inference Server
    participant A as Anwendungen
    W->>H: model-hub assign v2
    I->>H: GET …/assigned (alle 5 min)
    H-->>I: v2 (bisher v1)
    par v1 antwortet weiter
        A->>I: POST /v1/model/classifier
        I-->>A: Antwort von v1
    and im Hintergrund
        I->>H: v2 herunterladen, jede sha256 prüfen
        I->>I: v2 in den Speicher laden
    end
    I->>I: umschalten, ein Schritt
    A->>I: POST /v1/model/classifier
    I-->>A: Antwort von v2
    Note over I: v1 bleibt auf dem Volume:<br/>Rollback = v1 wieder zuweisen
```

Schlägt etwas fehl (Model Hub nicht erreichbar, Download oder Laden kaputt), läuft die alte Version einfach weiter.

### Ablauf: eine Anfrage

```mermaid
flowchart LR
    req(["POST /v1/model/classifier<br/>Authorization: Bearer API Key"]) --> auth{"API Key richtig?"}
    auth -- nein --> e401["401"]
    auth -- ja --> lim{"innerhalb der Grenzen?"}
    lim -- nein --> e422["422"]
    lim -- ja --> busy{"Modell frei?"}
    busy -- "nach 30 s nicht" --> e503["503 + Retry-After"]
    busy -- ja --> model["Modell rechnet<br/>offline"]
    model --> ok(["200: Labels mit Wahrscheinlichkeit<br/>und Model Version"])
```

Protokolliert werden nur Anzahlen und Zeiten, nie die Texte des Kunden oder der API Key.

Die wichtigsten Begriffe (ausführlich in [GLOSSARY.md](GLOSSARY.md)):

| Begriff | Bedeutung |
|---|---|
| **Model Version** | eine feste Version eines Modells, z. B. `bart-large-mnli` `v1`; ändert sich nie |
| **Manifest** | Liste aller Dateien einer Model Version mit Größe und sha256-Prüfsumme |
| **Customer Token** | Schlüssel eines Kunden zum Herunterladen vom Model Hub |
| **Assigned Version** | die Model Version, die ein Kunde gerade nutzen soll |
| **API Key** | Schlüssel, mit dem die Anwendungen des Kunden den Inference Server aufrufen |

## 2. Voraussetzungen

- **macOS oder Linux** mit einer Shell (bash oder zsh)
- **Docker** mit Compose v2 (`docker compose version`), mindestens **4 GB Arbeitsspeicher** für Docker; beim Umschalten auf eine neue Version sind kurz zwei Modelle geladen
- **[uv](https://docs.astral.sh/uv/)** (Python-Paketmanager; installiert Python bei Bedarf selbst), **curl** und **python3**: nur für `./demo.sh` und Abschnitt 4. Der Weg „Nur mit Docker“ in Abschnitt 3 braucht sie nicht, dafür Docker Engine 26 oder neuer (`docker version`)
- **etwa 10 GB freier Speicherplatz** (Klassifikator 1,6 GB, Sprachmodell 1 GB, Docker-Images rund 2 GB, Platz für weitere Versionen)
- frei: die Ports **8080** (Model Hub) und **8000** (Inference Server); andere Ports mit `HUB_PORT` und `INFERENCE_PORT`

## 3. Schnellstart: ein Befehl

```bash
git clone https://github.com/farzamtm/onprem-model-delivery.git
cd constrained-mlops
./demo.sh            # zeigt alle Befehle
./demo.sh up         # richtet alles ein und startet die Docker-Container
```

`./demo.sh up` erledigt die Schritte aus Abschnitt 4 automatisch: Es lädt das Modell (zuerst das Sprachmodell Qwen2.5-0.5B-Instruct, rund 1 GB, nur beim ersten Mal), veröffentlicht es im Model Hub, legt Customer Token und API Key an, weist die Version zu, startet beide Dienste in Docker, wartet, bis der Inference Server bereit ist, und testet das Modell: der Klassifikator ordnet einen Beispieltext ein, das Sprachmodell beantwortet eine Frage. Der erste Lauf dauert einige Minuten (Images bauen, Modell laden), spätere Läufe Sekunden. Die Ausgabe des Skripts ist Englisch.

**Nur mit Docker, ohne uv, curl und python3:**

```bash
docker compose up -d                                    # vorbereiten, bauen, starten
docker compose logs -f setup inference                  # fertig bei „model ready“
docker compose exec inference cat /run/setup/api_key    # API Key für Anfragen
docker compose down -v                                  # alles stoppen und löschen, auch Downloads
```

Der einmalige Dienst `setup` ([`scripts/docker_setup.py`](scripts/docker_setup.py)) erledigt die Schritte 2 bis 5 aus Abschnitt 4 im Image des Model Hub: Modell von Hugging Face laden (feste Revision, nur safetensors, Größe und Prüfsumme jeder Datei gegen Hugging Face geprüft), als v1 veröffentlichen, Customer Token und API Key anlegen, v1 zuweisen. Erst danach starten Model Hub und Inference Server. Erledigte Schritte überspringt er, ein zweites `docker compose up` dauert Sekunden. Klassifikator statt Sprachmodell: `INFERENCE_MODEL_NAME=bart-large-mnli docker compose up -d`. `setup` gibt es nur für den lokalen Lauf, beim Kunden läuft nur der Inference Server ([ADR 0004](docs/adr/0004-download-in-container-only-from-model-hub.md)). Update, Rollback und Chat bietet weiterhin `./demo.sh`.

**Mit dem Modell reden:** Ein Inference Server bedient immer ein Modell; `./demo.sh up` startet ihn mit dem Sprachmodell Qwen2.5-0.5B-Instruct (rund 1 GB, feste Revision). `./demo.sh chat` redet immer mit dem gerade aktiven Modell und schaltet nie selbst um:

- **Sprachmodell aktiv:** ein Chat im Terminal. Das Gespräch bleibt erhalten, bis du `/reset` eingibst. Eine Antwort dauert auf der CPU einige Sekunden.
- **Klassifikator aktiv:** du gibst einen Text ein und bekommst eine Bewertung je Label. `/labels` zeigt die Labels, `/labels finance, complaint, praise` setzt neue, `/multi` erlaubt, dass mehrere Labels zugleich passen.

`/exit` oder Strg+D beendet den Chat. Umschalten geht nur mit `./demo.sh classifier` (bart-large-mnli, beim ersten Mal 1,6 GB Download) und `./demo.sh llm`. Der jeweils andere Endpunkt antwortet solange mit `409`.

| Befehl | Was er tut |
|---|---|
| `./demo.sh` | zeigt alle Befehle mit Beschreibung |
| `./demo.sh up` | richtet alles ein und startet es: lädt das aktive Modell von Hugging Face (nur beim ersten Mal, feste Revision, nur safetensors), veröffentlicht es als Model Version v1 im lokalen Model Hub, legt Customer Token und API Key an, weist v1 dem Demo-Kunden zu, baut und startet beide Container und schickt eine Testanfrage. Aktiv ist anfangs das Sprachmodell. Mehrfach ausführbar: Erledigte Schritte werden übersprungen. |
| `./demo.sh chat` | redet im Terminal mit dem aktiven Modell und schaltet nie selbst um. Sprachmodell: ein Chat, das Gespräch bleibt erhalten, `/reset` beginnt neu. Klassifikator: Text eingeben, Bewertung je Label bekommen; `/labels` zeigt oder setzt die Labels, `/multi` lässt mehrere zugleich passen. `/exit` oder Strg+D beendet. |
| `./demo.sh chat "Text"` | eine Frage an das Sprachmodell oder ein Text an den Klassifikator (mit den Standard-Labels), dann Ende |
| `./demo.sh llm` | bedient das Sprachmodell Qwen2.5-0.5B-Instruct (`/v1/model/generative`); startet den Inference Server damit neu, beim ersten Mal rund 1 GB Download. Solange es aktiv ist, antwortet `/v1/model/classifier` mit `409`, und `chat` redet mit dem Sprachmodell. |
| `./demo.sh classifier` | bedient den Klassifikator bart-large-mnli (`/v1/model/classifier`: Texte und Labels hinein, Bewertung je Label heraus); startet den Server damit neu, beim ersten Mal 1,6 GB Download. Solange er aktiv ist, antwortet `/v1/model/generative` mit `409`, und `chat` klassifiziert. |
| `./demo.sh update` | rollt eine neue Model Version des aktiven Modells ohne Ausfall aus: veröffentlicht die nächste Version (für die Demo dieselben Dateien), weist sie zu und wartet, bis der Server sie im Hintergrund geladen hat und umschaltet. Bis dahin antwortet die alte Version. Danach eine Testanfrage. |
| `./demo.sh rollback` | weist die Version wieder zu, die der Server beim letzten Umschalten ersetzt hat. Sie liegt noch auf seinem Volume und wird nur geladen, nie heruntergeladen. Vor dem ersten `update` gibt es keine solche Version; dann bricht das Skript mit einer Meldung ab. Danach eine Testanfrage. |
| `./demo.sh status` | zeigt das aktive Modell und wo jede Version ist: welche antwortet, welche im Model Hub zugewiesen ist, welche auf dem Volume des Servers liegen und welche veröffentlicht sind; dazu die Adressen beider Dienste |
| `./demo.sh down` | stoppt und entfernt beide Container und das Modell-Volume des Servers. Downloads, veröffentlichte Versionen, Schlüssel und Ports bleiben in `.demo/`, der nächste `./demo.sh up` geht schnell. |
| `./demo.sh clean` | wie `down`, und löscht zusätzlich `.demo/` mit allem darin, auch die Downloads; der nächste `./demo.sh up` beginnt von vorn |

**Ports:** Der Model Hub nutzt 8080, der Inference Server 8000. Ist ein Port schon von einem anderen Programm belegt, nimmt das Skript den nächsten freien, sagt das (z. B. `Port 8080 is taken by another program; the Model Hub uses port 8081.`) und merkt ihn sich in `.demo/ports` für `update`, `rollback` und `status`. Wer einen Port fest vorgeben will: `HUB_PORT=9080 INFERENCE_PORT=9000 ./demo.sh up`; ist der dann belegt, bricht das Skript mit einer Meldung ab.

Alle Daten der Demo liegen in `.demo/` (nicht in git): heruntergeladene Modelle, Daten des Model Hub, Customer Token, API Key (`.demo/api_key`), das aktive Modell und die Ports. Am Ende zeigt das Skript die Adressen beider Dienste; die Beispiele unten nehmen Port 8000 für den Inference Server an.

Selbst eine Anfrage an den Klassifikator schicken (nach `./demo.sh classifier`):

```bash
curl -H "Authorization: Bearer $(cat .demo/api_key)" -H 'Content-Type: application/json' \
  -d '{"texts": ["The delivery was late."], "labels": ["complaint", "praise"]}' \
  http://127.0.0.1:8000/v1/model/classifier
```

Oder an das Sprachmodell (nach `./demo.sh up` oder `./demo.sh llm`):

```bash
curl -H "Authorization: Bearer $(cat .demo/api_key)" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "What is the capital of France?"}], "max_new_tokens": 64}' \
  http://127.0.0.1:8000/v1/model/generative
```

Welcher der beiden Endpunkte antwortet, hängt vom aktiven Modell ab; der andere antwortet mit `409`. Der Chat-Client von `./demo.sh chat` liegt in [`scripts/demo_chat.py`](scripts/demo_chat.py).

Wer verstehen will, was dabei passiert, geht die Schritte in Abschnitt 4 von Hand durch.

### Einstellungen in `.env`-Dateien

Alle Einstellungen lassen sich als Umgebungsvariablen oder in einer `.env`-Datei setzen (Umgebungsvariablen haben Vorrang). Jede Datei hat eine Vorlage `.env.example`; kopieren Sie sie nach `.env` und entfernen Sie das `#` vor den Zeilen, die Sie ändern wollen. `.env`-Dateien sind in `.gitignore` und werden nie committet.

| Datei | Gilt für | Wird gelesen von |
|---|---|---|
| `.env` (hier im Hauptordner) | die lokale Demo: Modell, Ports, Update-Intervall | `docker compose up` in diesem Ordner |
| `inference/.env` | den Inference Server und seine `inference/compose.yaml` | `inference-server serve` (im Ordner `inference/` oder mit `--env-file`) und `docker compose` in `inference/` |
| `hub/.env` | den Model Hub | `model-hub` im Ordner `hub/` (oder `model-hub --env-file PFAD …`) |

Jeder Dienst behält seine eigene Datei, weil der Model Hub bei uns und der Inference Server beim Kunden läuft: Ihre Geheimnisse (Customer Token, API Key) dürfen nie in derselben Datei stehen. In `hub/.env` stehen ohnehin keine Geheimnisse; Customer Tokens liegen dort nur als Hash in der Tokens-Datei.

**Was muss gesetzt sein?**

- **Pflicht ist nur `INFERENCE_API_KEY`** in `inference/.env`, für den Inference Server direkt (`inference-server serve`) und für `docker compose` im Ordner `inference/`. Mindestens 32 Zeichen, erzeugen mit `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Ohne ihn startet der Server nicht und nennt die fehlende Einstellung. Die Demo im Hauptordner legt ihn selbst an.
- **Alles andere hat Standardwerte.** Im Hauptordner und in `hub/` ist eine `.env` also nur nötig, wenn Sie etwas ändern wollen.
- **`./demo.sh` setzt Modell, Ports und Intervall selbst** und hat damit Vorrang vor der `.env` im Hauptordner. Die Datei gilt nur für ein einfaches `docker compose up`.
- **Ist ein Port belegt,** tragen Sie in die `.env` im Hauptordner andere ein, z. B. `HUB_PORT=8081` und `INFERENCE_PORT=8001`. `./demo.sh` sucht selbst freie Ports.

**Der Customer Token gehört in keine `.env`.** Beim Kunden liegt er in `inference/secrets/hub_token` und kommt als Docker-Secret in den Container; `INFERENCE_HUB_TOKEN_FILE` zeigt auf die Datei. So steht er nicht in `docker inspect` und nicht in den Umgebungsvariablen des Prozesses. Bei uns wird er nur einmal angezeigt (`model-hub token add`) und danach nicht als Klartext aufbewahrt: Der Model Hub braucht nur den Hash.

## 4. Schritt für Schritt: alles lokal ausprobieren

Am Ende laufen Model Hub und Inference Server auf deinem Rechner. Du klassifizierst einen Text, spielst ein Update ohne Ausfall ein und gehst auf die alte Version zurück. Alle Befehle starten im Hauptordner des Repositorys.

### Schritt 1: Repository holen

```bash
git clone https://github.com/farzamtm/onprem-model-delivery.git
cd constrained-mlops
```

### Schritt 2: ein Modell herunterladen

Wir nehmen `facebook/bart-large-mnli` (1,6 GB), ein Modell zur Textklassifikation. Geladen werden nur die sicheren Dateien (safetensors, Konfiguration, Tokenizer) in einer festen Revision:

```bash
uvx --from huggingface_hub hf download facebook/bart-large-mnli \
  --revision d7645e127eaf1aefc7862fd59a17a5aa8558b8ce --local-dir /tmp/bart-large-mnli \
  config.json merges.txt model.safetensors tokenizer.json tokenizer_config.json vocab.json
```

### Schritt 3: das Modell im Model Hub veröffentlichen

```bash
cd hub
uv sync
export MODEL_HUB_STORAGE_DIR=$PWD/data/models MODEL_HUB_TOKENS_FILE=$PWD/data/tokens/tokens.json
export MODEL_HUB_ASSIGNMENTS_FILE=$PWD/data/tokens/assignments.json

uv run model-hub publish /tmp/bart-large-mnli --model bart-large-mnli --version v1
```

Das legt die Model Version `bart-large-mnli` `v1` in `hub/data/models/` an, mit einem Manifest, das Größe und sha256 jeder Datei enthält. Eine veröffentlichte Version lässt sich nicht überschreiben; eine Korrektur wird eine neue Version.

### Schritt 4: einen Customer Token anlegen

Der Inference Server braucht einen Schlüssel, um vom Model Hub zu laden. Der Schlüssel wird **nur einmal** angezeigt; wir schreiben ihn direkt in die Datei, die Docker dem Container als Secret übergibt:

```bash
mkdir -p ../inference/secrets
uv run model-hub token add --customer acme --models '*' 2>/dev/null | tail -1 > ../inference/secrets/hub_token
```

`--models '*'` erlaubt alle Modelle, damit du in Schritt 9 auch das Sprachmodell laden kannst. Beim echten Kunden nennst du nur seine Modelle, z. B. `--models bart-large-mnli`. Der Model Hub speichert nur einen Hash des Schlüssels; `inference/secrets/` ist nicht in git.

### Schritt 5: dem Kunden eine Version zuweisen

Der Inference Server fragt den Model Hub, welche Version er nutzen soll. Ohne Zuweisung startet er nicht.

```bash
uv run model-hub assign --customer acme --model bart-large-mnli --version v1
cd ..
```

### Schritt 6: Model Hub und Inference Server starten

Beide laufen als Docker-Container. Das Profil `local-hub` startet den Model Hub aus `hub/` gleich mit; beim Kunden läuft nur der Inference Server. (Die Schritte 2 bis 6 in einem Befehl, nur mit Docker: `docker compose up -d` im Hauptordner, siehe Abschnitt 3.)

```bash
cd inference
export HUB_UID=$(id -u) HUB_GID=$(id -g)       # der Model Hub liest die Token-Datei als dein Benutzer
export INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export INFERENCE_HUB_URL=http://model-hub:8080 INFERENCE_HUB_ALLOW_HTTP=true   # nur lokal: http statt https
export INFERENCE_UPDATE_INTERVAL_SECONDS=10    # zum Ausprobieren alle 10 s nach Updates fragen (Standard: 300)

docker compose --profile local-hub up -d --build
docker compose logs -f inference               # mit Strg+C beenden, sobald „model ready“ erscheint
```

Beim ersten Start lädt der Server das Modell vom Model Hub (lokal in unseren Läufen 10 bis 40 Sekunden), prüft jede Prüfsumme und lädt es in den Speicher. Im Log steht dann zum Beispiel:

```text
… downloading model=bart-large-mnli/v1 files=6 bytes=1632149330 from http://model-hub:8080
… model=bart-large-mnli/v1 downloaded, every sha256 matches, seconds=4.2
… model ready model=bart-large-mnli/v1 seconds=0.8
```

Prüfen, ob er bereit ist:

```bash
curl http://127.0.0.1:8000/ready
# {"status":"ready","model":"bart-large-mnli","version":"v1",…}
```

`INFERENCE_API_KEY` brauchst du in den nächsten Schritten. Bleib im selben Terminal, oder lass dir den Wert mit `echo $INFERENCE_API_KEY` anzeigen.

### Schritt 7: einen Text klassifizieren

Du gibst Texte und die möglichen Kategorien (Labels) vor; das Modell bewertet, wie gut jede Kategorie passt:

```bash
curl -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
  -d '{"texts": ["Our invoice #4411 is overdue, please pay within 7 days."],
       "labels": ["technology", "finance", "sports"]}' \
  http://127.0.0.1:8000/v1/model/classifier
```

Antwort (gekürzt): die Kategorien nach Wahrscheinlichkeit, und welche Model Version geantwortet hat:

```json
{"model": "bart-large-mnli", "version": "v1",
 "results": [{"labels": [{"label": "finance", "score": 0.91},
                         {"label": "technology", "score": 0.07},
                         {"label": "sports", "score": 0.02}]}]}
```

### Schritt 8: ein Update ohne Ausfall einspielen und zurückgehen

Veröffentliche eine neue Version und weise sie dem Kunden zu. Zum Ausprobieren reichen dieselben Dateien als `v2`:

```bash
cd ../hub
uv run model-hub publish /tmp/bart-large-mnli --model bart-large-mnli --version v2
uv run model-hub assign --customer acme --model bart-large-mnli --version v2
cd ../inference
docker compose logs -f inference
```

Innerhalb von etwa 10 Sekunden bemerkt der Server die neue Zuweisung. Er lädt `v2` neben `v1`, lädt sie in den Speicher und schaltet um. `v1` beantwortet bis dahin weiter alle Anfragen:

```text
… Assigned Version changed model=bart-large-mnli from=v1 to=v2, updating in the background
… model=bart-large-mnli/v2 downloaded, every sha256 matches, seconds=3.9
… switched model=bart-large-mnli from=v1 to=v2 seconds=4.3
```

`curl http://127.0.0.1:8000/ready` zeigt jetzt `"version":"v2"`. **Zurück zur alten Version:** einfach wieder `v1` zuweisen. Sie liegt noch auf dem Volume, wird also nur geladen, nicht heruntergeladen:

```bash
(cd ../hub && uv run model-hub assign --customer acme --model bart-large-mnli --version v1)
```

### Schritt 9 (optional): ein Sprachmodell

Statt zu klassifizieren kann der Inference Server auch Chat-Antworten schreiben. Lade `Qwen/Qwen2.5-0.5B-Instruct` (rund 1 GB), veröffentliche es und weise es zu:

```bash
uvx --from huggingface_hub hf download Qwen/Qwen2.5-0.5B-Instruct \
  --revision 7ae557604adf67be50417f59c2c2f167def9a775 --local-dir /tmp/qwen2.5-0.5b-instruct \
  config.json generation_config.json merges.txt model.safetensors tokenizer.json \
  tokenizer_config.json vocab.json README.md

cd ../hub
uv run model-hub publish /tmp/qwen2.5-0.5b-instruct --model qwen2.5-0.5b-instruct --version v1
uv run model-hub assign --customer acme --model qwen2.5-0.5b-instruct --version v1
cd ../inference
INFERENCE_MODEL_NAME=qwen2.5-0.5b-instruct docker compose --profile local-hub up -d
```

Sobald `/ready` 200 meldet:

```bash
curl -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "Summarise in one sentence: Our invoice #4411 is overdue, please pay within 7 days."}],
       "max_new_tokens": 64}' \
  http://127.0.0.1:8000/v1/model/generative
```

Die Antwort dauert auf der CPU einige Sekunden. Welcher Endpunkt funktioniert, erkennt der Server am Modell selbst: Ein Sprachmodell beantwortet `/v1/model/generative`, ein Klassifikator `/v1/model/classifier`; der jeweils andere antwortet mit `409`. Zurück zum Klassifikator: denselben Befehl ohne `INFERENCE_MODEL_NAME=…` ausführen.

### Schritt 10: aufräumen

```bash
docker compose --profile local-hub down -v     # Container und das Modell-Volume entfernen
(cd ../hub && uv run model-hub token list)     # Schlüssel anzeigen (ohne Geheimnis)
(cd ../hub && uv run model-hub token revoke <id>)
```

Die veröffentlichten Versionen bleiben in `hub/data/models/`. Wenn du sie nicht mehr brauchst, löschst du den Ordner `hub/data/` von Hand.

## 5. Konzept: so liefe es beim Kunden

> **Nicht in Betrieb.** Es gibt keinen produktiven Model Hub und keinen Kunden-Server. Dieser Abschnitt beschreibt, wie die Lösung im Szenario eingesetzt würde. Ausprobiert und gemessen ist nur der lokale Ablauf aus den Abschnitten 3 und 4; die Docker-Images werden bei jedem Release in die GitHub Container Registry gebaut, aber nirgends betrieben.

### Was wir tun würden

1. **Model Hub betreiben**, mit HTTPS auf unserer Subdomain (z. B. `models.example.com`). Das Image wird bei jedem Release veröffentlicht: `ghcr.io/farzamtm/model-hub:<version>`. Einstellungen und Volumes: [hub/README.md](hub/README.md#operating). (Geplant ist der Betrieb auf Azure; siehe [docs/task4-presentation.md](docs/task4-presentation.md), Abschnitt 3.)
2. **Modell veröffentlichen:** `model-hub publish <ordner> --model <name> --version <version>`
3. **Customer Token anlegen**, nur für die Modelle dieses Kunden: `model-hub token add --customer <kunde> --models <name>`. Den Schlüssel sicher an den Kunden übergeben.
4. **Version zuweisen:** `model-hub assign --customer <kunde> --model <name> --version <version>`

### Was auf dem Server des Kunden liefe

Dort liefe nur der Inference Server, als Image `ghcr.io/farzamtm/inference-server:<version>`; die Vorlage ist [inference/compose.yaml](inference/compose.yaml). Statt `build: .` trägt man dort das veröffentlichte Image ein.

```bash
cd inference
mkdir -p secrets && printf '%s' "<Customer Token>" > secrets/hub_token
export INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
INFERENCE_HUB_URL=https://models.example.com docker compose up -d
```

- **Erster Start:** dauert so lange wie der Download, z. B. 12 GB über 50 Mbit/s etwa 32 Minuten. `INFERENCE_START_PERIOD` (Standard `30m`) muss diese Zeit abdecken, sonst meldet Docker den Container als *unhealthy*. Faustregel: Modellgröße ÷ Leitungsgeschwindigkeit, plus Reserve.
- **Neustarts** laden nichts herunter; das Modell liegt auf dem Volume.
- **Updates:** wir weisen eine neue Version zu (`model-hub assign`). Der Server fragt alle 5 Minuten nach und schaltet ohne Ausfall um. **Rollback:** die alte Version wieder zuweisen.
- **Arbeitsspeicher:** beim Umschalten sind kurz zwei Modelle geladen. Das Speicherlimit des Containers muss **doppelt so groß wie das Modell** sein.
- **Feste Version statt automatischer Updates:** `INFERENCE_MODEL_VERSION=v1` setzen. Dann fragt der Server nie nach, und ein Wechsel braucht einen Neustart.
- **Neue Software** (ein neues Image) bedeutet einen kurzen Neustart von wenigen Sekunden; das Modell wird nicht neu geladen.
- **Alle Einstellungen** stehen in [inference/README.md](inference/README.md#settings).

### Was noch fehlt

Für einen echten Betrieb fehlen vor allem drei Dinge (Details und Begründung: [docs/task4-presentation.md](docs/task4-presentation.md), Abschnitt 8):

- **Ein API Key je Anwendung:** Heute teilen alle Anwendungen eines Kunden einen API Key (`INFERENCE_API_KEY`). Ein Leck betrifft alle, und eine einzelne Anwendung lässt sich nicht sperren. Customer Tokens sind schon je Kunde.
- **Rate Limits:** Weder Model Hub noch Inference Server begrenzen die Zahl der Anfragen. Sinnvoll wären Limits je Customer Token bzw. API Key und für fehlgeschlagene Anmeldungen (`429` mit `Retry-After`), ohne je einen gültigen Schlüssel zu sperren.
- **SQLite statt JSON-Dateien:** Customer Tokens und Zuweisungen liegen in JSON-Dateien mit eigener Sperrdatei. Eine SQLite-Datei wäre der nächste Schritt, eine gemeinsame Datenbank wie PostgreSQL erst bei mehreren Instanzen des Model Hub.

## 6. Ein anderes Modell verwenden

Es gibt drei Fälle, vom kleinsten zum größten.

### Fall 1: in der Demo zwischen den beiden vorbereiteten Modellen wechseln

```bash
./demo.sh llm          # Sprachmodell Qwen2.5-0.5B-Instruct  → /v1/model/generative
./demo.sh classifier   # Klassifikator bart-large-mnli         → /v1/model/classifier
```

Der Inference Server startet mit dem anderen Modell neu; beim ersten Mal wird es heruntergeladen. Danach redet `./demo.sh chat` mit diesem Modell (Abschnitt 3).

### Fall 2: gleicher Modellname, neue Version (das normale Update, ohne Ausfall)

Zum Beispiel ein verbessertes oder auf eigenen Daten nachtrainiertes Modell derselben Art.

```bash
cd hub
uv run model-hub publish /pfad/zum/neuen/modellordner --model qwen2.5-0.5b-instruct --version v2
uv run model-hub assign --customer acme --model qwen2.5-0.5b-instruct --version v2
```

- **Umschalten:** Der Inference Server bemerkt die neue Zuweisung bei seiner nächsten Abfrage (Standard alle 5 Minuten), lädt v2 im Hintergrund und schaltet um, während v1 weiter antwortet. `./demo.sh update` macht genau das.
- **Rollback:** v1 wieder zuweisen; v1 liegt noch auf dem Volume und wird nur geladen.
- **Gleiche Art:** Ist die neue Version eine andere Art Modell (Sprachmodell statt Klassifikator), schaltet der Server nicht um, weil die Anwendungen einen anderen Endpunkt aufrufen würden. Das ist Fall 3.

### Fall 3: ein anderes Modell, z. B. ein größeres Sprachmodell oder ein anderer Klassifikator

**Was das Modell erfüllen muss:**

- **Ein Ordner aus `save_pretrained()`** von Hugging Face (`config.json`, Gewichte, Tokenizer).
- **Gewichte als `safetensors`.** Pickle-Dateien (`.bin`, `.pt`, …) lehnt `model-hub publish` ab, denn sie können beim Laden Code ausführen. Erlaubt sind nur `.safetensors`, `.json`, `.txt`, `.model` und `.md`.
- **Eine in `transformers` eingebaute Architektur.** Die `config.json` muss eine Architektur nennen, die mit **`…ForCausalLM`** (Sprachmodell, `/v1/model/generative`) oder **`…ForSequenceClassification`** (Klassifikator, `/v1/model/classifier`) endet. Code, der mit einem Modell geliefert wird, führt der Server nie aus; Modelle, die `trust_remote_code` brauchen, gehen deshalb nicht.
- **Ein Sprachmodell braucht ein Chat-Template und ein Ende-Token** (bei Instruct-Modellen üblich), sonst lädt es nicht.

**Schritte:**

```bash
cd hub
uv run model-hub publish /pfad/zum/modell --model mein-modell --version v1          # 1. veröffentlichen
uv run model-hub token add --customer acme --models mein-modell                     # 2. Customer Token, der das Modell abdeckt
uv run model-hub assign --customer acme --model mein-modell --version v1            # 3. zuweisen
cd ../inference
INFERENCE_MODEL_NAME=mein-modell docker compose up -d                               # 4. Server mit dem Modell neu starten
```

- **Warum ein Neustart:** Anders als in Fall 2 ist das ein bewusster Wechsel. Die Anwendungen rufen danach womöglich einen anderen Endpunkt auf ([ADR 0007](docs/adr/0007-language-model-as-model-version.md)).
- **Speicher und Geschwindigkeit:** Größere Modelle brauchen mehr Arbeitsspeicher, beim Umschalten auf eine neue Version kurz das Doppelte, und für brauchbare Geschwindigkeit meist eine GPU. Der Inference Server läuft heute nur auf der CPU.
- **In die Demo aufnehmen:** In `demo.sh` einen Eintrag in der Tabelle `model_info` ergänzen (Hugging-Face-Repository, feste Revision, Größe, Aufgabe, Dateiliste) und einen Befehl zum Umschalten.

## 7. Benutzung: die Schnittstellen

### Inference Server (beim Kunden, Port 8000)

Alle Aufrufe außer `/health` und `/ready` brauchen den Header `Authorization: Bearer <API Key>`.

| Methode | Pfad | Wofür |
|---|---|---|
| GET | `/health` | läuft der Prozess? |
| GET | `/ready` | ist das Modell geladen? `200` ja, `503` noch nicht; nennt Modell, Version und Aufgabe |
| GET | `/v1/model` | welche Model Version geladen ist, mit Dateien und Größe |
| POST | `/v1/model/classifier` | Texte klassifizieren (Klassifikator), siehe Schritt 7 |
| POST | `/v1/model/generative` | Chat-Antwort schreiben (Sprachmodell), siehe Schritt 9 |

Antworten mit Fehlercode: `401` API Key fehlt oder ist falsch · `409` falscher Endpunkt für dieses Modell · `422` Anfrage außerhalb der Grenzen (z. B. zu viele oder zu lange Texte) · `503` Modell noch nicht geladen oder gerade ausgelastet (mit `Retry-After`: so viele Sekunden später erneut versuchen).

Ausführlich, mit allen Feldern: [inference/README.md](inference/README.md#api) und [inference/docs/openapi.json](inference/docs/openapi.json).

### Model Hub (bei uns, Port 8080)

Alle Aufrufe außer `/health` brauchen den Header `Authorization: Bearer <Customer Token>`. Normalerweise ruft nur der Inference Server diese Schnittstelle auf.

| Methode | Pfad | Wofür |
|---|---|---|
| GET | `/v1/models` | Modelle, die dieser Schlüssel laden darf |
| GET | `/v1/models/{model}/versions` | veröffentlichte Versionen |
| GET | `/v1/models/{model}/assigned` | die Version, die dieser Kunde nutzen soll |
| GET | `/v1/models/{model}/{version}/manifest` | Dateien mit Größe und sha256 |
| GET | `/v1/models/{model}/{version}/files/{pfad}` | eine Datei; abgebrochene Downloads lassen sich fortsetzen |

Ausführlich: [hub/README.md](hub/README.md#api).

### Befehle für uns (`model-hub`, im Ordner `hub/`)

| Befehl | Was er tut |
|---|---|
| `uv run model-hub publish <ordner> --model M --version V` | einen Modellordner als neue Model Version veröffentlichen |
| `uv run model-hub token add --customer C --models M` | Customer Token anlegen (wird einmal angezeigt) |
| `uv run model-hub token list` | Schlüssel auflisten, ohne Geheimnis |
| `uv run model-hub token revoke <id>` | einen Schlüssel sofort sperren |
| `uv run model-hub assign --customer C --model M --version V` | Version zuweisen (Update oder Rollback) |
| `uv run model-hub unassign --customer C --model M` | Zuweisung entfernen |
| `uv run model-hub assignments list` | alle Zuweisungen anzeigen |

Die Befehle lesen `MODEL_HUB_STORAGE_DIR`, `MODEL_HUB_TOKENS_FILE` und `MODEL_HUB_ASSIGNMENTS_FILE` (siehe Schritt 3).

## 8. Häufige Probleme

| Was du siehst | Ursache | Lösung |
|---|---|---|
| Inference Server beendet sich mit Exit-Code 5: „assign one … or set INFERENCE_MODEL_VERSION“ | dem Kunden ist keine Version zugewiesen | `model-hub assign …` (Schritt 5); Docker startet den Container von selbst neu |
| Exit-Code 5 mit `401` vom Model Hub | Customer Token falsch oder gesperrt | neuen Schlüssel anlegen und in `inference/secrets/hub_token` schreiben |
| Model Hub startet nicht: kann die Token-Datei nicht lesen | der Container läuft nicht als Besitzer von `hub/data` | `export HUB_UID=$(id -u) HUB_GID=$(id -g)` vor `docker compose up` |
| Inference Server startet nicht: `INFERENCE_API_KEY` fehlt | API Key nicht gesetzt oder zu kurz | mindestens 32 Zeichen, siehe Schritt 6 |
| Container ist *unhealthy*, während er noch lädt | die Startzeit reicht nicht für den Download | `INFERENCE_START_PERIOD` erhöhen (Abschnitt 5) |
| `port is already allocated` (Schritte von Hand) | Port 8080 oder 8000 belegt | z. B. `HUB_PORT=8081 INFERENCE_PORT=8001` setzen; `./demo.sh up` sucht sich selbst einen freien Port |
| `./demo.sh`: `Port … is taken` | ein fest gesetzter `HUB_PORT` oder `INFERENCE_PORT` ist belegt | einen anderen Port setzen oder die Variable weglassen |
| `curl` liefert `401` | API Key fehlt oder falsch | Header `Authorization: Bearer $INFERENCE_API_KEY` |
| `curl` liefert `409` | Endpunkt passt nicht zum Modell | Klassifikator: `/v1/model/classifier`; Sprachmodell: `/v1/model/generative` |
| `curl` liefert `503` | Modell lädt noch oder ist ausgelastet | `/ready` abwarten bzw. nach `Retry-After` Sekunden erneut versuchen |
| Update kommt nicht an | der Server fragt nur alle `INFERENCE_UPDATE_INTERVAL_SECONDS` | warten (Standard 5 Minuten) und `docker compose logs inference` ansehen |

Die Exit-Codes bedeuten: `1` falsche Einstellungen · `3` Modell konnte nicht geladen werden · `4` Download fehlgeschlagen, ein neuer Versuch lohnt sich · `5` Download fehlgeschlagen, ein Mensch muss etwas ändern. Mehr dazu: [inference/README.md](inference/README.md#docker-task-3).

## 9. Entwicklung und Tests

Beide Dienste sind eigene uv-Projekte. In jedem geänderten Projekt vor einem Commit:

```bash
cd hub        # bzw. cd inference
uv run ruff check . && uv run ruff format --check . && uv run pytest
```

`pytest` schlägt unter 100 % Zeilen- und Zweigabdeckung fehl. Die Tests laufen ohne Netzwerk; der Model Hub wird darin nachgebildet.

End-to-End-Prüfungen mit dem echten Modell in Docker (sie arbeiten in einem Wegwerf-Ordner und lassen `hub/data` unberührt):

```bash
hub/scripts/e2e_task1.sh /tmp/bart-large-mnli                 # Model Hub (Stufe 1)
inference/scripts/e2e_task3.sh /tmp/bart-large-mnli           # Download beim Start (Stufe 3)
inference/scripts/e2e_task35.sh /tmp/bart-large-mnli          # Updates ohne Ausfall (Stufe 3.5)
inference/scripts/e2e_generate.sh /tmp/qwen2.5-0.5b-instruct  # Sprachmodell (Stufe 3.5)
```

Releases, Versionen und Regeln für Pull Requests stehen in [CLAUDE.md](CLAUDE.md) und [ADR 0008](docs/adr/0008-release-level-from-pr-labels.md).

## 10. Projektstruktur und Dokumentation

```
.
├── README.md            diese Anleitung
├── demo.sh              startet alles mit einem Befehl (Abschnitt 3)
├── scripts/demo_chat.py Chat-Client für ./demo.sh chat
├── GLOSSARY.md          die Fachbegriffe
├── hub/                 Model Hub (Stufe 1): Code, Tests, Dockerfile, compose.yaml
├── inference/           Inference Server (Stufen 2, 3, 3.5): Code, Tests, Dockerfile, compose.yaml
├── docs/
│   ├── task1-model-hub.md … task35-zero-downtime-updates.md   je Stufe: was, warum, Nachweis
│   ├── task4-presentation.md / -en.md                          Stufe 4 (Deutsch / Englisch)
│   ├── model-hosting-options.md                                Vergleich der Hosting-Varianten
│   └── adr/                                                    Architektur-Entscheidungen
└── slides/              Folien zur Präsentation (Marp, Anleitung in slides/README.md)
```

| Dokument | Inhalt |
|---|---|
| [docs/task1-model-hub.md](docs/task1-model-hub.md) | Stufe 1: Model Hub |
| [docs/task2-inference-server.md](docs/task2-inference-server.md) | Stufe 2: Inference Server |
| [docs/task3-docker.md](docs/task3-docker.md) | Stufe 3: Docker ohne Modell im Image |
| [docs/task35-zero-downtime-updates.md](docs/task35-zero-downtime-updates.md) | Stufe 3.5: Updates ohne Ausfall, Sprachmodell |
| [docs/task4-presentation.md](docs/task4-presentation.md) | Stufe 4: Zusammenfassung, Varianten, Trade-offs, mehrere Container |
| [hub/README.md](hub/README.md), [inference/README.md](inference/README.md) | alle Einstellungen und Details der beiden Dienste (Englisch) |
