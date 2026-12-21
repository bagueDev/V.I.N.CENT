# Changelog – V.I.N.C.E.N.T.

## [1.13.2] – 2026-12-21 (Icon in der Taskleiste)

### Behoben
- **AppImage zeigt in GNOME das eigene Icon** statt eines Zahnrads (`StartupWMClass` im Menüeintrag).

---

## [1.13.1] – 2026-12-21 (MCP-Proxy für lokale Server)

### Behoben
- **„MCP Proxy“ erreicht wieder lokale MCP-Server.** Neuere llama.cpp-Builds (getestet mit b13043) lehnen im Proxy lokale Adressen ab („host is not a public address“). Der Launcher setzt jetzt `--ui-mcp-proxy-allow-private-urls`, wenn der Build das Flag kennt. Der Server lauscht dabei weiterhin nur auf `127.0.0.1`. Der Proxy kann damit auch Adressen im eigenen Netz erreichen.

---

## [1.13.0] – 2026-12-21 (MoE-Cache Turbo)

### Neu
- **Schalter „MoE-Cache (Turbo)“** im Abschnitt „Speculative · MoE · Router“, für MoE-Modelle mit einem Build, der `--moe-cache-mib` kennt (getestet mit b13043). Er ist standardmäßig aus und wird je Modell gemerkt. Beim Start setzt er CPU-MoE 99, Batch 2048, Ubatch 1024, `--moe-cache-mib`, `--fit off`, `--lazy-mode on`, `--load-mode mmap` und `-ot per_layer_token_embd=CPU`. Die eingestellten Felder bleiben unverändert, eigene Extra Flags haben Vorrang.
- **Cache-Größe „Auto“:** freier Grafikspeicher minus Bedarf minus 1 GB Reserve. Feste Größen sind ebenfalls wählbar.
- **Version sichtbar** im Fenstertitel der App, oben im Launcher und im Menüeintrag.

### Geändert
- Die Speicher-Prognose rechnet den MoE-Cache mit. Wenig freier RAM gilt mit Turbo als Warnung statt als Fehler, weil die Experten per `mmap` aus der Datei gelesen werden.

### Hinweise
- Gemessen mit Qwen4-35B-A3B (UD-IQ2_XS, MTP) auf einer RTX 3060 12 GB: Generierung 42–56 → 68–88 t/s, Prompt Processing bei 8k Token 472 → 1180 t/s, bei 64k Token 465 → 1092 t/s. Jeder Prompt lief dreimal, das begünstigt den Cache. Die Ausgabequalität wurde nicht gemessen.
- Mit RPC-Helfern und im Router-Modus hat der Schalter keine Wirkung.

---

## [1.12.0] – 2026-12-09 (App und RPC-Verbund)

### Neu
- **AppImage für Linux (x86_64):** Der Launcher läuft in einem eigenen Fenster, ohne Browser, ohne Python-Installation und ohne Terminal. Beim ersten Start führt ein **Einrichtungsassistent** durch die Wahl von `llama-server` und Modellordner. Er kann auch einen fertigen llama.cpp-Build (Vulkan oder CUDA, mit SHA-256-Prüfung) laden und einen Eintrag im Anwendungsmenü anlegen. Einstellungen liegen in `~/.config/vincent`, Daten in `~/.local/share/vincent`. Gebaut wird mit `packaging/build_appimage.sh`. Der Start aus dem Quellcode ändert sich nicht.
- **Chat und Launcher bleiben in der App erhalten:** Der Chat liegt als Ebene über dem Launcher. Wer zurück zum Launcher wechselt, behält Verlauf und Eingabe. Modell, Cache-Typen, Kontext, CPU-MoE und weitere Werte merkt sich die App über den Neustart. Der Chat-Verlauf selbst wird beim Schließen der App nicht gespeichert.
- **Rolle Host oder Helfer** (Schalter oben im Launcher), für llama.cpp-RPC über mehrere Rechner:
  - **Helfer:** startet `ggml-rpc-server` mit Build, Port, „nur LAN-Adresse“ oder „alle Netzwerke“ und Cache. Die Adresse für den Host steht zum Kopieren oben. Angezeigt werden der verbundene Host, GPU-Last, VRAM, Leistung, Temperatur, Lüfter und Netzwerk-Durchsatz. Modell-, Sampling- und Chat-Bereiche sind in dieser Rolle ausgeblendet.
  - **Host:** neuer Abschnitt **„RPC-Verbund“**. Helfer als `host:port` eintragen, „Helfer prüfen“ zeigt Erreichbarkeit und freien Speicher. Der Start setzt `--rpc` und `--device`, nicht erreichbare Helfer werden mit Meldung im Protokoll übersprungen. Die Befehlsvorschau und die Speicher-Prognose berücksichtigen die Helfer.
  - **Verteilung „Eigene GPU zuerst“** (Standard): Die eigene GPU wird bis auf 1 GB Reserve gefüllt, nur der Rest geht an die Helfer (`--tensor-split` wird beim Start berechnet). Alternativ „nach freiem Speicher“ (llama.cpp-Standard).
  - Host und Helfer beenden sich gegenseitig, weil sie sich denselben Grafikspeicher teilen.

