<p align="center">
  <img src="assets/icon.png" alt="V.I.N.CENT by bagueDev" width="160">
</p>

# bagueDev Community Launcher

**bagueDev Community Launcher** · **V.I.N.C.E.N.T. MCP Server**

> Virtual Information Network · Centralized Executive Neural Terminal

---

**EN** — Local AI toolkit built around `llama.cpp`. A GUI launcher so you never type 50 flags again, plus a 50+ tool MCP server that works standalone or embedded in VS Code / any MCP client.

**DE** — Lokales KI-Toolkit rund um `llama.cpp`. Ein GUI-Launcher, damit du nie wieder 50 Flags tippen musst, plus ein 50+ Tool MCP Server – eigenständig oder eingebettet in VS Code / jeden MCP-Client.

---

<p align="center"><img src="screenshots/launcher_start.png" alt="bagueDev Community Launcher" width="720"></p>

| Speicher-Prognose: passt nicht / does not fit | Nach „Übernehmen“: passt / fits |
|---|---|
| <img src="screenshots/launcher_prognose_passt_nicht.png" alt="Speicher-Prognose: Modell passt nicht, mit Vorschlag" width="420"> | <img src="screenshots/launcher_prognose_passt.png" alt="Speicher-Prognose: Modell passt" width="420"> |

| Einstellungen / settings | Chat |
|---|---|
| <img src="screenshots/launcher_einstellungen.png" alt="Einstellungen mit Build-Auswahl und GGUF-Erkennung" width="420"> | <img src="screenshots/launcher_chat.png" alt="Chat mit Token-Monitor und Sensoren" width="420"> |

https://www.youtube.com/shorts/vFGOiC8peV8

---

## Quick Start

```bash
git clone https://github.com/bagueDev/V.I.N.CENT
cd V.I.N.CENT
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
cp config.example.json config.json
# → config.json öffnen und Pfade anpassen (llama-server, Modelle, Workspace)

# MCP Server (standalone, port 8000)
python3 VINCENT_MCP.py
 
# Launcher UI (port 9999)
python3 bagueDEV_Launcher.py
```

---

## App (AppImage)

Für Linux (x86_64) gibt es den Launcher auch als **AppImage**: eigenes Fenster, kein Browser, kein Python nötig. Beim ersten Start führt ein Assistent durch die Einrichtung und kann einen fertigen llama.cpp-Build laden. Selbst bauen:

```bash
bash packaging/build_appimage.sh   # Ergebnis: dist/VINCENT-<Version>-x86_64.AppImage
```

---

## RPC-Verbund: Host und Helfer

Mit llama.cpp-RPC lässt sich ein Modell auf mehrere Rechner verteilen. Oben im Launcher wählst du die **Rolle**:

- **Helfer** startet `ggml-rpc-server` und stellt GPU und Speicher bereit (mit Adresse zum Kopieren, verbundenem Host und GPU-Werten).
- **Host** trägt die Helfer als `host:port` ein („Helfer prüfen“ zeigt Erreichbarkeit und freien Speicher) und setzt `--rpc`, `--device` und `--tensor-split` beim Start. Die Standard-Verteilung füllt zuerst die eigene GPU.

Alle Rechner brauchen denselben llama.cpp-Build. RPC hat weder Passwort noch Verschlüsselung, nur im eigenen Netz nutzen; ein Kabel ist deutlich besser als WLAN.

---

## MoE-Cache (Turbo)

Schalter im Abschnitt „Speculative · MoE · Router“ für MoE-Modelle: Die Experten liegen im RAM, die meistgenutzten im Grafikspeicher (`--moe-cache-mib`, Größe wahlweise automatisch). Gemessen mit Qwen4-35B-A3B auf einer RTX 3060 12 GB: Generierung 42–56 → 68–88 t/s. Einzelheiten und Vorbehalte stehen im `CHANGELOG.md`.

## Lokal & Datenschutz / Local & Privacy

