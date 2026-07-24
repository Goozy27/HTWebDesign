# mixnet — ein Mixnet-inspiriertes Anonymisierungs-Overlay für deinen PC

Ein lauffähiges Onion-/Mix-Routing-Overlay in reinem Python. Anwendungen auf
deinem PC verbinden sich mit einem lokalen **SOCKS5-Proxy**; jeder Datenstrom
wird über einen Pfad aus mehreren **Mix-Knoten** geleitet und dabei
Schicht für Schicht verschlüsselt (Zwiebel-/Onion-Prinzip). Zusätzlich gibt es
mixnet-typische Eigenschaften: **feste Zellengröße**, **Cover-Traffic** und
**Mixing-Delays**, um Verkehrsanalyse zu erschweren.

---

## ⚠️ Zuerst das Wichtigste: Was das kann — und was nicht

Ein Mixnet schützt dich, indem es **Vertrauen über mehrere unabhängige
Betreiber verteilt**. Kein einzelner Knoten kennt gleichzeitig *Absender* und
*Ziel*. Daraus folgt die zentrale Wahrheit:

> **Wenn alle Knoten auf deinem einen PC laufen, gibt es keine echte
> Anonymität.** Wer deine Internetleitung beobachtet, sieht dann sowohl, was
> reingeht, als auch, was rausgeht. Das ist gut zum Lernen, Testen und
> Entwickeln — aber es verschleiert dich nicht gegenüber deinem Provider oder
> einem Netzwerk-Beobachter.

**Echten Schutz bekommst du nur, wenn die Mix-Knoten auf getrennten Maschinen
laufen** (verschiedene Server/VPS, idealerweise verschiedene Betreiber, Länder
und Netze). Dieses Projekt macht genau das möglich: dieselbe Software läuft
lokal zum Testen und verteilt auf mehreren Servern zum echten Einsatz.

Und selbst dann ehrlich eingeordnet:

- Dies ist ein **Lern- und Forschungswerkzeug**, kein auditiertes Produkt.
  Für echten Anonymitätsbedarf (Whistleblowing, Gefahr für Leib und Leben)
  nutze etablierte, jahrelang geprüfte Systeme wie **Tor** oder **Nym**.