### Geändert
- **`--cors-origins` passt zum Build.** Neuere llama.cpp-Builds (getestet mit b13043) erlauben mit `localhost` nur noch die eigene Adresse. Ohne Anpassung blieb der Chat des Launchers beim Build mit MCP Proxy mit einem 403 hängen. Der Launcher liest dafür die Hilfe des Builds und setzt die passende Liste.

### Hinweise
- RPC hat weder Passwort noch Verschlüsselung. Nur im eigenen Netz verwenden.
- Alle Rechner im Verbund brauchen **denselben llama.cpp-Build**.
- Ein Helfer bedient nur einen Host gleichzeitig. Ein Kabel ist deutlich besser als WLAN: Beim Laden gehen alle Modellteile über das Netz, beim Generieren zählt die Antwortzeit.
- Modelle mit ungewöhnlichen Formaten oder Attention-Maßen (z. B. MXFP4) können auf dem Vulkan-Weg eines Helfers sehr langsam laufen. Gängige Quantisierungen wie `Q4_K_*` liefen im Test gut.
- Die offiziellen CUDA-Builds von llama.cpp brauchen glibc 2.38 (Ubuntu 24.04 oder neuer). Auf älteren Systemen lädt der Assistent den Vulkan-Build.

---

## [1.11.6] – 2026-12-07 (Extra Flags)

### Geändert
- **„Extra Flags“ ist ein eigener Abschnitt** im Launcher und gilt bei jedem Sampling-Preset. Vorher erschien das Feld nur beim Preset „Custom“. Die Eingabe bleibt nach dem Neuladen erhalten.
- Die Flags stehen am Ende des Aufrufs, bei doppelten Angaben gewinnen sie. Die Absicherung bei MCP-Proxy und Tool-Flags lässt sich damit nicht überschreiben. Die Speicher-Prognose berücksichtigt sie nicht.

### Behoben
- Ein nicht geschlossenes Anführungszeichen in den Extra Flags wird gemeldet, bevor ein laufender Server beendet wird.
- Fehler beim Serverstart stehen jetzt auch im Protokoll.

---

## [1.11.5] – 2026-12-03 (Zeitlimit beim Scrapen)

### Behoben
- **`web_scrape` und `deep_scrape` haben ein Zeitlimit** (60 s bzw. 300 s, einstellbar in `config.json` mit `scrape_timeout` und `deep_scrape_timeout`). Ein hängender Crawl konnte den MCP-Server vorher beliebig lange blockieren. Beim Abbruch von `deep_scrape` gehen die bis dahin gelesenen Seiten verloren.

---

## [1.11.4] – 2026-12-03 (Vorlesen)

### Behoben
- **Vorlesen im Chat** liest den Denkprozess nicht mehr mit (`<think>`, Gemma- und gpt-oss-Markierungen, auch abgeschnitten).
- Code-Blöcke, auch nicht geschlossene, werden durch „Code im Chat.“ ersetzt.
- Emojis, Text-Smileys und Markdown-Zeichen (Überschriften, Listen, Fett/Kursiv, Tabellen, Zitate, Trennlinien) werden nicht mehr vorgelesen, Webadressen nur als „Link“.
- Vergleiche wie `a < b > c` gehen nicht mehr als vermeintliche HTML-Tags verloren.

---

## [1.11.3] – 2026-12-03 (Skills, schlankere Installation)