**DE** — **Was auf deinem Rechner bleibt:** Sprachmodell (llama.cpp), Chat, Launcher, MCP-Server sowie Gedächtnis und Projekt-RAG (ChromaDB mit lokalem Embedding-Modell). Kein Konto, keine Cloud-KI, kein Abo.

**Wann etwas ins Netz geht:**
- wenn das Modell ein Web-Tool nutzt (Suche, Scraping, Browser, Trends, News, Wetter): Dann verlassen Suchbegriffe und Adressen deinen Rechner. Tavily braucht dafür einen API-Key.
- beim ersten Gebrauch von Gedächtnis oder RAG: ChromaDB lädt einmalig sein Embedding-Modell `all-MiniLM-L6-v2` (ca. 80 MB) von `chroma-onnx-models.s3.amazonaws.com`.
- bei der Installation und beim Herunterladen von Modellen.
- wenn Programme, die über `run_command` laufen, selbst etwas nachladen.
- wenn du den MCP-Server an einen Client mit Cloud-Modell anschließt: Dann gehen die Tool-Ergebnisse an dessen Anbieter.

**Im eigenen Netzwerk:** Launcher und MCP-Server sind nur auf diesem Rechner erreichbar. `llama-server` ist standardmäßig **im LAN erreichbar, ohne Passwort** (`"server_host": "127.0.0.1"` in `config.json` ändert das). Mit „MCP Proxy“ lauscht er immer nur lokal.

**Gemessen** (v1.11.5, Linux, `strace`, kurze Läufe): Der MCP-Server im Leerlauf, Gedächtnis, RAG und Skills mit bereits geladenem Embedding-Modell sowie der Start des Launchers bauten keine Internetverbindung auf; Startseite und Chat forderten nichts von außen an. Nicht gemessen: `llama-server`, die Browser-Tools (Chromium) und der Kokoro-Server fürs Vorlesen.

**EN** — **What stays on your machine:** the language model (llama.cpp), chat, launcher, MCP server, plus memory and project RAG (ChromaDB with a local embedding model). No account, no cloud AI, no subscription.

**When something goes online:**
- when the model uses a web tool (search, scraping, browser, trends, news, weather): search terms and addresses then leave your machine. Tavily needs an API key.
- on first use of memory or RAG: ChromaDB downloads its embedding model `all-MiniLM-L6-v2` (about 80 MB) once from `chroma-onnx-models.s3.amazonaws.com`.
- during installation and when you download models.
- when programs started through `run_command` fetch something themselves.
- when you connect the MCP server to a client with a cloud model: tool results then go to that provider.

**On your network:** launcher and MCP server are reachable from this machine only. `llama-server` is **reachable on your LAN by default, without a password** (set `"server_host": "127.0.0.1"` in `config.json` to change that). With “MCP Proxy” it always listens locally only.

**Measured** (v1.11.5, Linux, `strace`, short runs): the idle MCP server, memory, RAG and skills with the embedding model already present, and the launcher start made no internet connection; start page and chat requested nothing external. Not measured: `llama-server`, the browser tools (Chromium) and the Kokoro text-to-speech server.

---

## V.I.N.C.E.N.T. MCP Server