- Es ist ein **SOCKS5-Proxy**, kein System-VPN mit TUN-Gerät. Es leitet den
  Verkehr von Programmen um, die SOCKS sprechen (Browser, curl, viele Tools) —
  nicht automatisch *jedes* Paket des Betriebssystems (siehe „PC-weit nutzen").
- Der **Exit-Knoten** sieht den Klartext-Verkehr zum Ziel. Nutze immer
  Ende-zu-Ende-Verschlüsselung darüber (HTTPS), genau wie bei Tor.

---

## Wie es funktioniert

```
   Deine App
      │  SOCKS5 (127.0.0.1:1080)
      ▼
 ┌─────────┐   Schicht 1     ┌────────┐   Schicht 2   ┌────────┐   Schicht 3   ┌────────┐
 │ Client  │───────────────► │ Node 1 │─────────────► │ Node 2 │─────────────► │ Node 3 │───► Ziel
 │ (Onion) │  E₁(E₂(E₃(P)))  │ (Entry)│   E₂(E₃(P))   │ (Mitte)│     E₃(P)     │ (Exit) │      (P)
 └─────────┘                 └────────┘               └────────┘               └────────┘
```

- **Geschichtete Verschlüsselung:** Der Client verschlüsselt jede Zelle einmal
  pro Hop. Node 1 entfernt nur seine Schicht und sieht als nächstes Ziel Node 2 —
  aber nie das eigentliche Ziel. Der Exit sieht das Ziel, aber nicht dich.
- **Telescoping-Aufbau (wie bei Tor):** Der Circuit wird Hop für Hop aufgebaut.
  Jeder Knoten authentifiziert sich per X25519-Handshake; der Client bleibt
  anonym.
- **Feste Zellengröße:** Alle Nutzdaten reisen in gleich großen Zellen, damit
  ein Beobachter einer Leitung keine Paketgrößen unterscheiden kann.
- **Cover-Traffic:** Jede Verbindung wird in zufälligen Abständen mit
  gleich großen Dummy-Zellen gefüllt, sodass „Leitung ist aktiv" nicht von
  „Leitung ist leer" zu unterscheiden ist.
- **Mixing-Delay:** Jeder Knoten hält Zellen kurz zufällig (exponentiell)
  zurück, bevor er sie weiterreicht. Teilen sich mehrere Circuits einen Knoten,
  wird ihr Timing entkoppelt.

### Kryptografie

Nichts ist selbst gebaut. Alle Primitive kommen aus der `cryptography`-Bibliothek:

| Zweck                       | Verfahren                     |
|-----------------------------|-------------------------------|
| Schlüsseleinigung pro Hop   | X25519 (ephemer ↔ Identität)  |
| Schlüsselableitung          | HKDF-SHA256                   |
| Schicht-Verschlüsselung     | ChaCha20-Poly1305 (AEAD)      |

Pro Hop und Richtung gibt es einen eigenen Schlüssel; die Nonce ist ein
impliziter Zähler, der auf beiden Seiten synchron mitläuft und daher nie über
die Leitung geht. Details stehen als Kommentare in
[`mixnet/crypto.py`](mixnet/crypto.py).

---

## Installation

Voraussetzung: Python ≥ 3.10.

```bash
cd mixnet
pip install -r requirements.txt      # zieht cryptography (+ cffi)
# optional als Kommando installieren:
pip install -e .                     # stellt den Befehl `mixnet` bereit
```

Ohne Installation funktioniert alles über `python -m mixnet …`.

---

## Schnellstart

### 1. In-Process-Demo (beweist, dass alles funktioniert)

Startet Ziel-Server, 3 Mix-Knoten und den Client in einem Prozess und holt
Daten durch den Circuit — komplett offline:

```bash
python -m mixnet demo --hops 3
```

Erwartete Ausgabe: `RESULT: PASS`.

### 2. Lokale Test-Topologie (mehrere Prozesse)

```bash
./run_local.sh                       # startet 3 Knoten + Client auf 127.0.0.1:1080
```

In einem zweiten Terminal:

```bash
curl --socks5-hostname 127.0.0.1:1080 https://example.com
```

`--socks5-hostname` ist wichtig: so wird auch die **DNS-Auflösung** über den
Circuit gemacht (der Exit löst den Namen auf), statt lokal — sonst würdest du
verraten, welche Domains du besuchst.

Manuell statt per Skript:

```bash
python -m mixnet gen-topology --count 3 --out-dir topology
python -m mixnet node   --config topology/node1.json &
python -m mixnet node   --config topology/node2.json &
python -m mixnet node   --config topology/node3.json &
python -m mixnet client --directory topology/directory.json --listen 127.0.0.1:1080
```

---

## Echtes Deployment (verteilte Knoten = echter Schutz)

Das Prinzip: Auf jedem Server wird **ein privater Schlüssel erzeugt, der den
Server nie verlässt**. Geteilt wird nur die *öffentliche* Info-Datei
(`*.pub.json`). Aus allen öffentlichen Dateien baust du die `directory.json`,
die dein PC-Client benutzt. Wichtig ist die Trennung von **Listen-Adresse**
(`0.0.0.0:9001`, worauf der Knoten bindet) und **Advertise-Adresse**
(deine öffentliche IP, unter der andere den Knoten erreichen).

Nimm **mindestens 3 Server bei unterschiedlichen Betreibern in
unterschiedlichen Netzen/Ländern**. Drei Server, die alle dir gehören,
verteilen kein Vertrauen und geben dir keine echte Anonymität.

### Weg A — systemd (empfohlen für echte Server)

Auf **jedem** Server das Repo klonen und den Installer laufen lassen:

```bash
# Server 1 (Frankfurt, öffentliche IP 203.0.113.10)
sudo deploy/install-node.sh --name relay-fra --port 9001 --advertise 203.0.113.10
# Server 2 (Amsterdam)
sudo deploy/install-node.sh --name relay-ams --port 9001 --advertise 198.51.100.7
# Server 3 (Warschau)
sudo deploy/install-node.sh --name relay-waw --port 9001 --advertise 192.0.2.44
```

Der Installer legt einen System-User `mixnet` an, installiert das Paket in
`/opt/mixnet/venv`, erzeugt den Schlüssel (privat unter `/etc/mixnet/…`,
`chmod 600`), startet den gehärteten Dienst `mixnode@<name>` und öffnet den
Port. Er schreibt außerdem `./<name>.pub.json` — **diese Datei einsammeln**.

Dann auf **deinem PC** die eingesammelten öffentlichen Dateien
zusammenführen, prüfen und den Client starten:

```bash
mixnet make-directory relay-fra.pub.json relay-ams.pub.json relay-waw.pub.json --out directory.json
mixnet check-directory --directory directory.json        # Erreichbarkeit + Schlüssel prüfen
mixnet client --directory directory.json --listen 127.0.0.1:1080 --hops 3
```

`check-directory` macht mit jedem Knoten einen echten Handshake und schlägt
fehl, wenn ein Knoten nicht erreichbar ist **oder** einen anderen Schlüssel
präsentiert als in der Directory steht (schützt vor untergeschobenen Knoten).

### Weg B — manuell / ohne systemd

Auf jedem Server:

```bash
python -m mixnet keygen --name relay-fra --listen 0.0.0.0:9001 \
    --advertise 203.0.113.10:9001 --out relay-fra.json --pub-out relay-fra.pub.json
python -m mixnet node --config relay-fra.json
```

Dann `*.pub.json` einsammeln und wie oben `make-directory` /
`check-directory` / `client` ausführen.

### Weg C — Docker Compose (verteiltes Testnetz auf einer Maschine)

Drei Knoten in drei **getrennten Containern** (eigene Netz-Namespaces/IPs),
per Docker-DNS erreichbar — zum Ausprobieren des verteilten Aufbaus:

```bash
docker compose build
docker compose up -d                      # init erzeugt Keys + directory, startet node1..3
docker compose run --rm check             # Handshake-Ping gegen alle Knoten
docker compose --profile proxy up -d      # SOCKS-Client (Port 1080) + Test-Ziel „target"
curl --socks5-hostname localhost:1080 http://target:8080/probe.txt   # -> DOCKER-MIXNET-OK
```

Der Name `target` wird dabei erst vom **Exit-Knoten** aufgelöst — Beweis, dass
DNS und Nutzdaten durch den Circuit laufen. (Für echten Schutz gehören die
Knoten auf getrennte Maschinen, nicht in Container auf einem Host.)

---

## Den ganzen PC leiten

Dieses Tool bietet einen **SOCKS5-Proxy**. So nutzt du ihn breit:

- **Browser:** Firefox kann SOCKS5 nativa (Einstellungen → Netzwerk → Manuelle
  Proxy-Konfiguration → SOCKS v5, `127.0.0.1:1080`, „DNS über SOCKS"). Ideal,
  weil pro Programm getrennt.
- **Einzelne CLI-Programme:** `proxychains4` oder `curl --socks5-hostname`.
- **System-/„alles"-weit:** Dafür braucht es einen transparenten Proxy bzw. ein
  TUN-Gerät. Werkzeuge wie **tun2socks**/**badvpn** oder (Windows) **Proxifier**
  können den gesamten Traffic in diesen SOCKS-Port zwingen. Das ist bewusst
  nicht Teil dieses Projekts — ein eigenes TUN-Gerät sauber und sicher zu bauen
  ist ein großes, plattformabhängiges Thema.

> Denk an Leaks: WebRTC, IPv6 und QUIC/UDP können am SOCKS-Proxy vorbei gehen.
> SOCKS5 leitet nur TCP. Für ernsthafte Nutzung Firewall-Regeln setzen, die
> allen direkten Verkehr blocken („kill switch").

---

## Konfiguration

Knoten (`mixnet node`):

| Option              | Default | Bedeutung                                        |
|---------------------|---------|--------------------------------------------------|
| `--mix-delay`       | `0.005` | mittlerer Mixing-Delay pro Zelle in Sekunden     |
| `--cover-interval`  | `2.0`   | mittlerer Abstand der Cover-Zellen in Sekunden   |
| `--no-cover`        | aus     | Cover-Traffic abschalten                         |

Client (`mixnet client`):

| Option              | Default            | Bedeutung                                   |
|---------------------|--------------------|---------------------------------------------|
| `--hops`            | `3`                | Pfadlänge bei zufälliger Pfadwahl           |
| `--path`            | –                  | fester Pfad, z. B. `node1,node2,node3`      |
| `--listen`          | `127.0.0.1:1080`   | Adresse des SOCKS5-Proxys                   |
| `--cover-interval`  | `0` (aus)          | Ende-zu-Ende-Cover (DROP-Zellen) in Sekunden|

**Trade-off:** Mehr Hops, größere Delays und mehr Cover-Traffic = besser gegen
Verkehrsanalyse, aber langsamer. Die Defaults sind bewusst niedrig, damit es
sich flüssig benutzt; für stärkere Verschleierung erhöhe `--mix-delay` (z. B.
`0.05`) und `--cover-interval`.

---

## Bedrohungsmodell (kurz)

**Wogegen es (bei verteilten Knoten) hilft:**

- Ein einzelner neugieriger Knoten kann Absender und Ziel nicht verknüpfen.
- Ein lokaler Beobachter sieht nur verschlüsselte, gleich große Zellen zum
  Entry-Knoten — nicht das Ziel, nicht den Inhalt.
- Paketgrößen- und einfache Timing-Analyse werden durch feste Zellen,
  Cover-Traffic und Mixing-Delays erschwert.

**Wogegen es *nicht* schützt:**

- **Globaler passiver Beobachter**, der alle Links gleichzeitig sieht (offenes
  Forschungsproblem — auch Tor schützt hier nur begrenzt).
- **Alle Knoten kompromittiert / alle auf einer Maschine.**
- **Anwendungs-Leaks:** eingeloggte Konten, Cookies, Browser-Fingerprint,
  WebRTC/IPv6/UDP am Proxy vorbei.
- **Aktive, globale, langlaufende Korrelationsangriffe.**

---

## Projektstruktur

```
mixnet/
├── mixnet/
│   ├── crypto.py      X25519-Handshake, HKDF, geschichtete AEAD
│   ├── protocol.py    Wire-Format: Link-Frames & feste Relay-Zellen
│   ├── directory.py   Knoten-Directory, Schlüssel, Listen-/Advertise-Adressen
│   ├── node.py        Mix-Knoten (Onion-Peeling, Mixing, Cover, Exit)
│   ├── client.py      Circuit-Aufbau + SOCKS5-Proxy + Stream-Multiplexing
│   ├── admin.py       Directory-Prüfung (Handshake-Ping je Knoten)
│   ├── demo.py        In-Process-End-to-End-Test
│   └── cli.py         Kommandozeile (python -m mixnet …)
├── deploy/
│   ├── mixnode@.service   gehärtete systemd-Unit
│   └── install-node.sh    Ein-Kommando-Installer für Debian/Ubuntu-Server
├── Dockerfile          Container-Image für Knoten/Client
├── docker-compose.yml  verteiltes 3-Knoten-Testnetz (getrennte Container)
├── tests/              Unit- und Integrationstests
├── run_local.sh        lokale 3-Knoten-Topologie starten
├── run_tests.py        Testrunner ohne pytest
└── requirements.txt
```

### Kommandoübersicht

| Kommando                     | Zweck                                                  |
|------------------------------|--------------------------------------------------------|
| `keygen`                     | privaten Knoten-Schlüssel + öffentliche Info erzeugen  |
| `make-directory`             | `*.pub.json` zu einer `directory.json` zusammenführen  |
| `check-directory`            | jeden Knoten per Handshake prüfen (Erreichbarkeit+Key) |
| `node`                       | einen Mix-Knoten betreiben                             |
| `client`                     | lokalen SOCKS5-Proxy starten                           |
| `gen-topology`               | lokale Test-Topologie (Keys + Directory) erzeugen      |
| `demo`                       | In-Process-End-to-End-Test                             |

---

## Tests

```bash
python run_tests.py          # ohne pytest
# oder, falls installiert:
pytest -q
```

Getestet werden Handshake-Einigung, Knoten-Authentifizierung, die
Zähler-Synchronität der Schicht-Chiffre sowie der komplette Ende-zu-Ende-Weg
(App → SOCKS → mehrere Hops → Ziel und zurück) für 2, 3 und 5 Hops.

---

## Lizenz

MIT. Nutze es verantwortungsvoll und im Rahmen der bei dir geltenden Gesetze.
Für Situationen, in denen deine Sicherheit von Anonymität abhängt, verlass dich
auf etablierte, auditierte Systeme — nicht auf dieses Lernprojekt.