### Geändert
- **`use_skill` führt nur noch bei exaktem Keyword oder exakter ID aus.** Sonst nennt es bis zu drei ähnliche Skills. Vorher wurde immer der nächstliegende ausgeführt, auch wenn er nicht passte.
- **`list_skills`** zeigt das Keyword an.
- **Abhängigkeiten:** `sentence-transformers`, `transformers`, `triton` und `scikit-learn` sind aus `requirements.txt` gestrichen, `torch` wird nicht mehr gebraucht (rund 1,6 GB weniger). Die Embeddings erzeugt ChromaDB selbst mit demselben Modell. Bestehende Installationen funktionieren unverändert; die Pakete können mit `pip uninstall sentence-transformers transformers torch triton scikit-learn` entfernt werden.

### Behoben
- **`use_skill`** konnte nur fünf Tools ausführen, jetzt jedes registrierte. Passen die gespeicherten Argumente nicht, wird nichts ausgeführt.

---

## [1.11.2] – 2026-12-03 (Sicherheit)

### Sicherheit
- **MCP Proxy nur noch lokal:** Mit angehaktem „MCP Proxy“ (oder `--agent`/`--tools`) startet `llama-server` mit `--host 127.0.0.1 --cors-origins localhost`, auch wenn `server_host` oder eigene Flags etwas anderes sagen. Vorher konnten Geräte im LAN und fremde Webseiten über den Proxy die MCP-Tools erreichen. Ohne Proxy gilt weiter `server_host`.
- **`write_file`:** Ein vorbereiteter Symlink namens `datei.tmp` oder `datei.bak` konnte Dateien außerhalb der erlaubten Ordner überschreiben.
- **`create_diagram` (`save_to`) und `browser_screenshot`** prüfen jetzt den Pfad. Screenshots nur als `.png`/`.jpg`/`.jpeg`; relative Pfade gelten ab dem Arbeitsordner.

### Behoben
- **Schreib-Tools** löschen keine vorhandene `datei.tmp` mehr, behalten Dateirechte (z. B. ausführbare Skripte) und lassen Symlinks bestehen.
- **Sicherungen** heißen jetzt `datei.bak_<Zeitstempel>` und werden nie überschrieben; vorher blieb nur der vorletzte Stand. Schlägt die Sicherung fehl, wird nicht geschrieben. Alte Sicherungen werden nicht automatisch gelöscht.

---

## [1.11.1] – 2026-12-03 (MCP-Kleinigkeiten)

### Behoben
- **`vincent_status`** meldete fest 52 Tools und nannte ein nicht vorhandenes (`browser_snapshot`). Anzahl und Liste kommen jetzt aus den registrierten Tools.
- **Resource `vincent://tools`:** 9 Tools fehlten (u. a. `grep`, `run_command`, `get_memory`), `browser_snapshot` gab es nicht. Die Liste richtet sich jetzt nach den registrierten Tools.
- **`list_memory`** zeigt keine Projekt-Abschnitte aus dem RAG mehr, die Erinnerungen verdrängen konnten, sondern nur deren Anzahl.

---

## [1.11.0] – 2026-12-03 (Oberfläche aus der Mac-Version)

### Neu
- **Launcher:** aufklappbare Abschnitte mit Zusammenfassung im Kopf; Auf/Zu wird gemerkt.
- **Feste Aktionsleiste** unten mit Status, Speicher-Prognose und den Knöpfen Starten, Stoppen, Chat, Llama.
- Das Log klappt bei Fehlern und unerwartetem Serverende automatisch auf.
- **Chat:** aufklappbare Seitenleiste mit Zusammenfassungen, **Stopp-Knopf** für die laufende Antwort (bisheriger Text bleibt), gewählte Stimme wird gemerkt.

### Behoben
- „Leeren“ bricht eine laufende Antwort und das Vorlesen mit ab.
- Schmale Fenster: Chat und Verzeichniszeile brechen um, statt seitlich überzustehen.

---

## [1.10.0] – 2026-12-03 (Elemente aus der Mac-Version)

### Neu
- **Speicher-Prognose vor dem Laden** mit `llama-fit-params`: Grafikspeicher und RAM, Ergebnis passt / knapp / passt nicht, bei Bedarf Vorschlag für GPU-Layer und CPU-MoE zum Übernehmen.
- **GGUF-Erkennung:** Chat-Vorlage wird anhand der Architektur vorgewählt, bei Gemma der KV-Cache auf `f16` gestellt (änderbar), Sampling-Empfehlung des Modells angezeigt.
- **llama.cpp-Build wählbar:** weitere `llama*`-Ordner neben dem konfigurierten Build, oder eigene Liste über `llama_builds` in `config.json`.
- **Fremde und verwaiste `llama-server`** auf dem Port werden angezeigt und erst nach Rückfrage beendet.
- **`server_host`** in `config.json` (Standard `0.0.0.0`).
- Beim Neuladen der Seite wird ein laufender Server wieder als laufend angezeigt.

