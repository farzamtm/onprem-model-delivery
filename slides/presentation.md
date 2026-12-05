---
marp: true
lang: de
title: Modell-Updates auf Kundenservern
paginate: true
size: 16:9
style: |
  section { font-size: 32px; padding: 52px 72px; line-height: 1.35; color: #172637; background: #fff; }
  h1 { font-size: 62px; color: #1f4e79; }
  h2 { font-size: 48px; color: #1f4e79; margin-bottom: 0.45em; }
  li { margin-bottom: 0.25em; }
  table { font-size: 27px; }
  pre { font-size: 21px; line-height: 1.3; }
  .small { font-size: 22px; color: #40546a; }
---

<!-- _paginate: false -->

# Modell-Updates auf Kundenservern

Modelle separat ausliefern und im laufenden Betrieb wechseln

<span class="small">Portfolio-Projekt · lokal gebaut und getestet</span>

<!--
Einstieg: Ich zeige, was beim Kunden beim ersten Start passiert, wie ich eine neue Modellversion
einspiele und was vor einem produktiven Einsatz noch fehlt. Danach die vier Fragen aus
Stufe 4 und, wenn Zeit ist, eine kurze Demo.
-->

---

## Warum das Modell aus dem Image raus muss

- Das Modell ist **0,5 bis 12 GB** groß und läuft beim Kunden.
- Die Firewall erlaubt die Docker-Registry und **eine Anbieter-Domain**.
- Im bisherigen Image steckt das Modell mit drin. Bei jedem Software-Update lädt der Kunde es erneut. Beim Neustart ist der Dienst vorübergehend offline.

<!--
Ziel: Software und Modell getrennt ausliefern. Beim Modellwechsel soll der laufende
Dienst weiter Anfragen beantworten. Eingaben bleiben beim Kunden.
-->

---

## Der Aufbau

```
 bei uns                                      beim Kunden
┌──────────────────────────────┐             ┌──────────────────────────────────┐
│ Model Hub  models.vendor.com │   HTTPS,    │ Inference Server (Image ohne     │
│ • Customer Token je Kunde    │   nur aus-  │ Modell)                          │
│ • Manifest mit SHA-256       │   gehend    │ • lädt die Model Version einmal  │
│ • liefert Dateien selbst aus │ ◄────────── │ • fragt nach neuen Versionen     │
│ • weist Versionen zu         │             │ • beantwortet Anfragen offline   │
└──────────────────────────────┘             └──────────────────────────────────┘
                                               ▲ Docker-Registry: nur Software
```

Der Kundenserver fragt, der Hub antwortet. Beim Kunden ist kein Port offen.

<!--
Stufen 1–3. Beide Dienste nutzen FastAPI. Weil der Hub die Dateien selbst ausliefert
und nie auf Blob Storage umleitet, bleibt jeder Download auf der erlaubten Domain.
Die Modelldateien liegen auf einem Docker-Volume. Die Anwendungen des Kunden rufen den
Inference Server lokal mit einem API Key auf.
-->

---

## Der Ablauf von Anfang bis Ende

```
 ML-Team                   Model Hub                   Inference Server beim Kunden
 ───────                   ─────────                   ────────────────────────────
 1  publish v1 ──────────► Manifest mit SHA-256
 2  token add ───────────► Customer Token ···········► als Docker-Secret hinterlegt
 3  assign v1 ───────────► Kunde acme: v1
                                                       4  docker compose up
                           Manifest, Dateien ◄──────── 5  v1 fehlt: laden, SHA-256 prüfen
                                                       6  bereit, beantwortet Anfragen offline
 7  publish v2 ──────────► Manifest mit SHA-256
 8  evaluate: v2 gegen v1 am Testdatensatz, bei uns
 9  assign v2 ───────────► Kunde acme: v2
                           „v2“ ◄───────────────────── 10 alle 5 min: welche Version?
                           Dateien ◄────────────────── 11 v2 im Hintergrund laden, v1 antwortet
                                                       12 umschalten, v1 bleibt für Rollback
```

<span class="small">Die Pfeile von rechts baut der Kundenserver auf, ausgehend über HTTPS. Gepunktet: einmalige Übergabe des Tokens.</span>

<!--
Die Folie einmal von oben nach unten durchgehen, dann gehen die nächsten Folien in die
einzelnen Schritte.
1–3 passieren bei uns: Modellordner veröffentlichen, Token für den Kunden anlegen, Version
zuweisen. Der Token wird einmal angezeigt und über einen sicheren Kanal übergeben.
4–6 sind Stufe 3: das Image enthält kein Modell, beim ersten Start lädt der Server
die zugewiesene Version, prüft jede Datei und ist danach unabhängig vom Hub.
7–12 sind Stufe 3.5: neue Version veröffentlichen, bei uns gegen die laufende messen,
zuweisen. Der Server merkt es beim nächsten Abruf, lädt im Hintergrund und schaltet um.
Rollback ist Schritt 9 mit v1, ohne Download und ohne neue Messung.
Nie verbindet sich der Hub zum Kunden.
-->

---

## Wie der Model Hub Downloads absichert

- Jeder Kunde erhält einen eigenen Customer Token für die freigegebenen Modelle. Der Token lässt sich einzeln sperren.
- Jede veröffentlichte Model Version hat ein Manifest mit Dateigrößen und SHA-256-Prüfsummen. Sie ändert sich nie wieder.
- Der Hub protokolliert Downloads. Nach einem Abbruch setzt der Server den Download fort.

<!--
Stufe 1. Der Hub speichert Tokens nur als Hash und vergleicht in konstanter Zeit.
Nur safetensors, JSON und Text, keine Pickle-Dateien, weil die beim Laden Code ausführen können.
37 von 37 End-to-End-Prüfungen bestanden, darunter Zugriffsschutz, Prüfsummen, Fortsetzen nach
einem Abbruch bei 500 MB und sofortige Tokensperre. Details in docs/task1-model-hub.md.

Frage: Wie kommt der Token zum Kunden, und was, wenn er leakt?
model-hub token add erzeugt ihn und zeigt ihn genau einmal. Übergabe über einen sicheren
Kanal, beim Kunden liegt er als Docker-Secret und steht nie im Log. Bei einem Leck:
token revoke wirkt sofort ohne Neustart des Hubs, dann neuen Token ausstellen. Der laufende
Inference Server antwortet mit seinem Modell auf dem Volume weiter, nur Updates warten,
bis der neue Token eingetragen ist. Heute ein Token je Kunde, besser wäre einer je Server.

Frage: Ist der Token beim Kunden sicher? Sollte er dort nicht gehasht sein?
Nein, das geht nicht: Der Server muss den Token senden. Ein Hash wäre einfach das neue
Passwort, wer die Datei stiehlt, schickt den Hash. Gehasht wird nur auf der prüfenden Seite,
beim Hub. Beim Kunden schützen ihn Dateirechte (Docker-Secret als Datei, nicht als
Umgebungsvariable, die docker inspect zeigt). Wer die Datei lesen kann, hat ohnehin Root auf
dem Server und könnte das Modell direkt vom Volume kopieren. Vor allem darf der Token wenig:
nur lesen, nur die Modelle dieses Kunden, jeder Download im Protokoll, sofort sperrbar.
Verbessern würde ich: ein Token je Server und regelmäßige Rotation.
-->

---

## Erster Start und Neustart

Das Image enthält nur Software. Beim Start schaut der Container auf seinem Volume nach. Fehlt das Modell, lädt er es selbst vom Model Hub und prüft jede Datei. Danach lädt ein Neustart nichts mehr.

| Zustand des Docker-Volumes | Was der Server tut | Bis der Dienst bereit ist |
|---|---|---|
| Leer | Modell laden und jede Datei prüfen | 38 s |
| Modell liegt vor | Modell vom Volume laden | 5 s |

<span class="small">Lokaler Docker-Test auf einem MacBook mit einem 1,6-GB-Modell.</span>

<!--
Stufe 3. Der Download landet zuerst in einem temporären Verzeichnis. Nach erfolgreicher
SHA-256-Prüfung verschiebt ihn der Server atomar an seinen endgültigen Platz. Eine Sperre
verhindert parallele Downloads derselben Version. Bei einem Abbruch kann Docker neu starten
und den Download fortsetzen. Ein ungültiger Token braucht einen Eingriff (Exit-Code 5).
-->

---

## Klassifizieren und Antworten schreiben

```
"Our invoice #4411 is overdue, please pay within 7 days."

BART  (Labels: technology, finance, sports)  →  finance 0,91 · technology 0,07 · sports 0,02
Qwen  (Bitte um eine kurze Erinnerung)       →  "Please pay our invoice #4411 by the end of
                                                 the next business day."
```

Ob ein Modell klassifiziert oder Text schreibt, steht in seiner `config.json`. Der Hub und das Manifest bleiben gleich.

<!--
Stufen 2 und 3.5. bart-large-mnli klassifiziert ohne Training, die Anwendung gibt die
Labels vor. Qwen2.5-0.5B-Instruct ist das Sprachmodell. Gemessen: rund 0,23 s pro
Klassifikation direkt auf dem MacBook, 4–5 s für eine kurze Qwen-Antwort auf der CPU.
Der jeweils andere Endpunkt antwortet 409. Eingaben und Antworten stehen nie in den Logs.
Bei Überlast meldet der Server HTTP 503 mit Retry-After.
-->

---

## So wechselt der Server von v1 auf v2

1. Ich weise dem Kunden im Hub **v2** zu. Der Server fragt **alle 5 Minuten** nach seiner Version, weil die Firewall nur ausgehende Verbindungen erlaubt.
2. Er lädt und prüft **v2** im Hintergrund. **v1** bearbeitet weiter alle Anfragen.
3. Sobald **v2** im Speicher bereit ist, gehen neue Anfragen an **v2**. Laufende Anfragen enden auf **v1**.

Schlägt das Laden fehl, bleibt **v1** aktiv.

<!--
Stufe 3.5. Beim Wechsel müssen beide Modelle kurz in den Arbeitsspeicher passen.
Für den Rollback weise ich v1 erneut zu. Solange v1 auf dem Volume liegt, entfällt der
Download. Wer Updates selbst planen will, pinnt eine Version (INFERENCE_MODEL_VERSION).
Das Intervall ist einstellbar (INFERENCE_UPDATE_INTERVAL_SECONDS, Standard 300). Kürzer heißt:
Updates und Rollbacks greifen schneller, dafür mehr Abfragen am Hub. Im Test waren es 3 s.

Frage: Warum kein Push oder Webhook?
Beim Kunden darf kein Port offen sein, und eingehende Verbindungen lässt die Firewall nicht
durch. Polling braucht nur den Customer Token, den der Server ohnehin hat.

Frage: Was, wenn eine schlechte Version zugewiesen wird?
Sie erreicht alle Server des Kunden beim nächsten Abruf. Rollback: alte Version zuweisen,
wirksam mit der nächsten Abfrage, ohne Download. Eine Version, die nicht lädt, wird gar
nicht übernommen (im Test: kaputte v4, v3 lief weiter). Eine Version, die lädt, aber
schlechter klassifiziert, fängt evaluate vorher ab (nächste Folie). Gestaffelt umstellen,
erst ein Server, geht noch nicht: die Zuweisung gilt für den ganzen Kunden.
-->

---

## Vor der Zuweisung: ist die neue Version gut genug?

```
$ inference-server evaluate --dataset eval/classifier-sample.jsonl \
      --model-dir bart-large-mnli/v3 --baseline-dir bart-large-mnli/v1
bart-large-mnli v3: accuracy 0.95 (38/40)
  line 6: expected finance, got praise
  line 24: expected complaint, got technology
baseline bart-large-mnli v1: accuracy 0.95 (38/40)
PASSED: bart-large-mnli v3 can be assigned                    → Exit-Code 0, zuweisen

$ inference-server evaluate ... --model-dir bart-large-mnli/v3 --min-accuracy 0.97
FAILED, don't assign bart-large-mnli v3:
  accuracy 0.95 is below the minimum 0.97                     → Exit-Code 6, nicht zuweisen
```

<span class="small">Bei uns, vor `model-hub assign`. Nur Klassifikatoren. 40 ausgedachte Beispieltexte, 8 je Label. Ausgabe gekürzt.</span>

<!--
Bisher fing das System nur Versionen ab, die nicht laden. evaluate lässt die neue und die
laufende Version über denselben Testdatensatz laufen: JSONL, eine Zeile je Text mit dem
richtigen Label. Alle Labels der Datei sind Kandidaten für jeden Text. Richtig ist ein Text,
wenn das beste Label stimmt.
Exit-Code 6, wenn die neue weniger richtig hat als die Baseline oder unter --min-accuracy
liegt. So kann ein Skript "evaluate && model-hub assign" schreiben. assign selbst prüft nichts,
damit ein Rollback nie blockiert ist (ADR 0009).
Die zwei Fehler sind ehrlich: "revenue up 12 percent" klingt nach Lob, "technician never showed
up" zieht Richtung technology. Zero-Shot hängt an den Wörtern der Labels.
Grenzen: nur Klassifikatoren, ein Sprachmodell hat keine eine richtige Antwort. Der
Beispielsatz zeigt die Methode, für einen Kunden braucht es ein paar Hundert echte, von
Menschen gelabelte Texte. Die Texte stehen nie in der Ausgabe, nur Zeilennummern.
v3 und v1 sind in der Demo dieselben Dateien, darum gleich gut. Der zweite Lauf zeigt den
Fehlschlag: mit einer Mindestgenauigkeit von 0,97 fällt dieselbe Version durch.
assign prüft nichts selbst: der Exit-Code ist eine Regel für den, der zuweist, oder für ein
Skript "evaluate && model-hub assign". Erzwungen wird es nicht.
-->

---

## Vorher und nachher

| | Modell im Image (vorher) | Jetzt |
|---|---|---|
| Neue Model Version | Neues Image, Neustart, offline bis geladen | Wechsel im Hintergrund, **0 fehlgeschlagene Anfragen** |
| Rollback | Altes Image ziehen, Neustart | Alte Version zuweisen, **1 s**, kein Download |
| Neue Software | Image samt Modell laden, Neustart | Image ohne Modell, **5 s** bis bereit |

<span class="small">Lokale Tests unter Dauerlast. Der Testserver fragte alle 3 s nach Updates, Standard ist alle 5 min.</span>

<!--
Stufe 3.5. Von der Zuweisung bis zum Wechsel vergingen 7–10 s. Die fünf Minuten
bestimmen, wann der Server mit dem Update oder Rollback beginnt. Die Werte hängen von
Hardware und Netzwerk ab. /ready blieb während des Wechsels auf HTTP 200.
Neue Software braucht weiter einen Neustart, der ist aber kurz, weil das Modell auf dem
Volume bleibt.
-->

---

## Passt es in eure Architektur?

| Baustein | Stand |
|---|---|
| FastAPI | Model Hub und Inference Server, beide mit OpenAPI-Beschreibung |
| Hugging Face | Normale `save_pretrained()`-Ordner, offline geladen. Nur safetensors: Hub und Server prüfen das |
| Docker | Zwei Images ohne root, Modell auf einem Volume, Images in `ghcr.io` |
| Azure | **Entworfen, nicht gebaut:** Blob Storage, Container Apps, Key Vault |

<!--
Nur safetensors, doppelt durchgesetzt: Beim Veröffentlichen nimmt der Hub nur .safetensors,
.json, .txt, .model und .md an (ALLOWED_SUFFIXES), eine .bin-Datei wird abgelehnt. Beim Laden
ruft der Server from_pretrained mit use_safetensors=True und trust_remote_code=False auf.
Grund: Pickle-Dateien (.bin, .pt) können beim Laden Code ausführen, und manche Modelle bringen
eigenen Python-Code mit. Beides würde auf dem Server des Kunden laufen. Offline: local_files_only
und HF_HUB_OFFLINE=1, die Bibliothek versucht nie, huggingface.co zu erreichen.
Ein Pickle-Modell konvertieren wir einmal bei uns zu safetensors, danach ist es eine normale
Model Version.

Azure habe ich bewusst nicht gebaut: alles ließ sich lokal nachweisen, und der Speicher
steckt hinter einer Schnittstelle (storage.py), Blob Storage kommt an einer Stelle dazu.
Der Hub streamt dann aus Blob Storage, statt umzuleiten. Außerdem nötig: HTTPS auf der
Subdomain (Container Apps mit verwaltetem Zertifikat), Secrets in Key Vault, Zugriff auf Blob
per Managed Identity.

Frage: Was braucht der Hub für mehrere Instanzen?
Tokens und Zuweisungen liegen heute in JSON-Dateien mit lokaler Sperrdatei. Das geht nur mit
einer Instanz. Nächster Schritt SQLite, für mehrere Instanzen eine gemeinsame Datenbank
(PostgreSQL oder Table Storage), Rate Limits mit gemeinsamem Zähler oder an Front Door.

Frage: Was kostet es, wenn jeder Download durch Azure läuft?
Ausgehender Traffic aus Azure kostet pro GB (Preisliste prüfen, Größenordnung einige Cent).
Rechnung: Modellgröße × Kunden × Versionen. Beispiel 12 GB × 50 Kunden × 4 Versionen im Jahr
= 2,4 TB. Ein Server lädt jede Version nur einmal, Rollbacks kosten nichts. Bei Wachstum
Front Door auf derselben Domain davor.
-->

---

## Welche Wege es gab

| Entscheidung | Gewählt | Alternative |
|---|---|---|
| Wo liegen die Modelle? | **Eigener Model Hub:** eine Domain, Tokens einzeln sperrbar. Kostet einen Dienst und Bandbreite. | OCI-Artefakte in der Registry: keine eigene Domain nötig |
| Wie kommt das Modell in den Container? | **Download im selben Container:** ein Image, ein Befehl | Init-Container: besser auf Kubernetes |
| Wie wechselt die Version? | **Im laufenden Prozess:** kein Proxy | Blue-Green mit Proxy: wechselt auch Software ohne Pause |

<!--
ADR 0001, 0004, 0006. Blob-Links mit SAS zeigen auf *.blob.core.windows.net, eine zweite
Domain, die Firewall blockt sie, und ein einzelner Link lässt sich nicht sperren.
Privates Repo auf huggingface.co: ebenfalls zweite Domain. Hugging-Face-kompatible API:
wir müssten interne APIs nachbauen. Vollständig in docs/model-hosting-options.md.

Frage: Warum nicht OCI-Artefakte, die brauchen gar keine Domain?
Die Vorgabe ist eine (Sub-)Domain. OCI hängt davon ab, dass die Registry des Kunden
Artefakte kann, Zugriff ist nur so fein wie die Registry-Konten, und es braucht ORAS.
Wenn die Registry ohnehin offen ist und uns keine Domain zusteht, ist es die beste Alternative.

Frage: Warum nicht Kubernetes oder Blue-Green?
Beim Kunden läuft ein Container mit docker compose. Blue-Green heißt: Proxy und Koordinator
beim Kunden betreiben. Der Gewinn wäre nur bei Software-Updates, und der Neustart dauert 5 s.
Auf Kubernetes wäre ein Rolling Update mit Readiness Probe der natürliche Weg (ADR 0006).
-->

---

## Was die Architektur im Betrieb kostet

- Bei **50 Mbit/s** dauert der erste Download eines 12-GB-Modells rund **32 Minuten**.
- Beim Wechsel sind beide Modelle geladen: ein 12-GB-Modell braucht kurz rund **24 GB**.
- Eine Zuweisung erreicht alle Server des Kunden beim nächsten Abruf, erst einen Server umzustellen geht noch nicht.
- Fällt der Hub aus, läuft ein bereits geladener Inference Server weiter. Downloads und Updates warten.

<!--
Stufe 4. Alle Downloads laufen über den Hub: das hält sie auf derselben Domain,
kostet aber Bandbreite. Auf der CPU bearbeitet ein Container eine Anfrage nach der anderen.
Wird der Prozess beim Wechsel wegen Speichermangel beendet, startet er auf der alten Version,
eine Markierungsdatei verhindert eine Neustart-Schleife.
-->

---

## Mehrere Container auf einem Server

| Ressource | Schon gebaut | Im Betrieb einstellen (Konfiguration, kein Code) |
|---|---|---|
| Arbeitsspeicher | Nach Speichermangel Neustart auf der alten Version | Summe der Spitzen beim Wechsel einplanen |
| CPU und GPU | – | Kerne und Threads je Container festlegen, GPUs zuweisen |
| Gemeinsames Volume | Nur ein Container lädt. Platz wird vorher geprüft. | Platz für drei Versionen je Modell |
| Durchsatz | `/ready` für Healthchecks | Mehrere Kopien hinter einem Proxy |

Reihenfolge: erst Speicher, dann CPU, dann Kopien für Durchsatz.

<!--
Download-Sperre und Prüfung des Plattenplatzes sind gebaut. compose.yaml setzt heute keine
CPU-Grenzen: torch nimmt in jedem Container alle Kerne, drei Container streiten dann um
dieselben. Also cpus und OMP_NUM_THREADS je Container. Bei gepinnten, verschiedenen Versionen
auf einem Volume INFERENCE_DELETE_OLD_VERSIONS=false. Logs begrenzen (max-size) und zentral
sammeln. Bei vielen Containern lohnt sich k3s.
-->

---

## Noch nicht gebaut: die nächsten Schritte

1. **Azure.** Modelle in Blob Storage, Tokens in einer Datenbank. Der Hub liefert weiter über dieselbe Domain aus.
2. **Gestaffelt umstellen.** Erst einen Server, dort Antwortzeiten und Fehlerquote prüfen. Dafür Zuweisungen je Server statt je Kunde.
3. **Auf Kundendaten trainieren.** Ein feinjustierter Klassifikator mit festen Labels ist genauer und schneller als Zero-Shot.
4. **Schlüssel enger fassen.** Ein Customer Token je Server, ein API Key je Anwendung, Rate Limits.

<!--
Alles auf dieser Folie gibt es heute nicht. Alles davor ist gebaut und gemessen.
Zu 1: JSON-Dateien mit Sperrdatei gehen nur mit einer Instanz des Hubs. Azure ist entworfen,
der Speicher steckt hinter storage.py.
Zu 2: evaluate prüft vorher am Testdatensatz, aber echte Kundentexte sehen anders aus. Darum
zusätzlich erst ein Server.
Zu 3: Zero-Shot rechnet einmal pro Label, ein feinjustiertes Modell einmal pro Text. Es kommt
als neue Model Version, evaluate zeigt, ob es besser ist als BART.
Zu 4: heute ein Token je Kunde und ein API Key für alle Anwendungen des Kunden.
Weitere Themen: signierte Manifeste, Quantisierung oder GPU, ein Maßstab für Sprachmodelle.
-->

---

## Wie ich gearbeitet habe

- Jede Stufe als eigener PR, mit Nachweis aus einem echten Lauf
- End-to-End-Skripte, die bei jeder Abweichung fehlschlagen
- CI mit 100 % Zeilen- und Zweigabdeckung, über **500 Tests**, Abhängigkeits- und Image-Scans
- Neun ADRs mit den verworfenen Alternativen
- Ein Label am PR legt die Version fest, Release und Image entstehen beim Mergen

<!--
223 Tests im Model Hub, 313 im Inference Server. Tests laufen ohne Netzwerk, der Hub wird
nachgebildet. pip-audit und Trivy in der CI, GitHub Actions auf Commit-SHAs gepinnt.
Glossar für gleiche Begriffe in Code, Doku und Commits.
-->

---

## Demo

```bash
./demo.sh up            # Hub und Inference Server starten, Modell laden
./demo.sh chat "Text"   # Text an das aktive Modell schicken (Beispiele: nächste Folie)
./demo.sh classifier    # auf den Klassifikator umstellen, ./demo.sh llm zurück
./demo.sh update        # neue Model Version ausrollen, alte antwortet weiter
./demo.sh rollback      # vorige Version, kein Download
./demo.sh status        # welche Version antwortet, welche ist zugewiesen
```

<!--
Vorher einmal ./demo.sh up laufen lassen, damit Images und Modell da sind (erster Lauf
dauert Minuten). Auch einmal ./demo.sh classifier, damit bart-large-mnli schon geladen ist,
dann ./demo.sh llm zurück. Fällt die Demo aus: auf "Vorher und nachher" zurückspringen,
die Zahlen kommen aus inference/scripts/e2e_task35.sh.
Ohne Text startet ./demo.sh chat einen Chat im Terminal, /exit beendet ihn.
-->

---

## Demo · Beide Modelle im Chat

```
$ ./demo.sh chat "Summarise in one sentence: Our invoice #4411 is overdue, please pay within 7 days."
assistant (qwen2.5-0.5b-instruct v1): Please pay our invoice #4411 by the end of next week.
   [3.9 s, 17 tokens, finish_reason=stop]

$ ./demo.sh classifier
$ ./demo.sh chat "The new graphics card runs every 4K game at 120 fps."
classifier (bart-large-mnli v3):  technology 0.91 · praise 0.07 · complaint 0.01 · sports 0.01
   [1.3 s]

$ ./demo.sh chat "Our invoice #4411 is overdue, please pay within 7 days."
classifier (bart-large-mnli v3):  finance 0.51 · complaint 0.43 · technology 0.04
   [1.3 s]
```

<span class="small">Lokaler Lauf in Docker auf einem MacBook, Ausgabe gekürzt. Labels: finance, technology, sports, complaint, praise.</span>

<!--
Gleiche Pipeline, zwei Arten von Modell: welches Modell antwortet, entscheidet seine
config.json. Der jeweils andere Endpunkt antwortet 409.
Die Mahnung ist knapp: finance 0,51 gegen complaint 0,43. Beide Labels passen, und bei
Zero-Shot hängt das Ergebnis davon ab, welche Labels man anbietet und wie sie formuliert
sind. Mit /multi im Chat dürfen mehrere Labels zugleich passen. Ein auf Kundendaten
feinjustierter Klassifikator mit festen Labels wäre hier eindeutiger (Folie "Vor dem
ersten Rollout").
Qwen läuft auf der CPU: 4–6 s für eine kurze Antwort. Der Klassifikator in Docker rund 1 s.
-->

---

## Rückblick: alle Entscheidungen

<style scoped>
  section { padding: 40px 60px; }
  h2 { margin-bottom: 0.2em; }
  table { font-size: 22px; line-height: 1.2; }
  td, th { padding: 4px 10px; }
</style>

| Entscheidung | Warum |
|---|---|
| **Eigener Model Hub**, liefert Dateien selbst aus | Umleitung auf Blob/CDN = zweite Domain, Firewall blockt |
| **Model Versions unveränderlich**, SHA-256 je Datei | Updates laden nur Neues, jedes Byte prüfbar |
| **Nur safetensors**, nie `trust_remote_code` | Pickle kann beim Laden Code ausführen |
| **Customer Tokens gehasht**, Vergleich in konstanter Zeit | Geleakte Tokendatei verrät nichts |
| **Zero-Shot**: Labels kommen mit der Anfrage | Ein Modell für jede Klassifikation, kein Training |
| **Größe bei jedem Start, SHA-256 einmal beim Download** | Schneller Start auch bei 12 GB |
| **Image ohne Modell**, Download nur vom Hub | Kleines Image, nie halb geladen, Betrieb offline |
| **Hub weist die Version zu**, Server fragt alle 5 Min. | Nur ausgehend, kein offener Port, Rollback = zuweisen |
| **Wechsel im laufenden Prozess** | Ein Container, kein Proxy, keine Ausfallzeit |
| **Sprachmodell = normale Model Version** | `config.json` wählt den Endpunkt, sonst alles gleich |
| **Messen vor dem Zuweisen** (Exit-Code 6) | Was lädt, kann trotzdem schlechter klassifizieren |
| **PR-Label bestimmt das Software-Release** | Version, Changelog und Image automatisch |

<!--
Ein Satz zum Mitnehmen: Eine Domain, ein Container, ein Image nur mit Software. Das Modell
kommt einmal, Byte für Byte geprüft, und läuft offline. Der Hub entscheidet die Version,
der Server wechselt ohne Ausfall und rollt sofort zurück, und ein neuer Klassifikator muss
erst die laufende Version schlagen.
Reihenfolge der Zeilen = ADR 0001, Hard Rules (unveränderliche Versionen, safetensors,
gehashte Tokens), dann ADR 0002 bis 0007, 0009, 0008.
-->

---

<!-- _paginate: false -->

# Fragen?