**EN** — 50+ tools exposed via the [Model Context Protocol](https://modelcontextprotocol.io). Runs standalone on port 8000, pluggable into any MCP client (VS Code, Continue.dev, Claude Desktop, …).

Categories:

| Category | Tools |
|---|---|
| File Operations | read, write, append, search, grep, patch, delete, … |
| Web Scraping | crawl4ai single-page & deep recursive crawl |
| Browser | dedicated Playwright subprocess (`browser_subprocess.py`) – click, type, screenshot, tabs, … |
| Trends | YouTube, GitHub, Hacker News, Reddit, Google Trends, IMDB, Weather, News |
| Search | DuckDuckGo (web + images), Tavily (web + news + deep) |
| Memory | ChromaDB long-term memory, semantic search |
| Learning | Skill suggestions with approve/reject workflow, usage stats |
| Diagrams | Mermaid: architecture, workflows, flowcharts, sequence, mindmaps |
| Project Analysis | RAG indexing and search, codebase analysis |
| Utilities | Python sandbox (bubblewrap, Linux), safe command execution (hyperframes, ffmpeg, …) |

Full list → [V.I.N.C.E.N.T. MCP Server.md](<V.I.N.C.E.N.T. MCP Server.md>)

**DE** — 50+ Tools bereitgestellt via [Model Context Protocol](https://modelcontextprotocol.io). Läuft eigenständig auf Port 8000, einsteckbar in jeden MCP-Client (VS Code, Continue.dev, Claude Desktop, …).

Vollständige Liste → [V.I.N.C.E.N.T. MCP Server.md](<V.I.N.C.E.N.T. MCP Server.md>)

---

## Technical Highlights

| | |
|---|---|
| **Single-File Launcher** | `bagueDEV_Launcher.py` – stdlib only, zero dependencies |
| **Streamable HTTP** | h11 instead of httptools, no payload limits |
| **Self-Chunking** | Files >16KB are transparently split for writing |
| **Graceful Fallbacks** | ChromaDB optional, DDGS auto-fallback for Reddit/News |
| **Browser Subprocess** | `browser_subprocess.py` – dedicated Playwright process, crash-safe via stdin/stdout |
| **Session Persistence** | Chrome keeps logins across restarts |
| **Jinja Templates** | `--jinja` only, no chat-template file juggling |
| **Qwen/Gemma CLI Fix** | `qwen_fixed.jinja` + `gemma_fixed.jinja` für Claude Code CLI-Kompatibilität |
| **Sampling-Presets** | Chat/Creative/Code-Presets + Custom-Modus |
| **MoE-Cache (Turbo)** | Ein Schalter für schnellere MoE-Modelle, Cache-Größe nach freiem Grafikspeicher |
| **RPC-Verbund** | Rolle Host/Helfer: Modell über mehrere Rechner verteilen, Helfer prüfen, eigene GPU zuerst |
| **AppImage** | eigenes Fenster mit Einrichtungsassistent (Linux x86_64) |
| **Extra Flags** | beliebige weitere `llama-server`-Flags, bei jedem Preset |
| **Execute-Whitelist** | `npx hyperframes`/`ffmpeg`/`ls`/`cat`/`mkdir` – kein freier Shell-Zugriff |
| **Config extern** | `config.json` → Pfade, Ports, erlaubte Verzeichnisse (alle Skripte lesen zentral) |
| **Portable Pfade** | `config.example.json` mit Platzhaltern → kopieren, anpassen, starten |

---

## Requirements

- Python 3.10+
- [llama.cpp](https://github.com/ggerganov/llama.cpp) build (`llama-server` binary) — **b10268+ empfohlen** (nutzt `--reasoning-format`; ältere Builds lecken rohe Reasoning/Tool-Tags in Claude Code)
- Vulkan-capable GPU recommended (CPU works)
- Linux with [bubblewrap](https://github.com/containers/bubblewrap) for `run_python` (`sudo apt install bubblewrap`) — ohne diese Sandbox führt das Tool keinen Code aus
- Optional: Tavily API key for enhanced search

Install dependencies:
```bash
pip install -r requirements.txt
playwright install chromium
crawl4ai-setup   # optional, for deep web scraping
```

> `torch` wird nicht mehr gebraucht: die Embeddings erzeugt ChromaDB selbst (ONNX). Das Modell (~80 MB) lädt es beim ersten Gebrauch.

---

## License

MIT License — Copyright (c) 2026 bagueDev

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

---

## Links

- GitHub: [github.com/bagueDev](https://github.com/bagueDev)
- YouTube: [youtube.com/@bagueDev](https://youtube.com/@bagueDev)