### Geändert
- Der Launcher bearbeitet Anfragen parallel, damit die Prognose die Statusanzeige nicht blockiert.

---

## [1.9.1] – 2026-12-03 (Launcher-Fixes)

### Behoben
- **`llama-server` blieb nach längerer Laufzeit stehen:** Der Launcher las das Log zu langsam aus, bis der Pipe-Puffer voll war. Ein eigener Thread liest es jetzt laufend.
- **Liste der Modell-Verzeichnisse** blieb leer (Route `/api/dirs` fehlte). `/api/mtp-models` antwortete dafür doppelt.
- **Stopp-Knopf:** Die Anfrage kam ohne JSON-Header und wurde mit 403 abgewiesen, `llama-server` lief weiter.
- Fehlermeldungen von `llama-server` erscheinen auch dann im Log, wenn er sofort wieder beendet wird. Die Anzeige behält die letzten 500 Zeilen.
- Stoppen, Neustart und Strg+C beenden `llama-server` nach 10 Sekunden hart, falls er nicht reagiert.

---

## [1.9.0] – 2026-11-27 (Projekt-RAG)

### Neu
- **`search_rag`:** durchsucht nur die geladenen Projektdateien und liefert ganze Abschnitte mit Datei und Abstand (Standard 8, höchstens 20 Treffer).

### Geändert
- **`add_project_to_rag`** lädt bis zu 500.000 Zeichen je Datei (vorher 5.000) und meldet gekürzte, übersprungene und fehlerhafte Dateien sowie das Erreichen von `max_files`.
- Beim erneuten Laden werden geänderte Dateien ersetzt, unveränderte bleiben. Gelöschte Dateien verschwinden erst mit `force_reload`.
- Binärdateien werden übersprungen und zählen nicht zu `max_files`.
- **`search_memory`** liefert keine Projektdateien mehr, damit sie Erinnerungen nicht verdrängen. Dafür gibt es `search_rag`. Erinnerungen werden jetzt exakt verglichen, weil der Näherungsindex neben vielen Projekt-Abschnitten im Test einzelne übergangen hat.

### Sicherheit
- `add_project_to_rag` folgt keinen Symlinks mehr aus dem erlaubten Bereich heraus und nimmt die `config.json` von V.I.N.C.E.N.T. (API-Keys) nicht auf.
- `force_reload` löscht den Index erst, wenn der Pfad geprüft ist.

---

## [1.8.2] – 2026-11-27 (Sandbox-Härtung)

### Sicherheit
- **`run_python`:** Ein `seccomp`-Filter verhindert, dass Code in der Sandbox eigene Namespaces anlegt (`unshare`, `setns`, `clone`). Damit lässt sich dort kein beschreibbares `tmpfs` mehr einhängen (Einschränkung aus 1.8.1). Ohne Filter wird kein Code ausgeführt.
- **Ausgabe** wird auch dann gekürzt, wenn der Code direkt in die Standardausgabe schreibt.
- **Voraussetzung:** Den Filter gibt es nur für x86_64 und ARM64, auf anderen Prozessoren wird kein Code ausgeführt. Getestet nur auf x86_64.
- **Weiter offen:** Der gesamte Speicherverbrauch der Sandbox ist nicht begrenzt (das Limit gilt je Prozess). Eine Sandbox ist keine virtuelle Maschine und schützt nicht gegen Lücken im Linux-Kernel.

---

## [1.8.1] – 2026-11-27 (MCP-Server)

### Fixes
- **`run_command`** war seit 1.7.0 defekt: Jeder erlaubte Befehl endete mit `name 'parts' is not defined`.
- **`patch_file`:** `start_line`, `end_line` und Inhalt sind Pflicht (vorher konnte ein unvollständiger Aufruf die erste Zeile löschen). Windows-Zeilenenden bleiben erhalten, jedes Backup bekommt einen eigenen Namen.

