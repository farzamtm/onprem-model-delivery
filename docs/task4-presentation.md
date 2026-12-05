# Stufe 4: Dokumentation und Präsentation

Englische Fassung: [task4-presentation-en.md](task4-presentation-en.md). Beide sagen dasselbe; ändert sich eine, die andere mitziehen.

Dieses Dokument erklärt jede Stufe (1 bis 4): was verlangt war, was gebaut wurde, warum, und wie es nachgewiesen ist. Danach beantwortet es die Fragen aus Stufe 4. Die Folien dazu liegen in [`slides/presentation.md`](../slides/presentation.md) (Marp, Bauanleitung in [`slides/README.md`](../slides/README.md)).

**Rahmen:** Dies ist ein Portfolio-Projekt. Es gibt keinen produktiven Betrieb und keine echten Kunden; alle Zahlen stammen aus lokalen Läufen. Wo von Betrieb, Kunden oder Azure die Rede ist, geht es um das Szenario der Aufgabe.

Fachbegriffe stehen wie im Code und in [`GLOSSARY.md`](../GLOSSARY.md) auf Englisch: **Model Hub**, **Model Version**, **Manifest**, **Assigned Version**, **Customer Token**, **Inference Server**, **API Key**.

## Inhalt

1. [Ausgangslage und Ziel](#1-ausgangslage-und-ziel)
2. [Das Ergebnis auf einen Blick](#2-das-ergebnis-auf-einen-blick)
   - [2.1 Stufe 1: Model Hub](#21-teilaufgabe-1-model-hub--modelle-privat-auf-unserer-domain)
   - [2.2 Stufe 2: Inference Server](#22-teilaufgabe-2-inference-server--text-klassifizieren)
   - [2.3 Stufe 3: Docker](#23-teilaufgabe-3-docker--das-modell-nicht-im-image)
   - [2.4 Stufe 3.5: Updates ohne Downtime, Sprachmodell](#24-teilaufgabe-35-updates-ohne-downtime-und-ein-sprachmodell)
   - [2.5 Stufe 4: Dokumentation und Präsentation](#25-teilaufgabe-4-dokumentation-und-präsentation)
3. [Passt es in unsere Architektur?](#3-passt-es-in-unsere-architektur-fastapi-hugging-face-docker-azure)
4. [Lösungsvarianten im Vergleich](#4-lösungsvarianten-im-vergleich)
5. [Trade-offs im Produktivbetrieb](#5-trade-offs-im-produktivbetrieb)
6. [Mehrere Container auf einem On-Prem-Server](#6-mehrere-container-auf-demselben-on-prem-server)
7. [Weitere Faktoren in der produktiven Umgebung](#7-weitere-faktoren-in-der-produktiven-umgebung)
8. [Wie wir die Ergebnisse verbessern können](#8-wie-wir-die-ergebnisse-künftig-verbessern-können)
9. [Arbeitsweise](#9-arbeitsweise)

## 1. Ausgangslage und Ziel

- Auf dem Server des Kunden läuft ein ML-Modell (500 MB bis 12 GB).
- Die Firewall des Kunden lässt nur die Docker-Registry und **eine einzige Domain** von uns durch.
- **Bisher** steckt das Modell im Docker-Image. Jedes Software-Update überträgt das ganze Modell neu, und der Dienst ist vom Stoppen des alten Containers bis zum geladenen neuen Modell nicht erreichbar.

**Ziel:** a) alles über eine Domain ausliefern, b) bei Updates das bestehende Modell nicht neu senden, damit die Downtime sinkt.

## 2. Das Ergebnis auf einen Blick

```
 bei uns (Azure geplant)                       Server des Kunden
┌────────────────────────────────┐            ┌──────────────────────────────────────┐
│ Model Hub  models.vendor.com   │  HTTPS +   │ Inference Server (Image ohne Modell) │
│ • Customer Token je Kunde      │  Customer  │ 1. Start: Version auf dem Volume?    │
│ • Manifest mit sha256          │  Token     │    nein: laden, sha256 prüfen        │
│ • streamt selbst, nie Redirect │ <───────── │ 2. alle 5 min: welche Version?       │
│ • Assigned Version je Kunde    │  nur aus-  │    neu: im Hintergrund laden,        │
│ • Audit-Log                    │  gehend    │    dann umschalten                   │
└────────────────────────────────┘            │ 3. /v1/model/classifier oder         │
                                              │    /v1/model/generative,             │
                                              │    offline, mit API Key              │
                                              │ Volume /models/<name>/<version>/     │
   ▲ publish / assign                         └──────────────────────────────────────┘
 wir (ML-Team)                                  ▲ Registry: nur noch Software
```

| Stufe | Ergebnis | Nachweis |
|---|---|---|
| 1. Modelle privat hosten | **Model Hub** (`hub/`): FastAPI, Customer Token je Kunde, Manifest mit sha256, Downloads mit Wiederaufnahme, Audit-Log | [task1-model-hub.md](task1-model-hub.md), 37 von 37 End-to-End-Prüfungen |
| 2. Webserver zum Klassifizieren | **Inference Server** (`inference/`): FastAPI, Zero-Shot-Klassifikation mit `bart-large-mnli`, API Key, läuft offline | [task2-inference-server.md](task2-inference-server.md) |
| 3. Docker ohne Modell im Image | Das Image enthält kein Modell. Beim Start lädt der Server die Model Version vom Model Hub auf ein Volume | [task3-docker.md](task3-docker.md), leeres Volume → bereit in 38 s, Neustart in 5 s |
| 3.5 Sprachmodell, Updates ohne Downtime | Model Hub legt die **Assigned Version** je Kunde fest; der Server lädt sie im Hintergrund und schaltet ohne Ausfall um. Qwen2.5-0.5B-Instruct über `/v1/model/generative` | [task35-zero-downtime-updates.md](task35-zero-downtime-updates.md), 0 fehlgeschlagene Anfragen beim Umschalten |

**Was sich für ein Update ändert** (gemessen mit dem 1,6-GB-Modell, Docker auf einem MacBook, lokales Netz; Model Hub und Inference Server auf demselben Rechner):

| | Vorher (Modell im Image) | Jetzt |
|---|---|---|
| **Neue Model Version** | neues Image mit Modell, Neustart, Downtime bis das Modell geladen ist | `model-hub assign`; der Server lädt im Hintergrund und schaltet um: **0 fehlgeschlagene Anfragen**. Von der Zuweisung bis zur Umschaltung 7–10 s in zwei Messläufen, mit einer Abfrage alle 3 s. Standard ist alle 5 min, dann kommen bis zu 5 min Wartezeit dazu |
| **Rollback** | altes Image erneut ziehen und neu starten | alte Version erneut zuweisen; sie liegt noch auf dem Volume: **1 s** im Test, kein Download (plus Wartezeit bis zur nächsten Abfrage) |
| **Neue Software** | Image samt Modell übertragen, Neustart | Image **ohne** Modell, Neustart: **5 s** bis bereit, das Modell wird nicht neu geladen |

### 2.1 Stufe 1: Model Hub – Modelle privat auf unserer Domain

**Ziel:** Modelle (z. B. lokal mit Hugging Face entwickelt) privat auf einer eigenen (Sub-)Domain hosten und den Zugriff schützen.

**Lösung:** Der Model Hub (`hub/`) ist ein kleiner FastAPI-Dienst. Wir veröffentlichen ein Modell mit `model-hub publish` als feste **Model Version** (z. B. `bart-large-mnli` `v1`); dabei entsteht ein **Manifest** mit Größe und sha256 jeder Datei. Mit `model-hub token add` bekommt jeder Kunde einen **Customer Token** für bestimmte Modelle. Ein Client holt zuerst das Manifest, dann jede Datei.

```
Server des Kunden ──HTTPS + Customer Token──► Model Hub
                                                1. Token gültig und für dieses Modell erlaubt?
                                                2. Manifest senden (jede Datei mit sha256)
                                                3. Dateien selbst streamen, nie umleiten
                                                4. Download ins Audit-Log schreiben
```

**Warum so:**
- **Eine Domain:** Der Hub streamt jede Datei selbst; eine Umleitung auf Blob Storage wäre eine zweite Domain, die die Firewall blockiert.
- **Customer Tokens** werden nur als Hash gespeichert, in konstanter Zeit verglichen und sind je Kunde einzeln sperrbar.
- **Veröffentlichte Versionen** lassen sich nicht überschreiben; eine Korrektur ist eine neue Version.
- **Nur sichere Dateitypen** (`.safetensors`, `.json`, `.txt`, `.model`, `.md`); Pickle-Dateien können beim Laden Code ausführen.
- **Wiederaufnahme** abgebrochener Downloads per HTTP Range; jeder Download steht mit Ergebnis (`finished`, `aborted`, `failed`) im Audit-Log.

**Nachweis:** `hub/scripts/e2e_task1.sh`, 37 von 37 Prüfungen: ohne oder mit falschem Token 401, Token für ein anderes Modell 403, `../`-Trick 404, alle sha256 stimmen, Download nach 500 MB abgebrochen und mit 206 fortgesetzt, gesperrter Token bei laufendem Hub sofort 401. Image 233 MB, ohne root, schreibgeschützt.

**Grenzen:** Dateien liegen heute in einem lokalen Ordner, Customer Tokens in einer JSON-Datei (Azure: Abschnitt 3). Details: [task1-model-hub.md](task1-model-hub.md), [ADR 0001](adr/0001-own-model-hub-on-subdomain.md).

### 2.2 Stufe 2: Inference Server – Text klassifizieren

**Ziel:** ein kurzer Python-Webserver, der Daten annimmt, mit dem Modell klassifiziert und das Ergebnis zurückgibt.

**Lösung:** Der Inference Server (`inference/`) ist ein FastAPI-Dienst auf dem Server des Kunden. Er lädt eine Model Version aus einem lokalen Ordner und klassifiziert mit `facebook/bart-large-mnli` per Zero-Shot: Der Aufrufer gibt die Labels selbst vor, ein Modell passt also zu jeder Einteilung.

```
POST /v1/model/classifier   (mit API Key)
{"texts": ["Our invoice #4411 is overdue, please pay within 7 days."],
 "labels": ["technology", "finance", "sports"]}

→ {"model": "bart-large-mnli", "version": "v1",
   "results": [{"labels": [{"label": "finance", "score": 0.91}, …]}]}
```

**Warum so:**
- **Offline:** lädt nur aus dem lokalen Ordner, nur safetensors, nie mit `trust_remote_code`.
- **Startet nur mit vollständigem Modell:** Manifest gültig, jede Datei vorhanden und mit richtiger Größe.
- **`/health` und `/ready` getrennt:** `/health` antwortet sofort, `/ready` erst, wenn das Modell geladen ist. Docker (Stufe 3) und Updates (3.5) bauen darauf auf.
- **API Key Pflicht** (mindestens 32 Zeichen, Vergleich in konstanter Zeit); Kundentexte werden nie geloggt.
- **Grenzen je Anfrage** (sonst 422); eine Anfrage nach der anderen, bei Überlast 503 mit `Retry-After`.

**Nachweis:** „graphics card … 4K games“ → technology 0,985; „invoice … overdue“ → finance 0,910; ohne oder mit falschem Key 401; Modell in 0,3 s geladen; 0,23 s pro Text mit 3 Labels (der erste Aufruf braucht 3 s zum Aufwärmen).

**Grenzen:** CPU, eine Anfrage gleichzeitig pro Container; frei wählbare Labels kosten Rechenzeit (eine Berechnung je Label). Details: [task2-inference-server.md](task2-inference-server.md), [ADR 0002](adr/0002-zero-shot-classification-api.md).

### 2.3 Stufe 3: Docker – das Modell nicht im Image

**Ziel:** den Webserver so dockerisieren, dass das Modell nicht im Container mitgeliefert wird. Beim Start prüft er, ob das Modell schon da ist; falls nicht, lädt er es vom Model Hub.

**Lösung:** Das Image enthält nur Code und Bibliotheken. Beim Start (`inference-server serve --fetch`) sucht der Server die Model Version auf dem Volume `models`. Fehlt sie, lädt er sie vom Model Hub, prüft jede sha256 und setzt sie in einem Schritt ein.

```
Container startet
 ├─ /models/bart-large-mnli/v1 vollständig? ── ja ──► Modell laden, bereit (5 s)
 └─ nein ─► Sperrdatei (andere Container warten)
          ─► Manifest holen und prüfen
          ─► Dateien in einen versteckten Teilordner laden, jede sha256 prüfen
          ─► Teilordner in einem Schritt umbenennen ─► Modell laden, bereit (38 s bei 1,6 GB)
```

**Warum so:**
- **Ein Image, ein Befehl** für den Kunden; kein zweiter Container ([ADR 0004](adr/0004-download-in-container-only-from-model-hub.md)).
- **Nie ein halbes Modell:** Der Modellordner entsteht erst, wenn jede Datei stimmt.
- **Abbrüche:** Wiederaufnahme per HTTP Range, 5 Versuche mit wachsender Wartezeit, dann Exit-Code 4; Docker startet neu und der Download macht weiter.
- **Fehler, die einen Menschen brauchen** (falscher Customer Token, unbekannte Version), enden mit Exit-Code 5. Eine Datei, deren sha256 zweimal nicht stimmt, wird nicht bei jedem Neustart neu geladen.
- **Nur zum Model Hub:** keine Umleitungen, nur https; der Customer Token ist ein Docker-Secret und steht nie im Log.
- **Gehärteter Container:** ohne root, schreibgeschützt, ohne Capabilities.

**Nachweis:** `inference/scripts/e2e_task3.sh`: 0 Modelldateien im Image (1,64 GB); leeres Volume → bereit in 38 s; Neustart in 5 s ohne Download; `docker stop` mitten im Download in 0,7 s, danach Fortsetzung ab dem letzten Byte; falscher Token und manipulierte Datei werden abgelehnt (Exit-Code 5).

**Grenzen:** Mit fest eingestellter Version (`INFERENCE_MODEL_VERSION`) braucht ein Modell-Update weiter einen Neustart; das löst Stufe 3.5. Details: [task3-docker.md](task3-docker.md).

### 2.4 Stufe 3.5: Updates ohne Downtime und ein Sprachmodell

**Ziel:** zu einem interessanteren Modell wechseln, z. B. einem Sprachmodell, und Updates ohne Downtime: Die alte Version läuft weiter, während die neue im Hintergrund lädt.

**Lösung, Updates:** Auf dem Model Hub legen wir je Kunde die **Assigned Version** fest (`model-hub assign --customer acme --model bart-large-mnli --version v2`). Der Inference Server fragt alle 5 min nach. Ändert sich die Antwort, lädt er die neue Version neben die laufende, lädt sie in einem Hintergrund-Thread in den Speicher und schaltet dann in einem Schritt um.

```
model-hub assign v2 ──► Model Hub
                          ◄── alle 5 min: GET …/assigned ── Inference Server
                          ──► „v2“ ≠ v1:  v2 herunterladen und prüfen  ┐ v1 beantwortet
                                          v2 in den Speicher laden    ┤ weiter alle
                                          umschalten                  ┘ Anfragen
                                          ältere Versionen außer v1 löschen
```

**Warum so:**
- **Ein Container** wie in Stufe 3, kein Proxy; `/ready` bleibt durchgehend 200 ([ADR 0006](adr/0006-inference-server-switches-model-versions-in-process.md)).
- **Der Server fragt,** weil die Firewall nur ausgehende Verbindungen erlaubt; der Customer Token reicht dafür ([ADR 0005](adr/0005-model-hub-assigns-model-versions.md)).
- **Eine Anfrage bleibt bei ihrer Version:** Sie wird mit der Version beantwortet, mit der sie begonnen hat, und die Antwort nennt diese Version.
- **Rollback ohne Download:** Die vorige Version bleibt auf dem Volume; sie erneut zuzuweisen lädt sie nur.
- **Fehler bleiben harmlos:** Ist der Hub nicht erreichbar oder schlägt der Download oder das Laden fehl, läuft die alte Version weiter.
- **Wer nicht automatisch aktualisieren will,** stellt `INFERENCE_MODEL_VERSION` fest ein.

**Lösung, Sprachmodell:** Qwen2.5-0.5B-Instruct (Apache-2.0, 988 MB safetensors) ist eine Model Version wie jede andere; am Model Hub und am Manifest ändert sich nichts. Die `config.json` des Modells entscheidet: Ein Sprachmodell bekommt `POST /v1/model/generative` (Chat-Nachrichten hinein, Antwort heraus), ein Klassifikator `/v1/model/classifier`; der jeweils andere Endpunkt antwortet 409. Dieselbe Anfrage gibt standardmäßig dieselbe Antwort ([ADR 0007](adr/0007-language-model-as-model-version.md)).

**Nachweis:** `inference/scripts/e2e_task35.sh` unter Dauerlast: Umschalten v1 → v2 mit 0 fehlgeschlagenen Anfragen; Rollback in 1 s ohne Download; Neustart ohne Netz; eine kaputte v4 wird nicht übernommen, v3 läuft weiter, kein Neustart des Containers. `inference/scripts/e2e_generate.sh`: Antwort „Please pay our invoice #4411 by the end of the next business day.“, 4–5 s auf CPU, Umschalten unter Last ohne Fehler, keine Texte im Log.

**Grenzen:** Beim Umschalten kurz doppelter Speicher; neue Software bleibt ein kurzer Neustart; Sprachmodell auf CPU langsam (Abschnitt 5). Details: [task35-zero-downtime-updates.md](task35-zero-downtime-updates.md).

### 2.5 Stufe 4: Dokumentation und Präsentation

**Ziel:** die Arbeit dokumentieren und präsentieren; zeigen, dass sie in unsere Architektur passt (FastAPI, Hugging Face, Docker, Azure); Trade-offs und Verbesserungen erläutern; Lösungsvarianten vergleichen; erklären, was bei mehreren Containern auf einem On-Prem-Server zu beachten ist.

**Lösung:** dieses Dokument (Deutsch), die [englische Fassung](task4-presentation-en.md) und die [Folien](../slides/presentation.md). Die Fragen beantworten:

| Frage | Abschnitt |
|---|---|
| Passt es in unsere Architektur? | [3](#3-passt-es-in-unsere-architektur-fastapi-hugging-face-docker-azure) |
| Lösungsvarianten und ihre Vorteile | [4](#4-lösungsvarianten-im-vergleich) |
| Trade-offs im Produktivbetrieb | [5](#5-trade-offs-im-produktivbetrieb) |
| Mehrere Container auf einem Server | [6](#6-mehrere-container-auf-demselben-on-prem-server) |
| Weitere Faktoren in der produktiven Umgebung | [7](#7-weitere-faktoren-in-der-produktiven-umgebung) |
| Ergebnisse künftig verbessern | [8](#8-wie-wir-die-ergebnisse-künftig-verbessern-können) |

## 3. Passt es in unsere Architektur? (FastAPI, Hugging Face, Docker, Azure)

| Baustein | Wie die Lösung ihn nutzt | Stand |
|---|---|---|
| **FastAPI** | Model Hub und Inference Server sind FastAPI-Dienste mit OpenAPI-Beschreibung (`hub/docs/openapi.json`, `inference/docs/openapi.json`, ein Test prüft, dass sie aktuell sind). | fertig |
| **Hugging Face** | Modelle sind normale `save_pretrained()`-Ordner und werden mit `transformers` geladen, nur aus dem lokalen Ordner (`local_files_only`, `HF_HUB_OFFLINE`), nur aus `safetensors`, nie mit `trust_remote_code`. Ein Modell, das ein Team lokal mit Hugging Face entwickelt, wird ohne Umbau veröffentlicht: `model-hub publish <ordner> --model … --version …`. | fertig |
| **Docker** | Je ein schlankes Image für Model Hub (233 MB) und Inference Server (1,64 GB, fast nur CPU-torch). Läuft ohne root, mit schreibgeschütztem Dateisystem und ohne Capabilities. Modelle liegen auf einem Volume, der Customer Token ist ein Docker-Secret. Images werden bei jedem Release nach `ghcr.io` veröffentlicht. | fertig |
| **Azure** | Der Model Hub speichert hinter einer Schnittstelle (`storage.py`), heute in einem lokalen Ordner. Geplant: Azure Blob Storage (privat), Betrieb in Azure Container Apps mit HTTPS auf unserer Subdomain, Images in Azure Container Registry. Der Model Hub streamt aus Blob Storage, statt dorthin umzuleiten, damit die Kunden nur unsere eine Domain sehen. | **nächster Schritt** |

**Stand:** Der Azure-Teil ist entworfen, aber nicht gebaut. Die Lösung ließ sich vollständig lokal nachweisen, und die Schnittstelle für den Speicher ist so geschnitten, dass Azure Blob an einer Stelle hinzukommt.

Für den Betrieb auf Azure fehlt außer dem Blob-Speicher noch:

| Thema | Heute | Auf Azure nötig |
|---|---|---|
| **Customer Tokens und Assigned Versions** | JSON-Dateien neben den Modellen, Schreibzugriffe über eine lokale Sperrdatei (`fcntl`, `hub/src/model_hub/jsonstore.py`). Das funktioniert nur, wenn **eine** Instanz des Model Hub auf die Dateien zugreift. | Eine Datenbank (z. B. Azure Table Storage oder PostgreSQL) oder bewusst nur eine Instanz. Erst dann kann Container Apps mehrere Instanzen starten. |
| **Secrets** | Umgebungsvariablen und Dateien. | Azure Key Vault; Zugriff auf Blob Storage über Managed Identity statt Schlüssel. |
| **HTTPS auf unserer Subdomain** | lokal http. | Eigene Domain in Container Apps mit verwaltetem Zertifikat. |
| **Rate Limits** | keine: weder Model Hub noch Inference Server begrenzen Anfragen (Abschnitt 8). | Limits je Customer Token und für fehlgeschlagene Anmeldungen, bei mehreren Instanzen mit gemeinsamem Zähler (z. B. Azure Cache for Redis) oder am Eingang (Front Door/WAF). |
| **Kosten für ausgehenden Verkehr** | – | Jeder Download läuft durch den Model Hub: 12 GB × Anzahl Kunden × Anzahl Versionen. Ausgehender Verkehr aus Azure kostet pro GB; das gehört in die Kalkulation. |

## 4. Lösungsvarianten im Vergleich

Das Problem hat drei Stellen, an denen man sich entscheiden muss. Für jede gab es mehrere brauchbare Wege.

### 4.1 Wo liegen die Modelle? (Stufe 1, [ADR 0001](adr/0001-own-model-hub-on-subdomain.md))

| Variante | Vorteile | Nachteile |
|---|---|---|
| **A. Eigener Model Hub + privater Blob Storage** ✅ | Eine Domain, Customer Token je Kunde einzeln sperrbar, Audit-Log, volle Kontrolle über Versionen. Nur Bausteine aus unserem Stack. | Ein Dienst mehr zu betreiben; alle Downloads laufen durch den Hub (Bandbreite). |
| **B. Blob Storage mit SAS-Links** | Fast kein Code, billig, skaliert. | SAS-Links zeigen auf `*.blob.core.windows.net` (zweite Domain). Ein Link lässt sich nicht einzeln sperren. Kein Download-Log je Kunde. |
| **C. Hugging-Face-kompatibler Hub** | `from_pretrained()` funktioniert unverändert. | Wir bauen interne Hugging-Face-APIs nach, die sich ohne Ankündigung ändern können. Mehr Aufwand. |
| **D. Modell als OCI-Artefakt in der Docker-Registry (ORAS)** | Braucht **gar keine** zusätzliche Domain; Versionen und Layer kommen von der Registry. | Die Registry des Kunden muss OCI-Artefakte können; Zugriff nur so fein wie die Registry-Konten; zusätzliches Werkzeug. Die Aufgabe verlangt eine (Sub-)Domain. |
| **E. Privates Repository auf huggingface.co** | Kein Aufwand. | Zweite Domain, das Modell verlässt unsere Infrastruktur. |

Nur A erfüllt alle Anforderungen. **D ist die spannendste Alternative**, falls die Registry des Kunden ohnehin offen ist und uns keine eigene Domain zusteht. Vollständiger Vergleich: [model-hosting-options.md](model-hosting-options.md).

### 4.2 Wie kommt das Modell in den Container? (Stufe 3, [ADR 0004](adr/0004-download-in-container-only-from-model-hub.md))

| Variante | Vorteile | Nachteile |
|---|---|---|
| Modell im Image (bisher) | Ein Artefakt, startet sofort. | Jedes Update überträgt das Modell; Images bis 13 GB. |
| **Download im Server-Container vor dem Start** ✅ | Ein Image, ein Befehl für den Kunden. Bricht der Download ab, startet Docker neu und der Download macht weiter. | Das Serving-Image enthält einen HTTP-Client (nur für den Model Hub). |
| Init-Container lädt, dann startet der Server | Kein Netzwerk-Code im Serving-Image. | Zwei Images und eine Startreihenfolge zu pflegen. Auf Kubernetes die bessere Wahl. |
| Modell per Hand auf den Server kopieren | Kein Netz nötig. | Fehleranfällig, kein sha256-Nachweis, jemand braucht Zugang zum Server. |

### 4.3 Wie wird ohne Downtime aktualisiert? (Stufe 3.5, [ADR 0005](adr/0005-model-hub-assigns-model-versions.md), [ADR 0006](adr/0006-inference-server-switches-model-versions-in-process.md))

| Variante | Vorteile | Nachteile |
|---|---|---|
| **Im laufenden Prozess umschalten** ✅ | Ein Container wie bisher, kein Proxy. `/ready` bleibt durchgehend 200, keine Anfrage geht verloren. Rollback ohne Download. | Während des Umschaltens zwei Modelle im Speicher. Nur Model Versions, nicht neue Software, wechseln ohne Downtime. |
| Blue-Green: zweiter Container + Reverse Proxy | Wechselt auch Software ohne Downtime; Modelle in getrennten Prozessen. | Kunde betreibt Proxy und Koordinator. Auf Kubernetes der natürliche Weg (Rolling Update mit Readiness Probe). |
| Im Hintergrund laden, dann Container neu starten | Einfach, nie zwei Modelle im Speicher. | Der Neustart ist Downtime: 5–7 s bei 1,6 GB (gemessen), bei 12 GB geschätzt Minuten. |

**Wer entscheidet, welche Version läuft?** Der Model Hub sagt es, der Server fragt (Polling). Die Firewall lässt nur ausgehende Verbindungen zu, ein Push zum Kunden ist unmöglich. Der Customer Token reicht zum Fragen, es braucht kein neues Secret und keinen offenen Port beim Kunden.

## 5. Trade-offs im Produktivbetrieb

| Trade-off | Was es bedeutet | Wie wir damit umgehen |
|---|---|---|
| **Der Model Hub ist ein eigener Dienst** | Wir betreiben, überwachen und patchen ihn. Fällt er aus, kann niemand neu herunterladen. | Laufende Inference Server sind nicht betroffen: sie beantworten Anfragen weiter mit dem Modell auf ihrem Volume, und Neustarts brauchen den Model Hub nicht. Updates warten bis zur nächsten Abfrage. |
| **Bandbreite durch den Hub** | Jedes Byte läuft durch unseren Dienst; 12 GB × viele Kunden belasten ihn. | Downloads sind wiederaufnehmbar und laufen pro Version nur einmal. Bei Wachstum: Azure Front Door **auf derselben Domain** vor den Hub. |
| **Doppelter Speicher beim Umschalten** | Beide Modelle sind kurz geladen: ein 12-GB-Modell braucht etwa 24 GB. | Speicher dafür einplanen. Wird der Prozess wegen Speichermangel (OOM) beendet, startet er auf der alten Version; eine Markierungsdatei verhindert eine Neustart-Schleife. |
| **Erster Start dauert so lange wie der Download** | 12 GB über 50 Mbit/s ≈ 32 min, in der Zeit gibt es keinen Dienst. | Einmalig, danach liegt das Modell auf dem Volume. `INFERENCE_START_PERIOD` je Standort setzen, damit Docker den Container nicht als *unhealthy* markiert. |
| **Neue Software ist weiter ein Neustart** | Nur Model Versions wechseln ohne Downtime. | Der Neustart ist kurz (5–7 s), weil das Modell schon auf dem Volume liegt. Ohne jede Downtime nur mit zwei Containern (Blue-Green, siehe 4.3). |
| **Automatisches Update ist ein Risiko** | Eine falsche Zuweisung erreicht alle Server des Kunden beim nächsten Abruf. | Rollback: alte Version zuweisen, wirksam mit der nächsten Abfrage (Standard alle 5 min), ohne Download. Ein kürzeres Intervall macht Updates und Rollbacks schneller, kostet aber mehr Abfragen. Kunden, die selbst entscheiden wollen, pinnen `INFERENCE_MODEL_VERSION`. Vor `assign` misst `inference-server evaluate` einen Klassifikator an einem Testdatensatz und schlägt fehl, wenn er schlechter ist als die laufende Version. Später: Canary (erst ein Server). |
| **CPU-Inferenz** | Eine Anfrage nach der anderen pro Container. Klassifikation: 0,23 s pro Text direkt auf dem MacBook, etwa 1 s pro Anfrage in Docker (3 Labels). Sprachmodell: 4–5 s für 20 Tokens in Docker. | Grenzen je Anfrage; bei Last 503 mit `Retry-After`. Mehr Durchsatz: mehrere Container oder GPU (Abschnitt 8). |
| **Einfache Datenhaltung** | Customer Tokens und Assigned Versions liegen als JSON-Dateien beim Model Hub, mit lokaler Sperrdatei. | Reicht für eine Handvoll Kunden und **eine** Instanz des Model Hub. Für mehrere Instanzen oder mehr Kunden in eine Datenbank (Abschnitt 3). |
| **Sicherheit statt Bequemlichkeit** | Nur `safetensors`, kein `trust_remote_code`, keine Redirects, nur https. Manche Modelle lassen sich so nicht ausliefern. | Bewusst: ein Pickle-Modell kann beim Laden Code ausführen. Erweiterung nur um Formate, die keinen Code ausführen können. |
| **Manifest-Regeln doppelt** | Model Hub und Inference Server prüfen dieselben Regeln mit je eigenem Code. | Ein Drift-Test schlägt fehl, sobald sie auseinanderlaufen. |

## 6. Mehrere Container auf demselben On-Prem-Server

Typische Fälle: mehrere Modelle (Klassifikator **und** Sprachmodell), mehrere Kopien desselben Modells für mehr Durchsatz, oder unsere Container neben Diensten anderer Lieferanten.

| Faktor | Was passiert ohne Planung | Was die Lösung schon tut | Was wir zusätzlich einstellen sollten |
|---|---|---|---|
| **CPU** | torch nutzt in jedem Container **alle** Kerne. Drei Container auf 16 Kernen streiten um dieselben Kerne und werden zusammen langsamer als einer. | Eine Anfrage nach der anderen pro Container. | Je Container `cpus:` (bzw. `cpuset`) in compose und passend `OMP_NUM_THREADS`, z. B. 3 Container × 5 Threads auf 16 Kernen. Heute steht in `compose.yaml` keine Grenze. |
| **Arbeitsspeicher** | Jeder Container lädt sein eigenes Modell. Beim Umschalten braucht jeder kurz das Doppelte. Schalten alle gleichzeitig um, wird der Speicher knapp und der Kernel beendet Prozesse. | Nach einem Abbruch wegen Speichermangel (OOM) startet der Server auf der alten Version, ohne Schleife. | `mem_limit` je Container = 2 × Modell + Reserve. Summe der **Spitzen** muss passen, nicht nur der Normalbetrieb. Umschalten gestaffelt (Abfrageintervall je Container verschieden oder später zufällige Verzögerung). |
| **Gemeinsames Volume** | Zwei Container laden dieselben 12 GB zweimal; einer löscht eine Version, die der andere braucht. | Eine Sperrdatei: es lädt nur einer, der andere wartet und nutzt das Ergebnis. Gelöscht werden nur Ordner mit gültigem Manifest. | Pinnen Container verschiedene Versionen auf einem Volume: `INFERENCE_DELETE_OLD_VERSIONS=false`. |
| **Festplatte** | Bis zu drei Versionen je Modell (vorige, aktuelle, neue im Download). | Platz wird vor dem Download geprüft („brauche X GB, Y GB frei“). | Platz für 3 × die größten Modelle einplanen, plus Docker-Images und Logs. |
| **Ports und Lastverteilung** | Mehrere Kopien brauchen verschiedene Ports, und die Anwendungen des Kunden müssen sie verteilt ansprechen. | Jeder Container lauscht auf `127.0.0.1:<port>`. | Bei mehreren Kopien eines Modells einen Reverse Proxy (nginx, Traefik) mit Healthcheck auf `/ready` davor; er leitet 503 an die nächste Kopie weiter. |
| **GPU** (falls vorhanden) | Container teilen sich eine GPU ohne Absprache; ein großes Modell blockiert den Speicher. | – (heute CPU-Image) | GPUs je Container zuweisen (`device_ids`), bei A100/H100 MIG-Partitionen; ein eigenes GPU-Image. |
| **Netz zum Model Hub** | Jeder Container fragt alle 5 min; parallele Downloads teilen die Leitung des Kunden. | Je Volume nur ein Download; eine Abfrage ist eine kleine Anfrage. | Kein Handlungsbedarf bei wenigen Containern. |
| **Secrets** | Ein gemeinsamer API Key für alle Anwendungen; ein Leck betrifft alle. | API Key je Inference Server; Customer Token als Docker-Secret, nie im Log. | Je Anwendung einen eigenen Inference Server oder API Key. Customer Token je Server, damit ein Server einzeln sperrbar ist. |
| **Logs und Überwachung** | Logs mehrerer Container sind schwer auseinanderzuhalten; volle Platte durch Logs. | Einheitliches Format mit UTC-Zeit, Request-ID und Model Version, nie Kundentexte. | Log-Rotation (`max-size`, `max-file`), zentraler Sammler; Healthcheck je Container. |
| **Isolation** | Ein abstürzender oder speicherhungriger Container beeinflusst die anderen. | Container laufen ohne root, schreibgeschützt, ohne Capabilities. | Grenzen wie oben; bei Bedarf eigene Docker-Netzwerke je Dienst. |

**Faustregel:** Zuerst Speicher planen (Summe der Spitzen beim Umschalten), dann CPU-Kerne fest aufteilen, dann erst Kopien für Durchsatz hinzufügen. Auf einem großen Server mit vielen Containern lohnt sich ein kleines Orchestrierungswerkzeug (z. B. k3s): Ressourcen, Rolling Updates und Lastverteilung sind dort eingebaut.

## 7. Weitere Faktoren in der produktiven Umgebung

- **Überwachung:** `/ready` meldet Model Version und Aufgabe. Fehlt noch: Metriken (Anfragen, Latenz, 503-Quote, Umschaltungen) z. B. über Prometheus, und eine Meldung an uns, welche Version jeder Kunde wirklich bedient. Das Audit-Log des Model Hub zeigt heute schon, welcher Customer Token zuletzt nachgefragt hat und welche Version er genannt bekam; mit einem Customer Token je Server ist das ein Server.
- **Sicherheit und Lieferkette:** Jede Datei mit sha256 geprüft, Abhängigkeiten mit `pip-audit`, Images mit Trivy gescannt, GitHub Actions auf Commit-SHAs gepinnt. Nächster Schritt: Manifest **signieren** (z. B. Sigstore/cosign), damit auch ein kompromittierter Hub kein fremdes Modell ausliefern kann; Base-Images per Digest pinnen.
- **Datenschutz:** Kundentexte und Antworten des Sprachmodells werden nie geloggt, nur Anzahlen und Zeiten. Das Modell läuft vollständig beim Kunden, die Daten verlassen seinen Server nicht.
- **Lizenzen:** laut Model Card stehen [`facebook/bart-large-mnli`](https://huggingface.co/facebook/bart-large-mnli) unter MIT und [`Qwen/Qwen2.5-0.5B-Instruct`](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct) unter Apache-2.0; beide sind kommerziell nutzbar. Bei jedem neuen Modell vor `publish` prüfen.
- **Proxy beim Kunden:** wird über `HTTPS_PROXY` unterstützt. TLS-Inspektion beim Kunden braucht dessen CA im Container.
- **Wiederherstellung:** Model Versions ändern sich nie, ein verlorenes Volume wird einfach neu geladen. Auf unserer Seite sind Blob Storage (mit Soft Delete) und die Token-Datei zu sichern.
- **Release-Prozess:** Ein Label an jedem PR legt die Version von Model Hub und Inference Server fest; das Mergen erstellt Release, Changelog und Image ([ADR 0008](adr/0008-release-level-from-pr-labels.md)). Model Versions sind davon getrennt und unveränderlich.

## 8. Wie wir die Ergebnisse künftig verbessern können

**Qualität des Modells**

- **Eigene Daten statt Zero-Shot:** Ein auf Kundendaten feinjustierter Klassifikator mit festen Labels ist genauer und schneller als Zero-Shot (eine Berechnung pro Text statt einer pro Label). Ausgeliefert wird er als neue Model Version, ohne Änderung an der Pipeline.
- **Evaluationsdatensatz vor jedem `assign` (gebaut, für Klassifikatoren):** `inference-server evaluate` lässt die neue und die laufende Model Version über denselben Datensatz laufen (`inference/eval/classifier-sample.jsonl`, 40 ausgedachte Texte, 8 je Label) und endet mit Exit-Code 6, wenn die neue weniger richtig hat oder unter `--min-accuracy` liegt. `bart-large-mnli`: 38 von 40 richtig (0,95). Für einen echten Kunden ersetzen ein paar Hundert von Menschen gelabelte Kundentexte den Beispielsatz. `model-hub assign` prüft selbst nichts; wer zuweist, ruft vorher `evaluate` auf ([ADR 0009](adr/0009-evaluate-before-assign-on-our-side.md)). Für Sprachmodelle gibt es noch keinen Maßstab.
- **Größeres Sprachmodell:** Die Pipeline ist für 12 GB gebaut. Ein Qwen2.5-7B oder ein Llama-ähnliches Modell nutzt denselben Code, braucht aber eine GPU für brauchbare Geschwindigkeit.
- **Rückmeldung aus dem Betrieb:** Kunden markieren falsche Ergebnisse; daraus entstehen neue Trainings- und Testdaten (ohne Texte in unseren Logs, nur über einen ausdrücklichen Kanal).

**Geschwindigkeit und Kosten**

- **GPU-Image** für Kunden mit GPU; für Sprachmodelle ein spezialisierter Server (vLLM, TGI) mit Batching und Streaming, wenn der Durchsatz zählt ([ADR 0007](adr/0007-language-model-as-model-version.md)).
- **Quantisierung / ONNX:** kleinere Modelle (int8) und ein kleineres Image ohne volles torch. Weniger Speicher, schneller auf CPU, meist mit geringem Qualitätsverlust; mit dem Evaluationsdatensatz messen.
- **Streaming-Antworten** (Server-Sent Events) für lange Antworten des Sprachmodells.

**Pipeline**

- Azure Blob Storage und Container Apps (Abschnitt 3), Azure Front Door auf derselben Domain für Bandbreite.
- **Gestaffelte Rollouts:** erst ein Server oder ein Kunde, dann alle; automatisch zurück, wenn die Fehlerquote steigt.
- **Delta-Updates (noch nicht gebaut):** Heute lädt jede neue Model Version alle Dateien. Das Manifest kennt die sha256 jeder Datei; ändert sich nur der Tokenizer, müsste nur er übertragen werden.
- **Signierte Manifeste** (Abschnitt 7) und eine Datenbank für Customer Tokens und Assigned Versions (Abschnitt 3; erster Schritt unten).

**Sicherheit und Zugang (noch nicht gebaut)**

- **Ein API Key je Anwendung:** Heute hat jeder Inference Server genau einen API Key (`INFERENCE_API_KEY`), den alle Anwendungen des Kunden teilen. Ein Leck betrifft alle, und eine einzelne Anwendung lässt sich nicht sperren. Besser: mehrere benannte API Keys (z. B. `crm`, `webshop`), nur als Hash gespeichert, einzeln sperrbar (`inference-server key add/revoke`), und im Log steht, welche Anwendung angefragt hat. Customer Tokens sind schon heute je Kunde und einzeln sperrbar.
- **Rate Limits:** Weder Model Hub noch Inference Server begrenzen heute die Zahl der Anfragen. Model Hub: ein Limit je Customer Token (ein Kunde kann den Hub nicht für alle anderen auslasten) und eines für fehlgeschlagene Anmeldungen je Client-IP (bremst das Raten von Tokens; bei 256 Bit aussichtslos, aber es spart Last und fällt im Log auf). Inference Server: ein Limit je API Key. Antwort jeweils `429` mit `Retry-After`. Wichtig: nur **fehlgeschlagene** Versuche sperren, nie einen gültigen Schlüssel, sonst sperrt ein Server mit gesperrtem Token alle anderen hinter derselben NAT-IP aus. Bei mehreren Instanzen gehört der Zähler in einen gemeinsamen Speicher (z. B. Redis) oder an den Eingang (Front Door/WAF).
- **SQLite statt JSON-Dateien:** Customer Tokens und Assigned Versions liegen heute in JSON-Dateien mit eigener Sperrdatei (`jsonstore.py`). Eine SQLite-Datei (Standardbibliothek, keine neue Abhängigkeit) ersetzt Sperrdatei und Neu-Einlesen durch Transaktionen; der Model Hub kann sie schreibgeschützt öffnen. Das reicht für eine Instanz; für mehrere eine gemeinsame Datenbank wie PostgreSQL (Abschnitt 3). Dasselbe gilt für die API Keys je Anwendung auf dem Inference Server.

## 9. Arbeitsweise

- **Kleine, messbare Schritte:** Jede Stufe kam als eigener PR mit verständlicher Beschreibung und **Nachweis aus einem echten Lauf** (End-to-End-Skripte in `hub/scripts/` und `inference/scripts/`, die jedes Ergebnis prüfen und bei einer Abweichung fehlschlagen).
- **Qualität automatisch geprüft:** CI auf jedem PR mit ruff, pytest bei **100 % Zeilen- und Zweigabdeckung** (heute 223 Tests im Model Hub, 313 im Inference Server), `pip-audit` und Trivy. Tests laufen ohne Netzwerk; der Model Hub wird darin nachgebildet.
- **Entscheidungen nachvollziehbar:** neun ADRs in [`docs/adr/`](adr/) mit den verworfenen Alternativen. Ein Glossar sorgt für gleiche Begriffe in Code, Doku und Commits.
- **Releases ohne Handarbeit:** Ein Label am PR legt die Version fest; Changelog, Tag, GitHub-Release und Image entstehen beim Mergen.