### Sicherheit
- **`run_command`:** Datei-Argumente müssen auch bei `ffmpeg` im erlaubten Bereich liegen; Netzwerk- und Sonderprotokolle sowie Shell-Operatoren werden abgelehnt (`command_guard.py`). `npx hyperframes` und `npx skills` bleiben unverändert erlaubt.
- **`run_python`** läuft in einer Sandbox mit [bubblewrap](https://github.com/containers/bubblewrap) (`code_guard.py`): Vom Rechner sind nur System und Python-Pakete lesbar, auf dem Rechner ist nichts beschreibbar, es gibt kein Netz, keine Umgebungsvariablen des Rechners und keine Sicht auf dessen Prozesse. Laufzeit, Speicher je Prozess, Zahl der Prozesse und Ausgabe sind begrenzt. Gedacht für reine Berechnungen.
- **Bekannte Einschränkung:** Der gesamte Speicherverbrauch der Sandbox ist nicht begrenzt. Code kann dort außerdem ein eigenes `tmpfs` im Arbeitsspeicher einhängen und darin schreiben. Das kann den Rechner vorübergehend ausbremsen; Dateien auf dem Rechner bleiben dabei unerreichbar. Eine Sandbox ist keine virtuelle Maschine und schützt nicht gegen Lücken im Linux-Kernel.
- **Neue Voraussetzung:** Linux mit `bubblewrap` (`sudo apt install bubblewrap`). Ohne sie wird kein Code ausgeführt.
- **Korrektur:** Die erste Fassung (Commit `7f4538f`) prüfte nur den Code und ließ sich umgehen. Sie sperrte Datei-, Netz- und Prozesszugriffe nicht zuverlässig, anders als dort beschrieben.

### Neu
- **`analyze_code`:** statische Analyse einer Python-Datei auf Refactoring-Kandidaten (`code_analyzer.py`).

---

## [1.8.0] – 2026-11-16 (Ordner-Browser & Icon)

### Launcher
- **Ordner-Browser** für Modell-Verzeichnisse: Button „Durchsuchen“ öffnet ein Overlay mit Schnellzugriffen (Home, `/media`, `/mnt`, `/`), Navigation durch Ordner und GGUF-Anzahl pro Ordner; „Diesen Ordner übernehmen“ fügt den Pfad hinzu (gilt wie bisher nur für die laufende Sitzung).
- Neuer Endpoint `GET /api/browse`: liefert nur Ordner und GGUF-Zähler (keine Dateiinhalte), blendet versteckte Ordner aus, localhost-only mit Origin-Check.
- **Favicon** im Launcher und im Chat (Data-URI, keine zusätzliche Datei nötig).
- Die Verzeichnisliste wird ohne `innerHTML` aufgebaut (Sonderzeichen in Ordnernamen können das HTML nicht mehr brechen).
- `VERSION`-Konstante im Launcher, Anzeige in der Startmeldung.

### Doku
- **App-Icon** „V.I.N.CENT by bagueDev“ (`assets/icon.png`, `assets/icon.ico`), in der README eingebunden.

---

## [1.7.0] – 2026-11-04 (Router-Modus)

### Launcher
- **Router-Modus** (Checkbox im UI): startet `llama-server` mit `--models-dir`, `--models-max` und `--models-preset`, statt ein einzelnes Modell zu laden. Modelle werden bei Bedarf geladen und gewechselt.
- **Max. gleichzeitige Modelle** (`--models-max`, Default 1, 0 = unbegrenzt) und optionales Preset-Feld (Pfad zu einer eigenen `modelfile.ini`).
- **`modelfile.ini` wird automatisch generiert**, wenn kein Preset angegeben ist: scannt alle `models_dir`-Pfade rekursiv und übernimmt die aktuellen UI-Einstellungen (Reasoning-Format, `n-cpu-moe`, Spec-Typ inkl. `spec-draft-n-max` und ngram-Parameter).
- **MTP-Erkennung:** neuer Endpoint `/api/mtp-models` listet `mtp-*.gguf` aus allen Modellordnern; der Spec-Typ wird passend vorgeschlagen. Warnung, wenn `draft-mtp` mit einem Draft-Modell ohne „mtp“ im Namen kombiniert wird.
- Status-Anzeige zeigt im Router-Modus „Router-Modus“ statt eines Modellnamens.
- Mehrere `models_dir`-Pfade werden durchgängig unterstützt (nicht nur der erste).

### MCP-Server
- **Self-Learning:** neuer `@_recorded`-Decorator zeichnet Tool-Aufrufe automatisch auf (Browser-, Skill-, Status- und Diagramm-Tools); Datei-Tools protokollieren Erfolg und Fehler.
- **`delete_file`:** Neuer Parameter `force`. Dateien oder Verzeichnisse über 1 MB werden nur mit `force=True` gelöscht.
- **Dateischreiben:** `write_file` schreibt atomar (Temp-Datei + `os.replace`), legt bei vorhandener Datei ein `.bak` an; der Chunk-Workaround für das JSON-Parser-Limit ist entfallen. `append_to_file` meldet nicht existierende Dateien verständlich.
- **`run_command`:** Prefix-Prüfung jetzt tokenbasiert statt per String-Prefix (verhindert Umgehung).
- **Browser-Subprocess:** 10-s-Timeout bei ausbleibender Antwort.
- Interner Wrapper `_is_path_allowed` entfernt, einzige Implementierung ist `is_path_allowed`.
- Backups bei Edit-Operationen mit Zeitstempel (`.bak_YYYYMMDD_HHMMSS`).

### Config / Doku
- `config.example.json`: `models_dir` als Liste von Pfaden.
- README: Abschnitt „Known Open Issues“. HANDBUCH: Vorlesen EN/DE (Stimmen Thorsten, Martin, Victoria).

---

## [1.5] – 2026-09 (Oktober-Stand)

### Security-Härtung
- Dateizugriff: Home-Verzeichnis nicht mehr pauschal erlaubt – nur noch `config.json` (`allowed_base` + `allowed_paths`); `~/.ssh`, `/etc/passwd`, `/tmp` u.ä. blockiert; doppelter Pfad-Check vereint.
- Prompt-Injection: alle 18 externen Tools markieren Fremd-Content als `[UNTRUSTED WEB]`; Fehlermeldungen bleiben lesbar.
- Memory-Vergiftung: auffällige Inhalte (`ignore previous`, Fake-System-Tags, Tool-Aufrufe) landen 30 Tage in Quarantäne (`review_quarantine`, `purge_memory`); Skill-Vorschläge zeigen volle Args, auffällige nur mit `force=True`.
- Netzwerk: Launcher (`:9999`) und MCP (`:8000`) nur localhost (Origin-Check, kein CORS-`*`); MCP-Port aus `config.json`; iPad (`:8080`) unverändert.
- `run_command`: `shlex.split()`, Pfad-Prüfung für `cat`/`ls`/`mkdir`, alle Aufrufe geloggt, Timeout 5–300 s.
- Fehlender `sys`-Import im Launcher ergänzt.

### Features
- CUDA-Sensoren (RTX 3060): GPU-Temp, Power, Fan %, Util, VRAM in Chat-Sidebar.
- GPT-OSS-Jinja-Fix (`gptoss_fixed.jinja`) für Claude-CLI-500er.
- CPU-MoE-Flag im Launcher (`--n-cpu-moe`, Default 15).
- UI-Grid-Overflow-Fix.
- Chat-TTS via Kokoro (`/api/tts`, satzweise, EN-only, Gradio `:7865`).

### Fixes
- Browser-navigate-Bug (`action`→`nav_action`, back/forward ohne URL); Playwright-Chromium nachinstalliert.
- MTP-Unterstützung im Launcher (`--spec-type draft-mtp`, optionales `-md`-Feld); Spec-Typ-Wahl (draft-mtp/draft/ngram/ngram-mod) + Auto-Erkennung von `mtp-<name>.gguf`.
- `models_dir` als String oder Liste.

### Unverändert
- Keine neuen Pflicht-Setup-Schritte, keine Cloud, keine Accounts.
- `config.json` abwärtskompatibel (`tavily_api_key` optional, `models_dir` als String oder Liste).

---

## [1.4-rc2] – 2026-08-07

## [1.4-rc2] – 2026-08-07

### llama.cpp b10295 Reasoning fix

- **Reasoning-Dropdown von `On/Off` auf `--reasoning-format` umgestellt** (`auto` / `deepseek` / `deepseek-legacy` / `none`, Default `deepseek`). Die alten Flags `--reasoning on/off` steuern in b10268+ das Parsing nicht mehr sauber – dadurch leckten rohe Reasoning-/Tool-Tags (` response`, `<tool_call>`, `<|im_start|>`/`<|im_end|>`) in den sichtbaren Chat-Output von Claude Code.
  - `deepseek` extrahiert Reasoning sauber nach `reasoning_content` und Tool-Calls als strukturierte `tool_calls`.
- **Verifiziert gegen `llama-b10295`** mit `Qwen3.5-9B-Q4_K_M.gguf` und `gemma-4-E4B-it-Q5_K_M.gguf`: strukturierte `tool_calls` + leeres `content`, keine gelachten Tags.
- Template-Wahl (`Default` / `Qwen CLI FIX` / `Gemma CLI FIX`) bleibt als optionaler `--jinja`-Fallback erhalten, wird aber nicht mehr erzwungen.

---

## [1.4-rc1] – 2026-07-28

Release-Fokus: Self-Learning system sinnvoll gemacht + toter Code beseitigt.

### Self-Learning überarbeitet

Das alte System hat automatisch Skills erstellt – oft Unsinn (z.B. "3× hackernews_trending"). Das neue System schlägt Kandidaten vor, aber **kein Skill wird ohne Bestätigung angelegt**.

- **Threshold 3 → 6:** Erst nach 6 gleichen Aufrufen wird ein Muster als Kandidat vorgeschlagen (vorher 3 → zu viel Rauschen).
- **Skill-Kandidaten-Whitelist:** Nur Trends/Search/Web-Tools (`browser_open`, `google_trends`, `tavily_search`, etc.) werden überhaupt als Kandidaten in Betracht gezogen. Datei-/Code-Tools sind bewusst ausgeschlossen – zu variabel, ergeben keine sinnvollen Skills.
- **Separate Vorschlags-Collection:** Neue ChromaDB-Collection `jarvis_skill_suggestions` speichert Kandidaten. Erst `approve_skill(id)` macht sie zu echten Skills in `jarvis_skills`.
- **Neue Tools:**
  - `review_learned_patterns()` – Zeigt alle offenen Skill-Vorschläge
  - `approve_skill(pattern_id)` – Bestätigt einen Vorschlag und erstellt den Skill
  - `reject_skill(pattern_id)` – Verwirft einen Vorschlag

### Aufgeräumt

- **Async-Referenzblock komplett entfernt** (~162 Zeilen): `async def _async_browser_open` (inkl. Duplikat), `_async_browser_snapshot`, `_async_structured_snapshot`, `_async_browser_click`, `_async_auto_click`, `_async_browser_type`, `_async_browser_screenshot`, `_async_browser_navigate` – nie verbundener Referenzcode.
- **`_deprecated_navigate`** entfernt – Wrapper, nirgends aufgerufen.
- **`_sync_browser_close`** entfernt – wird nicht genutzt.
- **`_sync_browser_snapshot`** entfernt – wird nicht genutzt.

---

## [1.1.0-rc1] – 2026-07-24/25

### Sicherheit

- **`run_python` isoliert:** Führt Code jetzt in einem separaten `multiprocessing.Process` statt direkt im Hauptprozess aus. Neue Hilfsfunktion `_exec_in_process` übernimmt `exec()` inklusive korrektem `redirect_stdout`. Harter 10-Sekunden-Timeout verhindert, dass Endlosschleifen den Server blockieren.
  - Behebt zusätzlich einen Funktions-Bug: `print()`-Ausgaben landeten vorher nie im zurückgegebenen Output (`io.StringIO()` wurde nie mit `redirect_stdout` verbunden).
  - Der bisherige String-Blocklist-Check (`forbidden = ["import os", ...]`) entfernt – war durch simple Umgehungen (`__import__`, String-Konkatenation) wirkungslos und ist durch die Prozessisolation ersetzt.

- **`run_command`-Whitelist verschärft:** `_SAFE_COMMANDS` bereinigt – Interpreter-Prefixe (`python3`, `python`, `node`, `npm`, `pip`) und `rm` entfernt, da diese als Prefix-Whitelist praktisch unbeschränkten Code-/Dateizugriff erlaubten. Verbleibend: `npx hyperframes`, `npx skills` (+ `--yes`-Varianten), `ffmpeg`, `ls`, `cat`, `mkdir`.

- **SSRF-Schutz für Browser-Navigation:** Neue Funktion `_is_safe_url()` prüft Schema (nur `http`/`https`) und löst den Hostnamen auf, um private/interne IP-Adressen zu blocken (schützt u. a. vor Zugriffen auf `169.254.169.254`, `127.0.0.1`, private Netzbereiche). In `_ensure_url()` eingebaut, wirft `ValueError` bei unsicheren URLs. Alle Aufrufer (`_sync_browser_open`, `_sync_browser_navigate`) fangen das jetzt mit `try/except` ab.

### Aufgeräumt (toter Code + Duplikate entfernt)

Datei um insgesamt **290 Zeilen** geschrumpft (3160 → 2870). Bereinigt wurden:

- **Async-Referenzblock komplett entfernt** (162 Zeilen): `async def _async_browser_open` (inkl. Duplikat), `_async_browser_snapshot`, `_async_structured_snapshot`, `_async_browser_click`, `_async_auto_click`, `_async_browser_type`, `_async_browser_screenshot`, `_async_browser_navigate` – nie verbundener Referenzcode, Browser-System arbeitet komplett synchron via subprocess.
- **`_deprecated_navigate`** entfernt – Wrapper zu `_sync_browser_navigate`, nirgends aufgerufen.
- **`_sync_browser_close`** entfernt – wird nicht genutzt (Tabs werden über `browser_close_tab`-Tool geschlossen).
- **`_sync_browser_snapshot`** entfernt – wird nicht genutzt (`browser_snapshot`-Tool nutzt `structured_snapshot` direkt).

- `_sync_browser_navigate` (2× → 1×)
- `browser_search_products` (2× → 1×, dabei das bessere `_record_tool_call`-Logging aus der toten Kopie in die aktive Version übernommen statt verloren zu geben)
- `_deprecated_snapshot` (3 Generationen → komplett entfernt, inkl. der zugehörigen `_sync_browser_snapshot`-Implementierung, die dadurch verwaist war)
- `_deprecated_structured` (3 Generationen → komplett entfernt; die mittlere Generation war zudem defekt, referenzierte eine nicht existierende Variable `url`)
- `_deprecated_click`, `_deprecated_auto_click`, `_deprecated_type`, `_deprecated_screenshot` (je 2× → 1×)
- `browser_navigate` (Tool-Ebene, 2× → 1×)
- `browser_screenshot` (Tool-Ebene, 2× → 1×; die bessere Version mit `filepath`/`path`-Kompatibilität blieb erhalten)
- `_sync_structured_snapshot`, `_sync_browser_click` (je 2× → 1×, beide weiterhin aktiv genutzte Implementierungen)

### Neue Funktionalität

- **`get_memory(memory_id)`** hinzugefügt – ruft den vollständigen, ungekürzten Inhalt einer einzelnen Erinnerung per ID ab. Bisher gab es nur `list_memory`/`search_memory`, die den Inhalt auf 100 Zeichen kürzen.

### Bugfix

- **ID-Anzeige in `list_memory` korrigiert:** Die Zeile `mem_id[:20]...` hängte immer ein `...` an die ID an, unabhängig davon, ob die ID (immer exakt 16 Zeichen: `mem_` + 12 Hex-Zeichen) überhaupt gekürzt wurde. Das führte dazu, dass beim Weiterreichen der augenscheinlich „gekürzten“ ID an `get_memory` bzw. `delete_memory` die drei Punkte mit übergeben wurden und die ID dadurch nie gefunden wurde. Fix: `(ID: {mem_id})` ohne Kürzung und ohne `...`-Suffix. Behebt damit den Abruf über `get_memory` **und** das Löschen über `delete_memory` gleichermaßen, da beide vom selben Anzeigefehler betroffen waren.

### Bekannt, noch offen

- `run_command` nutzt weiterhin `cmd_str.split()` statt `shlex.split()` – kein Escaping/Quoting-Handling.
- `_is_path_allowed()` ist doppelt definiert (Zeile 69 mit `ALLOWED_PATHS`, Zeile 1343 mit `config.json`). Die zweite überschreibt die erste – alte Version ist toter Code.
- `web_scrape` / `deep_scrape` laufen weiterhin ohne Zeit-/Ressourcenlimit (kein Sicherheitsrisiko mehr seit SSRF-Fix, aber ein hängender Crawl kann den Server länger blockieren).
- Status-Endpoint zeigt einen hartkodierten `"tools_count": 52` an, der nicht mit der echten Anzahl übereinstimmte.
