#!/usr/bin/env python3
"""
bagueDEV_Launcher — startet llama-server mit Web-UI + Chat
Nutzung: python3 bagueDEV_Launcher.py
Entwickelt bei bagueDev
  GitHub: https://github.com/bagueDev
  YouTube: https://youtube.com/@bagueDev
"""

import base64
import http.server
import json
import os
import re
import shlex
import tempfile
import tarfile
import shutil
import hashlib
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections import deque
from pathlib import Path

# ── Konfiguration aus config.json ────────────────────────────
LAUNCHER_DIR = os.path.dirname(os.path.abspath(__file__))
# App-Modus (AppImage, siehe vincent_app.py): Programmordner ist schreibgeschützt
APP_MODE = bool(os.environ.get("VINCENT_HOME"))
CONFIG_DIR = os.environ.get("VINCENT_HOME") or LAUNCHER_DIR
DATA_DIR = os.environ.get("VINCENT_DATA") or CONFIG_DIR
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

def _load_config():
    defaults = {
        "llama_server": os.path.join(LAUNCHER_DIR, "llama-server"),
        "llama_cpp_dir": os.path.join(LAUNCHER_DIR, "llama.cpp"),
        "models_dir": os.path.join(LAUNCHER_DIR, "models"),
        "launcher_port": 9999,
        "server_port": 8080,
        "server_host": "0.0.0.0",
    }
    if APP_MODE:    # auf fremden Rechnern nicht ungefragt ins LAN; Einrichtung füllt den Rest
        defaults.update({"llama_server": "", "llama_cpp_dir": DATA_DIR,
                         "models_dir": os.path.join(DATA_DIR, "models"), "server_host": "127.0.0.1"})
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
            defaults.update(cfg)
    except FileNotFoundError:
        if APP_MODE:
            return defaults
        print(f"❌ config.json nicht gefunden unter: {CONFIG_PATH}")
        print("   ℹ️  Kopiere config.example.json nach config.json und passe die Pfade an.")
        sys.exit(1)
    except:
        pass
    return defaults

_cfg = _load_config()
LLAMA_CPP_DIR = _cfg["llama_cpp_dir"]
VERSION = "1.13.2"
LLAMA_SERVER = _cfg["llama_server"]
_raw_models = _cfg["models_dir"]
DEFAULT_MODELS = _raw_models if isinstance(_raw_models, list) else [_raw_models]
LAUNCHER_PORT = _cfg["launcher_port"]
SERVER_PORT = _cfg["server_port"]
SERVER_HOST = _cfg["server_host"]
ALLOWED_ORIGINS = {
    "http://localhost:%d" % LAUNCHER_PORT,
    "http://127.0.0.1:%d" % LAUNCHER_PORT,
}
# ──────────────────────────────────────────────────────────────

def _is_origin_allowed(handler):
    origin = handler.headers.get("Origin", "")
    if not origin:
        ref = handler.headers.get("Referer", "")
        if not ref:
            return True
        origin = ref.split("/", 3)[:3]
        origin = "/".join(origin) if len(origin) == 3 else ""
        if not origin:
            return True
    return origin in ALLOWED_ORIGINS

def _cors_headers(handler):
    origin = handler.headers.get("Origin", "")
    if origin in ALLOWED_ORIGINS:
        handler.send_header("Access-Control-Allow-Origin", origin)
        handler.send_header("Vary", "Origin")

server_process = None
_current_model = ""
proc_lock = threading.Lock()
# Neue Logzeilen des laufenden llama-server, /api/status holt sie ab
server_log = deque(maxlen=200)


def _drain_stderr(proc, lines):
    """Liest stderr laufend leer, sonst bleibt llama-server stehen, sobald der Pipe-Puffer voll ist."""
    try:
        for raw in iter(lambda: proc.stderr.readline(65536), b""):
            line = raw.decode(errors="replace").rstrip()
            if line:
                lines.append(line)
    except (OSError, ValueError):
        pass


def _stop_process(proc, timeout=10):
    """Beendet llama-server, nach Ablauf der Wartezeit hart."""
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


# ── llama.cpp-Builds ─────────────────────────────────────────
def _find_builds():
    """Der Build aus config.json, dazu weitere llama*-Ordner daneben. "llama_builds":
    {"Name": "/pfad/llama-server"} in config.json ersetzt die automatische Suche."""
    server = os.path.expanduser(LLAMA_SERVER)
    bindir = os.path.dirname(os.path.abspath(server))
    own_build = bindir.endswith(os.path.join("build", "bin"))
    root = os.path.dirname(os.path.dirname(bindir)) if own_build else bindir
    manual = _cfg.get("llama_builds")
    items = []
    if isinstance(manual, dict):
        items = [(str(k), os.path.expanduser(str(v))) for k, v in manual.items()]
    if not any(os.path.isfile(v) for _, v in items):
        items = [(os.path.basename(root) or "Standard", server)]
        parent = os.path.dirname(root)
        try:
            names = sorted(os.listdir(parent), reverse=True)
        except OSError:
            names = []
        for name in names:
            if not name.lower().startswith("llama") or os.path.join(parent, name) == root:
                continue
            for cand in (os.path.join(parent, name, "build", "bin", "llama-server"),
                         os.path.join(parent, name, "llama-server")):
                if os.path.isfile(cand):
                    items.append((name, cand))
                    break
    builds = []
    for index, (name, path) in enumerate(items):
        if not os.path.isfile(path):
            continue
        folder = os.path.dirname(os.path.abspath(path))
        if folder.endswith(os.path.join("build", "bin")):
            folder = os.path.dirname(os.path.dirname(folder))
        if os.path.abspath(path) == os.path.abspath(server):
            folder = LLAMA_CPP_DIR
        builds.append({"name": name, "server": path, "root": folder})
    return builds


BUILDS = _find_builds()


def _build_for(name):
    for build in BUILDS:
        if build["name"] == name:
            return build
    return BUILDS[0] if BUILDS else {"name": "", "server": LLAMA_SERVER, "root": LLAMA_CPP_DIR}


# ── GGUF-Kopf ────────────────────────────────────────────────
_GGUF_FIXED = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?",
               10: "<Q", 11: "<q", 12: "<d"}
_gguf_cache = {}


def gguf_metadata(path):
    """Einfache Werte aus dem GGUF-Kopf; Listen werden übersprungen. {} bei Fehlern."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return {}
    if not os.path.isfile(path):
        return {}
    key = (path, st.st_mtime, st.st_size)
    if key in _gguf_cache:
        return _gguf_cache[key]

    def rd(f, fmt):
        size = struct.calcsize(fmt)
        data = f.read(size)
        if len(data) != size:
            raise ValueError("GGUF-Kopf unvollständig")
        return struct.unpack(fmt, data)[0]

    def skip(f, n):
        if n > st.st_size:
            raise ValueError("GGUF-Länge unplausibel")
        f.seek(n, 1)

    def value(f, vtype, depth=0):
        if vtype in _GGUF_FIXED:
            return rd(f, _GGUF_FIXED[vtype])
        if vtype == 8:
            n = rd(f, "<Q")
            if n > 1 << 16:
                skip(f, n)
                return None
            return f.read(n).decode("utf-8", errors="replace")
        if vtype == 9 and depth < 4:
            etype, count = rd(f, "<I"), rd(f, "<Q")
            if count > st.st_size:
                raise ValueError("GGUF-Liste unplausibel")
            if etype in _GGUF_FIXED:
                skip(f, struct.calcsize(_GGUF_FIXED[etype]) * count)
            elif etype == 8:
                for _ in range(count):
                    skip(f, rd(f, "<Q"))
            else:
                for _ in range(count):
                    value(f, etype, depth + 1)
            return None
        raise ValueError("Unbekannter GGUF-Typ")

    meta = {}
    try:
        with open(path, "rb", buffering=1 << 20) as f:
            if f.read(4) != b"GGUF" or rd(f, "<I") < 2:
                return {}
            rd(f, "<Q")                                     # Anzahl Tensoren
            for _ in range(min(rd(f, "<Q"), 4096)):
                n = rd(f, "<Q")
                if n > 1 << 16:
                    raise ValueError("Schlüssel zu lang")
                name = f.read(n).decode("utf-8", errors="replace")
                v = value(f, rd(f, "<I"))
                if v is not None:
                    meta[name] = v
    except (OSError, ValueError, struct.error):
        return {}
    _gguf_cache[key] = meta
    return meta


def template_for_arch(arch):
    """Passende Fix-Vorlage zur Architektur, '' = Vorlage aus dem GGUF."""
    if arch.startswith("gemma4"):
        return "gemma"
    if arch.startswith("qwen3"):
        return "qwen"
    if arch in ("gpt-oss", "gptoss"):
        return "gptoss"
    return ""


def model_info(path):
    meta = gguf_metadata(path)
    arch = str(meta.get("general.architecture") or "").lower()
    sampling = {}
    for key, name in (("temp", "temp"), ("top_p", "top_p"), ("top_k", "top_k"),
                      ("min_p", "min_p"), ("penalty_repeat", "repeat")):
        v = meta.get("general.sampling." + key)
        if isinstance(v, (int, float)):
            sampling[name] = round(v, 3)
    experts = meta.get(arch + ".expert_count")
    return {"ok": bool(meta), "arch": arch, "template": template_for_arch(arch), "sampling": sampling,
            "ctx_train": meta.get(arch + ".context_length"),
            "experts": experts if isinstance(experts, int) and experts > 0 else None}


# ── Speicher-Prognose (llama-fit-params) ─────────────────────
FIT_TIMEOUT = 90
FIT_MARGIN_MB = 1024        # Reserve wie llama.cpp (--fit-target)
FIT_RAM_RESERVE_MB = 2048   # so viel RAM soll dem System bleiben
_CACHE_TYPES = ("q4_0", "q5_0", "q8_0", "f16")
_fit_lock = threading.Lock()
_running_fit = None         # Einstellungen des selbst gestarteten Servers (None: Router oder keiner)
_FIT_DEVICE_RE = re.compile(
    r"\|\s+-\s+(?P<name>.+?)\s+\|\s*(?P<total>-?\d+)\s*=\s*(?P<free>-?\d+)\s*\+\s*\(\s*(?P<self>-?\d+)\s*="
    r"\s*(?P<model>-?\d+)\s*\+\s*(?P<context>-?\d+)\s*\+\s*(?P<compute>-?\d+)\s*\)")
_FIT_HOST_RE = re.compile(
    r"\|\s+-\s+Host\s+\|\s*(?P<self>-?\d+)\s*=\s*(?P<model>-?\d+)\s*\+\s*(?P<context>-?\d+)\s*\+"
    r"\s*(?P<compute>-?\d+)")


# ── MoE-Cache (Turbo): Experten im RAM, die meistgenutzten im Grafikspeicher ──
TURBO_N_CPU_MOE, TURBO_BATCH, TURBO_UBATCH = 99, 2048, 1024
TURBO_MIN_MB, TURBO_MAX_MB = 1024, 32768
_help_cache = {}


def build_supports(build, flag):
    """Kennt der llama-server dieses Builds den Schalter (laut --help)?"""
    server = build["server"]
    try:
        key = (server, os.stat(server).st_mtime)
        if key not in _help_cache:
            r = subprocess.run([server, "--help"], capture_output=True, text=True, errors="replace", timeout=30)
            _help_cache[key] = r.stdout + r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return False
    return flag in _help_cache[key]


def moe_cache_supported(build):
    return build_supports(build, "--moe-cache-mib")


def turbo_request(body, build):
    """(Größe oder "auto", "") wenn der Turbo gelten soll, sonst (None, Grund). Grund "" = ausgeschaltet."""
    if not body.get("moe_turbo"):
        return None, ""
    if body.get("router_mode"):
        return None, "im Router-Modus ohne Wirkung"
    if rpc_addresses(body.get("rpc_servers", [])):
        return None, "mit RPC-Helfern ohne Wirkung"
    if not model_info(str(body.get("model", ""))).get("experts"):
        return None, "das Modell ist kein MoE-Modell"
    if not moe_cache_supported(build):
        return None, "dieser Build kennt --moe-cache-mib nicht"
    size = str(body.get("moe_cache", "auto"))
    if size.isdigit():
        return max(TURBO_MIN_MB, min(TURBO_MAX_MB, int(size))), ""
    return "auto", ""


def turbo_auto_mb(p, own_mb=0):
    """Größter Cache, der neben dem Modell noch FIT_MARGIN_MB frei lässt (512er-Schritte), sonst 0."""
    table, _, draft_mb = _fit_run(dict(p, cache_mib=0))
    if table is None or not table["devices"]:
        return 0
    devs = table["devices"]
    free = min(sum(d["total"] for d in devs), sum(d["free"] for d in devs) + own_mb)
    spare = free - sum(d["self"] for d in devs) - draft_mb - FIT_MARGIN_MB
    size = min(TURBO_MAX_MB, spare // 512 * 512)
    return size if size >= TURBO_MIN_MB else 0


def turbo_flags(mib):
    """Die am 21.12.2026 mit Qwen4 gemessene Kombination (CPU-MoE und Batch setzt der Aufrufer)."""
    return ["--moe-cache-mib", str(mib), "--fit", "off", "--lazy-mode", "on", "--load-mode", "mmap",
            "-ot", "per_layer_token_embd=CPU"]


def _fit_params(body):
    """Prüft die Angaben aus der Oberfläche. ValueError bei Unsinn."""
    model = str(body.get("model", ""))
    if not model.lower().endswith(".gguf") or not os.path.isfile(model):
        raise ValueError("Modelldatei nicht gefunden")
    try:
        p = {"build": _build_for(body.get("build", "")), "model": model,
             "ctx": int(body.get("ctx_size", 4096)), "batch": int(body.get("batch_size", 512)),
             "ubatch": int(body.get("ubatch_size", 64)), "ngl": int(body.get("ngl", 99)),
             "n_cpu_moe": max(0, int(body.get("n_cpu_moe", 15))) if body.get("cpu_moe") else 0,
             "flash": "on" if body.get("flash_attn", True) else "auto", "draft": "",
             "rpc": rpc_addresses(body.get("rpc_servers", [])), "dist": body.get("rpc_dist", "gpu")}
    except (TypeError, ValueError):
        raise ValueError("Ungültige Zahl in den Einstellungen")
    size, p["turbo_note"] = turbo_request(body, p["build"])
    p["turbo"], p["cache_mib"] = size, size if isinstance(size, int) else 0
    if size:
        p.update(n_cpu_moe=TURBO_N_CPU_MOE, batch=TURBO_BATCH, ubatch=TURBO_UBATCH)
    p["devs"] = (local_devices(p["build"]) + ["RPC%d" % i for i in range(len(p["rpc"]))]) if p["rpc"] else []
    for key in ("cache_type_k", "cache_type_v"):
        v = body.get(key, "q4_0")
        if v not in _CACHE_TYPES:
            raise ValueError("Unbekannter Cache-Typ")
        p[key] = v
    if body.get("spec_type", "none") != "none":
        p["draft"] = str(body.get("model_draft", ""))
    return p


def _fit_command(binary, p, split=None):
    cmd = [binary, "-m", p["model"], "-c", str(p["ctx"]), "-ctk", p["cache_type_k"],
           "-ctv", p["cache_type_v"], "-fa", p["flash"], "-b", str(p["batch"]), "-ub", str(p["ubatch"])]
    if p.get("cache_mib"):
        cmd += ["--moe-cache-mib", str(p["cache_mib"])]
    if p.get("rpc"):
        cmd += ["--rpc", ",".join(p["rpc"]), "-dev", ",".join(p["devs"])]   # --rpc vor -dev, sonst fehlt RPC0
        if split:
            cmd += ["-ts", ",".join(str(x) for x in split)]
    return cmd


def gpu_first_split(binary, p):
    """--tensor-split, das die eigene GPU zuerst füllt (bis auf FIT_MARGIN_MB Reserve) und nur den Rest
    nach freiem Speicher auf die Helfer legt. llama.cpp verteilt sonst allein nach freiem Speicher, auch
    wenn die eigene GPU deutlich schneller ist. Anteile in Prozent (eigene GPU zuerst) oder None."""
    if not p.get("rpc") or p.get("dist", "gpu") != "gpu" or len(p["devs"]) != len(p["rpc"]) + 1:
        return None
    cmd = _fit_command(binary, p) + ["-ngl", str(p["ngl"]), "-fit", "off", "-v"]
    if p["n_cpu_moe"]:
        cmd += ["--n-cpu-moe", str(p["n_cpu_moe"])]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=FIT_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    table = _fit_breakdown(r.stderr)
    if not table or len(table["devices"]) != len(p["devs"]):
        return None
    devs = table["devices"]
    own, helpers = devs[0], devs[1:]
    layered = sum(d["model"] + d["context"] for d in devs)
    if layered <= 0:
        return None
    cap = min(own["total"], own["free"]) - FIT_MARGIN_MB - own["compute"]
    f = max(0.0, min(1.0, cap / layered))
    free = [max(d["free"], 1) for d in helpers]
    return [round(f * 100, 1)] + [round((1 - f) * 100 * x / sum(free), 1) for x in free]


def _fit_breakdown(text):
    """Erste Tabelle "memory breakdown" der Ausgabe = Prognose für genau diese Einstellungen."""
    devices, host, started = [], None, False
    for line in text.splitlines():
        if "memory breakdown" in line:
            if started:
                break
            started = True
            continue
        if not started:
            continue
        m = _FIT_HOST_RE.search(line)
        if m:
            host = {k: int(v) for k, v in m.groupdict().items()}
            break
        m = _FIT_DEVICE_RE.search(line)
        if m:
            d = m.groupdict()
            devices.append({"name": d.pop("name"), **{k: int(v) for k, v in d.items()}})
    if not devices and host is None:
        return None
    return {"devices": devices, "host": host or {"self": 0, "model": 0, "context": 0, "compute": 0}}


def _fit_run(p):
    """Ein Trockenlauf mit genau diesen Einstellungen: (Tabelle, Fehlertext, Draft in MB)."""
    binary = os.path.join(os.path.dirname(os.path.realpath(p["build"]["server"])), "llama-fit-params")
    if not os.path.isfile(binary):
        return None, "llama-fit-params fehlt in diesem Build", 0
    cmd = _fit_command(binary, p, gpu_first_split(binary, p)) + ["-ngl", str(p["ngl"]), "-v"]
    if p["n_cpu_moe"]:
        cmd += ["--n-cpu-moe", str(p["n_cpu_moe"])]
    draft_mb = os.path.getsize(p["draft"]) // 1048576 if p["draft"] and os.path.isfile(p["draft"]) else 0
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=FIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "Prognose dauerte zu lange", draft_mb
    except OSError as e:
        return None, "llama-fit-params nicht startbar: %s" % e, draft_mb
    table = _fit_breakdown(r.stderr)
    if table is None:
        tail = (r.stderr.strip().splitlines() or [""])[-1]
        return None, "Keine Prognose: " + tail[-200:], draft_mb
    return table, "", draft_mb


def _meminfo_mb(path, key):
    try:
        with open(path) as f:
            for line in f:
                if line.startswith(key + ":"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def fit_check(p):
    """Passt das Modell in VRAM und RAM? status: ok / warn / fail / unknown."""
    with _fit_lock:
        proc, running = server_process, _running_fit
        own = proc is not None and proc.poll() is None
        notes, status, vram, own_vram = [], "ok", None, 0
        # Der eigene Server wird beim Start beendet: seinen geschätzten Bedarf wieder gutschreiben
        if own and running:
            old, _, old_draft = _fit_run(running)
            if old:
                own_vram = sum(d["self"] for d in old["devices"]) + old_draft
        if p.get("turbo") == "auto":
            p = dict(p, cache_mib=turbo_auto_mb(p, own_vram))
        table, error, draft_mb = _fit_run(p)
        if table is None:
            return {"status": "unknown", "error": error}
        devices = table["devices"]
        if devices:
            total = sum(d["total"] for d in devices)
            free = sum(d["free"] for d in devices)
            free = min(total, free + own_vram)
            if (own and not own_vram) or (not own and foreign_llama_server(SERVER_PORT)):
                notes.append("Ein laufender llama-server belegt Speicher, der hier als belegt zählt")
            need = sum(d["self"] for d in devices) + draft_mb
            vram = {"name": ", ".join(d["name"] for d in devices), "need_mb": need, "free_mb": free,
                    "total_mb": total, "draft_mb": draft_mb, "own_mb": own_vram,
                    "model_mb": sum(d["model"] for d in devices),
                    "context_mb": sum(d["context"] for d in devices),
                    "compute_mb": sum(d["compute"] for d in devices)}
            if need > free:
                status = "fail"
                notes.insert(0, "Mehr als im Grafikspeicher frei ist")
            elif free - need < FIT_MARGIN_MB:
                status = "warn"
                notes.insert(0, "Weniger als 1 GB Reserve im Grafikspeicher")
        ram = None
        available = _meminfo_mb("/proc/meminfo", "MemAvailable")
        if available is not None:
            if own:
                available += _meminfo_mb("/proc/%d/status" % proc.pid, "RssAnon") or 0
            need_ram = table["host"]["self"] + (0 if devices else draft_mb)
            ram = {"need_mb": need_ram, "free_mb": available,
                   "total_mb": _meminfo_mb("/proc/meminfo", "MemTotal")}
            if p.get("cache_mib") and available < need_ram <= (ram["total_mb"] or 0):
                # Turbo lädt per mmap: die Experten bleiben Teil der Datei, der Kernel kann sie freigeben
                status = "warn" if status == "ok" else status
                notes.append("RAM knapp: Experten werden teils von der Platte nachgeladen")
            elif need_ram > available:
                status = "fail"
                notes.append("Mehr als im Arbeitsspeicher verfügbar ist")
            elif need_ram > available - FIT_RAM_RESERVE_MB:
                status = "warn" if status == "ok" else status
                notes.append("Wenig Arbeitsspeicher übrig")
        if p.get("turbo"):
            notes.append("MoE-Cache %d MiB" % p["cache_mib"] if p["cache_mib"]
                         else "MoE-Cache: zu wenig Grafikspeicher, Start ohne Turbo")
        elif p.get("turbo_note"):
            notes.append("MoE-Cache: " + p["turbo_note"])
        res = {"status": status, "vram": vram, "ram": ram, "notes": notes, "suggestion": None}
        if vram and vram["need_mb"] + FIT_MARGIN_MB > vram["free_mb"] and not own and not p.get("turbo"):
            # llama.cpp selbst verteilen lassen: ohne -ngl, Reserve inklusive Draft-Modell
            binary = os.path.join(os.path.dirname(os.path.realpath(p["build"]["server"])), "llama-fit-params")
            try:
                r = subprocess.run(_fit_command(binary, p) + ["--fit-target", str(FIT_MARGIN_MB + draft_mb)],
                                   capture_output=True, text=True, errors="replace", timeout=FIT_TIMEOUT)
                m = re.search(r"-ngl\s+(\d+)", r.stdout)
                if r.returncode == 0 and m:
                    layers = set(re.findall(r"blk\\\.(\d+)\\\.", r.stdout))
                    res["suggestion"] = {"ngl": int(m.group(1)), "n_cpu_moe": len(layers) or None}
            except (subprocess.TimeoutExpired, OSError):
                pass
        return res


# ── RPC: Helfer (ggml-rpc-server) und Host (--rpc) ────────────
RPC_DEFAULT_PORT = 50052
helper_process = None
helper_log = deque(maxlen=200)
_helper_info = {}
_RPC_ADDR_RE = re.compile(r"^[A-Za-z0-9.\-]+:\d{1,5}$")
_devices_cache = {}


def rpc_server_binary(build):
    """ggml-rpc-server aus demselben Build (liegt neben llama-server) oder None."""
    bindir = os.path.dirname(os.path.realpath(build["server"]))
    for name in ("ggml-rpc-server", "rpc-server"):
        cand = os.path.join(bindir, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def rpc_addresses(raw):
    """Liste "host:port" aus Text oder Liste; ohne Port gilt 50052. Ungültiges fällt weg."""
    items = raw if isinstance(raw, list) else re.split(r"[\s,;]+", str(raw or ""))
    out = []
    for it in items:
        it = str(it).strip()
        if not it:
            continue
        if ":" not in it:
            it += ":%d" % RPC_DEFAULT_PORT
        if _RPC_ADDR_RE.match(it) and it not in out:
            out.append(it)
    return out


def tcp_reachable(addr, timeout=2.0):
    host, port = addr.rsplit(":", 1)
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def local_devices(build):
    """Namen der eigenen GPUs des Builds (z. B. CUDA0), ohne RPC-Geräte. Pro Build gemerkt."""
    key = build["server"]
    if key not in _devices_cache:
        try:
            r = subprocess.run([build["server"], "--list-devices"], capture_output=True, text=True,
                               errors="replace", timeout=30)
            out = r.stdout + r.stderr
        except (subprocess.TimeoutExpired, OSError):
            return []
        _devices_cache[key] = [m.group(1) for m in re.finditer(r"^\s+([A-Za-z]+\d+):\s", out, re.M)
                               if not m.group(1).startswith("RPC")]
    return _devices_cache[key]


def rpc_check(servers, build):
    """Erreichbarkeit und Speicher jedes Helfers (über llama-server --list-devices)."""
    res = [{"addr": a, "ok": False, "total_mb": None, "free_mb": None, "name": "", "error": ""} for a in servers]
    reachable = [r["addr"] for r in res if tcp_reachable(r["addr"])]
    for r in res:
        if r["addr"] not in reachable:
            r["error"] = "nicht erreichbar"
    if reachable:
        try:
            p = subprocess.run([build["server"], "--rpc", ",".join(reachable), "--list-devices"],
                               capture_output=True, text=True, errors="replace", timeout=30)
            out = p.stdout + p.stderr
        except (subprocess.TimeoutExpired, OSError) as e:
            out = ""
            for r in res:
                if r["addr"] in reachable:
                    r["error"] = "keine Antwort (%s)" % type(e).__name__
        for r in res:
            if r["addr"] not in reachable or r["error"]:
                continue
            m = re.search(r"RPC\d+:\s*" + re.escape(r["addr"]) + r"\s*\((\d+) MiB,\s*(\d+) MiB free\)", out)
            if m:
                r.update(ok=True, total_mb=int(m.group(1)), free_mb=int(m.group(2)))
            elif re.search(r"handshake failed for " + re.escape(r["addr"]), out):
                r["error"] = "Port offen, aber kein Handshake – ggml-rpc-server auf dem Helfer neu starten"
            else:
                r["error"] = "antwortet nicht als RPC-Server (andere llama.cpp-Version?)"
    return res


def lan_info():
    """(Schnittstelle, IPv4) der Standardroute; es wird kein Paket gesendet, nur die Route gewählt."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        ip = sock.getsockname()[0]
    except OSError:
        return None, None
    finally:
        sock.close()
    try:
        out = subprocess.run(["ip", "-4", "route", "get", "192.0.2.1"], capture_output=True, text=True,
                             timeout=3).stdout
        m = re.search(r"\bdev\s+(\S+)", out)
        return (m.group(1) if m else None), ip
    except (OSError, subprocess.TimeoutExpired):
        return None, ip


def is_wifi(iface):
    return bool(iface) and os.path.isdir("/sys/class/net/%s/wireless" % iface)


_net_prev = {}


def net_rate(iface):
    """Empfangen/Senden in KB/s seit dem letzten Aufruf (/proc/net/dev)."""
    if not iface:
        return None
    try:
        with open("/proc/net/dev") as fh:
            for line in fh:
                name, _, rest = line.partition(":")
                if name.strip() == iface:
                    cols = rest.split()
                    rx, tx = int(cols[0]), int(cols[8])
                    break
            else:
                return None
    except (OSError, ValueError, IndexError):
        return None
    now = time.time()
    prev = _net_prev.get(iface)
    _net_prev[iface] = (now, rx, tx)
    if not prev or now - prev[0] <= 0:
        return {"rx_kbs": 0, "tx_kbs": 0}
    dt = now - prev[0]
    return {"rx_kbs": round((rx - prev[1]) / 1024 / dt), "tx_kbs": round((tx - prev[2]) / 1024 / dt)}


def helper_peers(port):
    """IP-Adressen der Hauptrechner, die gerade mit dem RPC-Helfer verbunden sind."""
    try:
        out = subprocess.run(["ss", "-tnH", "state", "established", "( sport = :%d )" % port],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    peers = []
    for line in out.splitlines():
        cols = line.split()
        if len(cols) >= 4:
            ip = cols[3].rsplit(":", 1)[0].strip("[]")
            if ip not in peers:
                peers.append(ip)
    return peers


def _drain_helper(proc):
    try:
        for raw in iter(lambda: proc.stderr.readline(65536), b""):
            line = raw.decode(errors="replace").rstrip()
            if line:
                helper_log.append(line)
                m = re.search(r"Starting RPC server (v[\d.]+)", line)
                if m:
                    _helper_info["protocol"] = m.group(1)
    except (OSError, ValueError):
        pass


def helper_running():
    return helper_process is not None and helper_process.poll() is None


# ── llama-server, den dieser Launcher nicht gestartet hat ────
def _listening_inodes(port):
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as f:
                for line in f.readlines()[1:]:
                    part = line.split()
                    if part[3] == "0A" and int(part[1].rsplit(":", 1)[1], 16) == port:
                        inodes.add("socket:[%s]" % part[9])
        except (OSError, ValueError, IndexError):
            pass
    return inodes


# Flags, mit denen llama-server Anfragen an den MCP-Server weiterreicht bzw. Tools ausführt
TOOL_FLAGS = ("--webui-mcp-proxy", "--ui-mcp-proxy", "--agent", "--tools")


_cors_cache = {}


def cors_origins(server):
    """Wert für --cors-origins, mit dem Chat und Launcher auf den Server zugreifen dürfen.
    Neuere Builds verstehen "localhost" als "nur die eigene Oberfläche" und brauchen eine Liste;
    ältere kennen keine Liste, erlauben mit "localhost" aber jeden lokalen Port."""
    try:
        key = (server, os.stat(server).st_mtime)
    except OSError:
        return "localhost"
    if key not in _cors_cache:
        try:
            r = subprocess.run([server, "--help"], capture_output=True, text=True, errors="replace", timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return "localhost"
        _cors_cache[key] = "same-origin" in " ".join((r.stdout + r.stderr).split())
    if not _cors_cache[key]:
        return "localhost"
    return "http://localhost:%d,http://127.0.0.1:%d" % (LAUNCHER_PORT, LAUNCHER_PORT)


def lock_down_tools(cmd):
    """Mit Tool-Zugriff nur lokal lauschen und fremde Webseiten per CORS aussperren.
    Die Angaben stehen am Ende, weil bei llama-server die letzte gewinnt."""
    env = any(os.environ.get(name) for name in ("LLAMA_ARG_UI_MCP_PROXY", "LLAMA_ARG_WEBUI_MCP_PROXY"))
    if not env and not any(arg.split("=")[0] in TOOL_FLAGS for arg in cmd):
        return cmd
    return cmd + ["--host", "127.0.0.1", "--cors-origins", cors_origins(cmd[0])]


def foreign_llama_server(port):
    """llama-server des eigenen Benutzers, der auf dem Port lauscht: {"pid", "model"} oder None."""
    try:
        inodes = _listening_inodes(int(port))
    except (TypeError, ValueError):
        return None
    if not inodes:
        return None
    own = server_process.pid if server_process and server_process.poll() is None else None
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if int(pid) == own:
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                args = f.read().decode(errors="replace").split("\0")
            if "llama-server" not in [os.path.basename(a) for a in args[:2]]:
                continue
            fds = "/proc/%s/fd" % pid
            if not any(os.readlink(os.path.join(fds, fd)) in inodes for fd in os.listdir(fds)):
                continue
        except OSError:
            continue
        model = ""
        for flag, v in zip(args, args[1:]):
            if flag in ("-m", "--model"):
                model = os.path.basename(v)
            elif flag == "--models-dir":
                model = "Router-Modus"
        return {"pid": int(pid), "model": model}
    return None


def stop_foreign(port, timeout=10):
    """Beendet den fremden llama-server auf dem Port. False, wenn er weiterläuft."""
    found = foreign_llama_server(port)
    if not found:
        return True
    try:
        os.kill(found["pid"], signal.SIGTERM)
        for _ in range(timeout * 10):
            time.sleep(0.1)
            if not foreign_llama_server(port):
                return True
        os.kill(found["pid"], signal.SIGKILL)
        time.sleep(0.3)
    except ProcessLookupError:
        pass
    except OSError:
        return False
    return not foreign_llama_server(port)


# Verzeichnisliste: Basis aus config.json (models_dir als String oder Liste),
# UI-Zugaben (/api/dirs/add) gelten nur für die laufende Sitzung
models_dirs = []
for _d in DEFAULT_MODELS:
    if Path(_d).exists():
        models_dirs.append(_d)
    else:
        print(f"⚠️  Modellverzeichnis nicht gefunden (übersprungen): {_d}")
if not models_dirs:
    models_dirs = [os.path.join(DATA_DIR, "models")]

# ── Einrichtung (nur App-Modus) ──────────────────────────────
LLAMA_RELEASES = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=8"
# Variante -> Endungen der benötigten Dateien eines llama.cpp-Releases
LLAMA_VARIANTS = {"vulkan": ["bin-ubuntu-vulkan-x64.tar.gz"],
                  "cuda": ["bin-ubuntu-cuda-12.8-x64.tar.gz"]}
_download = {"state": "idle", "msg": "", "done": 0, "total": 0, "server": ""}
_download_lock = threading.Lock()


def setup_needed():
    return APP_MODE and not os.path.isfile(LLAMA_SERVER)


def _glibc():
    try:
        return tuple(int(x) for x in os.confstr("CS_GNU_LIBC_VERSION").split()[1].split(".")[:2])
    except (AttributeError, OSError, ValueError, IndexError):
        return None


def check_runs(server):
    """Startet das Programm einmal kurz; ValueError, wenn es auf diesem Rechner nicht läuft."""
    try:
        r = subprocess.run([server, "--version"], capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ValueError("llama-server lässt sich nicht starten: %s" % e)
    if r.returncode != 0:
        if "GLIBC" in r.stderr:
            raise ValueError("Dieses llama.cpp braucht eine neuere Linux-Version (GLIBC)")
        tail = (r.stderr.strip().splitlines() or ["Fehlercode %d" % r.returncode])[-1]
        raise ValueError("llama-server lässt sich nicht starten: " + tail[-200:])


def _server_in(path):
    """Ausführbarer llama-server unter einer Datei- oder Ordnerangabe, sonst None."""
    for cand in (path, os.path.join(path, "llama-server"), os.path.join(path, "build", "bin", "llama-server")):
        if os.path.basename(cand) == "llama-server" and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def resolve_llama_server(path):
    """Datei oder Ordner -> Pfad zu llama-server. ValueError nennt den geprüften Ort und Treffer darunter."""
    text = str(path).strip().strip("'\"").strip()
    if not text:
        raise ValueError("Bitte den Ordner von llama.cpp angeben")
    full = os.path.abspath(os.path.expanduser(text))
    server = _server_in(full)
    if server:
        return server
    try:
        below = [os.path.join(full, n) for n in sorted(os.listdir(full), reverse=True)]
    except OSError:
        below = []
    hits = [d for d in below if os.path.isdir(d) and _server_in(d)][:5]
    message = "Kein ausführbarer llama-server unter: " + full
    if hits:
        message += "\nMeintest du einen dieser Ordner?\n" + "\n".join(hits)
    elif not os.path.isabs(os.path.expanduser(text)):
        message += "\nBitte den ganzen Pfad angeben (beginnt mit /)."
    raise ValueError(message)


def save_config(changes):
    """Ändert einzelne Werte in config.json und übernimmt sie sofort."""
    global _cfg, LLAMA_SERVER, LLAMA_CPP_DIR, BUILDS, SERVER_HOST
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    cfg.update(changes)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)
    _cfg = _load_config()
    LLAMA_SERVER, LLAMA_CPP_DIR, SERVER_HOST = _cfg["llama_server"], _cfg["llama_cpp_dir"], _cfg["server_host"]
    BUILDS = _find_builds()


def apply_setup(server_path, models_path):
    server = resolve_llama_server(server_path)
    check_runs(server)
    models = os.path.abspath(os.path.expanduser(str(models_path).strip() or "/nirgends"))
    if not os.path.isdir(models):
        raise ValueError("Modellordner nicht gefunden")
    bindir = os.path.dirname(server)
    root = os.path.dirname(os.path.dirname(bindir)) if bindir.endswith(os.path.join("build", "bin")) else bindir
    keep = [d for d in models_dirs if d != models and os.path.isdir(d) and not d.startswith(DATA_DIR)]
    models_dirs[:] = [models] + keep
    save_config({"llama_server": server, "llama_cpp_dir": root, "models_dir": list(models_dirs)})


def install_menu_entry():
    """AppImage mit Icon ins Anwendungsmenü des Benutzers eintragen."""
    appimage = os.environ.get("APPIMAGE", "")
    if not appimage or "\n" in appimage:
        return
    share = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    os.makedirs(os.path.join(share, "applications"), exist_ok=True)
    icon = os.path.join(DATA_DIR, "icon.png")
    shutil.copyfile(os.path.join(LAUNCHER_DIR, "assets", "icon_256.png"), icon)
    quoted = appimage
    for char in ("\\", '"', "`", "$"):                     # Quoting laut Desktop-Entry-Spezifikation
        quoted = quoted.replace(char, "\\" + char)
    with open(os.path.join(share, "applications", "vincent.desktop"), "w", encoding="utf-8") as f:
        f.write("[Desktop Entry]\nType=Application\nName=V.I.N.CENT %s\nComment=Lokaler KI-Launcher für llama.cpp\n"
                'Exec="%s"\nIcon=%s\nCategories=Development;Utility;\nTerminal=false\nStartupWMClass=vincent_app.py\n'
                % (VERSION, quoted.replace("%", "%%"), icon))


def _download_file(url, digest, target):
    """Lädt eine Datei und prüft die SHA-256-Prüfsumme aus dem Release."""
    sha = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "vincent-launcher"})
    with urllib.request.urlopen(req, timeout=60) as r, open(target, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            sha.update(chunk)
            f.write(chunk)
            _download["done"] += len(chunk)
    if "sha256:" + sha.hexdigest() != digest:
        raise ValueError("Prüfsumme stimmt nicht, Download verworfen")


def _download_llama(variant):
    staging = None
    try:
        if not hasattr(tarfile, "data_filter"):
            raise ValueError("Diese Python-Version kann Archive nicht sicher entpacken")
        req = urllib.request.Request(LLAMA_RELEASES, headers={"User-Agent": "vincent-launcher"})
        with urllib.request.urlopen(req, timeout=30) as r:
            releases = json.load(r)
        wanted = LLAMA_VARIANTS[variant]
        if variant == "cuda":                       # Programm und CUDA-Bibliotheken
            prefixes = ("llama-", "cudart-llama-")
        else:
            prefixes = ("llama-",)
        assets, tag = [], ""
        for rel in releases:
            by_name = {a["name"]: a for a in rel.get("assets", [])}
            names = ["%s%s-%s" % (pre, rel["tag_name"], wanted[0]) for pre in prefixes]
            if all(n in by_name and by_name[n].get("digest") for n in names):
                assets, tag = [by_name[n] for n in names], rel["tag_name"]
                break
        if not assets or not re.fullmatch(r"b\d+", tag):
            raise ValueError("Kein passendes llama.cpp-Release gefunden")
        base = os.path.join(DATA_DIR, "llama")
        os.makedirs(base, exist_ok=True)
        staging = tempfile.mkdtemp(prefix=".download-", dir=base)
        _download.update(total=sum(a["size"] for a in assets), done=0)
        unpacked = os.path.join(staging, "x")
        for asset in assets:
            _download["msg"] = "Lade " + asset["name"]
            archive = os.path.join(staging, os.path.basename(asset["name"]))
            _download_file(asset["browser_download_url"], asset["digest"], archive)
            _download["msg"] = "Entpacke " + asset["name"]
            with tarfile.open(archive) as tar:
                tar.extractall(unpacked, filter="data")
            os.remove(archive)
        found = [d for d, _, files in os.walk(unpacked) if "llama-server" in files]
        if not found:
            raise ValueError("Im Archiv liegt kein llama-server")
        bindir = found[0]
        for d, _, files in os.walk(unpacked):       # CUDA-Bibliotheken neben das Programm
            if d != bindir and not d.startswith(bindir + os.sep):
                for name in files:
                    if ".so" in name and not os.path.lexists(os.path.join(bindir, name)):
                        os.rename(os.path.join(d, name), os.path.join(bindir, name))
        target = os.path.join(base, "llama-%s-%s" % (tag, variant))
        shutil.rmtree(target, ignore_errors=True)
        os.rename(bindir, target)
        try:
            check_runs(os.path.join(target, "llama-server"))
        except ValueError:
            shutil.rmtree(target, ignore_errors=True)
            raise
        _download.update(state="done", msg="llama.cpp %s (%s) ist installiert" % (tag, variant),
                         server=os.path.join(target, "llama-server"))
    except Exception as e:
        _download.update(state="error", msg="Download fehlgeschlagen: %s" % e)
    finally:
        if staging:
            shutil.rmtree(staging, ignore_errors=True)


def start_download(variant):
    if variant not in LLAMA_VARIANTS:
        raise ValueError("Unbekannte Variante")
    # Die offiziellen CUDA-Builds sind für Ubuntu 24.04 gebaut: nicht erst 800 MB laden
    if variant == "cuda" and (_glibc() or (9, 9)) < (2, 38):
        raise ValueError("Das offizielle CUDA-Build braucht Ubuntu 24.04 oder neuer. Nimm hier Vulkan "
                         "oder ein selbst gebautes llama.cpp.")
    with _download_lock:
        if _download["state"] != "running":
            _download.update(state="running", msg="Suche neuestes Release …", done=0, total=0, server="")
            threading.Thread(target=_download_llama, args=(variant,), daemon=True).start()


HTML_SETUP = r"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8"><title>V.I.N.CENT – Einrichtung</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
 body{background:#0c0c0e;color:#e4e4e7;font-family:system-ui,sans-serif;display:flex;flex-direction:column;align-items:center;padding:24px;margin:0}
 main{width:100%;max-width:640px} h1{font-size:1.3rem;margin:0 0 4px} p{color:#a1a1aa;font-size:.85rem}
 section{background:#141417;border:1px solid #26262b;border-radius:10px;padding:14px 16px;margin:14px 0}
 h2{font-size:.9rem;margin:0 0 8px} .row{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}
 input{flex:1;min-width:0;background:#09090b;border:1px solid #333;border-radius:6px;color:#e4e4e7;padding:8px;font-family:monospace;font-size:.8rem}
 button{background:#1f1f23;color:#e4e4e7;border:1px solid #333;border-radius:6px;padding:8px 12px;cursor:pointer}
 button.main{background:#f97316;border-color:#f97316;color:#111;font-weight:600} button:disabled{opacity:.5;cursor:default}
 #list{max-height:220px;overflow:auto;margin-top:8px;border:1px solid #26262b;border-radius:6px;display:none}
 #list div{padding:5px 10px;cursor:pointer;font-size:.8rem} #list div:hover{background:#1f1f23}
 .msg{font-size:.8rem;margin-top:8px;color:#a1a1aa;white-space:pre-wrap} .err{color:#f87171}
 progress{width:100%;margin-top:8px;display:none}
</style></head><body><main>
<h1>Willkommen bei V.I.N.CENT</h1>
<p>Zwei Angaben, dann geht es los. Beides lässt sich später ändern.</p>
<section>
 <h2>1. llama.cpp</h2>
 <div class="row"><input id="server" placeholder="Ordner oder Datei von llama-server" spellcheck="false">
   <button onclick="browse('server')">Ordner wählen</button></div>
 <p>Noch keines vorhanden? Dann lädt die App das neueste offizielle Release von GitHub:</p>
 <div class="row"><button id="dlVulkan" onclick="download('vulkan')">Vulkan (ca. 40 MB, alle Grafikkarten)</button>
   <button id="dlCuda" onclick="download('cuda')">CUDA (ca. 850 MB, NVIDIA, ab Ubuntu 24.04)</button></div>
 <progress id="bar" max="100" value="0"></progress><div class="msg" id="dlMsg"></div>
</section>
<section>
 <h2>2. Modellordner (.gguf)</h2>
 <div class="row"><input id="models" placeholder="Ordner mit deinen Modellen" spellcheck="false">
   <button onclick="browse('models')">Ordner wählen</button></div>
</section>
<div id="list"></div>
<label id="menuRow" style="display:none;font-size:.85rem;margin:4px 0"><input type="checkbox" id="menu" checked style="flex:none">
 Im Anwendungsmenü anzeigen</label>
<div class="row"><button class="main" onclick="save()">Speichern und starten</button>
 <button id="back" onclick="location.href='/'" style="display:none">Abbrechen</button></div>
<div class="msg err" id="err"></div>
</main><script>
const $ = id => document.getElementById(id);
async function post(url, body) {
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  return r.json();
}
async function browse(field, path) {
  const d = await (await fetch('/api/browse?path=' + encodeURIComponent(path === undefined ? $(field).value : path))).json();
  const list = $('list'); list.textContent = ''; list.style.display = 'block';
  document.querySelector('#' + field).closest('section').appendChild(list);
  const add = (text, fn) => { const e = document.createElement('div'); e.textContent = text; e.onclick = fn; list.appendChild(e); };
  if (!d.ok) { add(d.error, () => browse(field, '')); return; }
  add('✔ Diesen Ordner nehmen: ' + d.path, () => { $(field).value = d.path; list.style.display = 'none'; });
  d.roots.forEach(r => add('⌂ ' + r, () => browse(field, r)));
  if (d.parent) add('⬆ ..', () => browse(field, d.parent));
  d.dirs.forEach(x => add('📁 ' + x.name + (x.gguf ? '  (' + x.gguf + ' Modelle)' : ''), () => browse(field, d.path + '/' + x.name)));
}
let timer = null;
async function download(variant) {
  const d = await post('/api/setup/download', {variant});
  if (!d.ok) { $('dlMsg').textContent = d.error; return; }
  clearInterval(timer); timer = setInterval(poll, 700); poll();
}
async function poll() {
  const s = await (await fetch('/api/setup')).json();
  const d = s.download, running = d.state === 'running';
  $('dlVulkan').disabled = $('dlCuda').disabled = running;
  $('bar').style.display = running ? 'block' : 'none';
  if (d.total) $('bar').value = 100 * d.done / d.total;
  $('dlMsg').textContent = d.msg;
  $('dlMsg').className = 'msg' + (d.state === 'error' ? ' err' : '');
  if (!running) { clearInterval(timer); if (d.state === 'done') $('server').value = d.server; }
}
async function save() {
  $('err').textContent = '';
  const d = await post('/api/setup', {llama_server: $('server').value, models_dir: $('models').value,
                                        menu_entry: $('menuRow').style.display !== 'none' && $('menu').checked});
  if (d.ok) location.href = '/'; else $('err').textContent = d.error;
}
(async () => {
  const s = await (await fetch('/api/setup')).json();
  $('server').value = s.llama_server; $('models').value = s.models_dir;
  if (!s.needed) $('back').style.display = '';
  if (s.appimage) $('menuRow').style.display = 'block';
  if (s.download.state === 'running') { timer = setInterval(poll, 700); }
})();
</script></body></html>"""


def app_page(html):
    """Merker für die Oberfläche, dass sie im App-Fenster läuft."""
    return html.replace("<head>", "<head><script>window.VINCENT_APP = true;</script>", 1) if APP_MODE else html


# ── Kokoro-TTS (Gradio auf :7865, immer aktiv) ──────────────────
KOKORO_URL = "http://127.0.0.1:7865"
KOKORO_VOICES = {"am_liam", "af_heart", "af_bella", "bf_emma",
                 "DE Thorsten (m)", "DE Martin (m)", "DE Victoria (w)"}

def _gradio_post(path, payload, timeout=90):
    req = urllib.request.Request(
        KOKORO_URL + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def _gradio_get(path, timeout=90):
    with urllib.request.urlopen(KOKORO_URL + path, timeout=timeout) as r:
        return r.read()

def kokoro_tts(text, voice="am_liam"):
    """Text -> WAV-Bytes via Kokoro-Gradio. Fehler als deutsche Meldung (ValueError)."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Kein Text zum Vorlesen.")
    if len(text) > 2000:
        raise ValueError("Text zu lang (max. 2000 Zeichen pro Aufruf).")
    if voice not in KOKORO_VOICES:
        raise ValueError("Unbekannte Stimme.")
    lang = "DE" if voice.startswith("DE ") else "EN"
    try:
        ev = _gradio_post("/gradio_api/call/generate",
                           {"data": [text, lang, voice, 1.0, False, "wav", ""]})
        event_id = ev.get("event_id", "")
        if not event_id:
            raise ValueError("Keine Event-ID vom Kokoro-Server.")
    except ValueError:
        raise
    except Exception:
        raise ValueError("Kokoro-Server läuft nicht (:7865).")
    def _audio_url(obj):
        if isinstance(obj, dict):
            if obj.get("url"):
                return obj["url"]
            if obj.get("path"):
                return "/gradio_api/file=" + str(obj["path"])
        if isinstance(obj, (list, tuple)):
            for item in obj:
                found = _audio_url(item)
                if found:
                    return found
        return None

    audio_url = None
    try:
        raw = _gradio_get("/gradio_api/call/generate/" + event_id)
    except Exception:
        raise ValueError("Kokoro-Server antwortet nicht (:7865).")
    for line in raw.decode(errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        try:
            msg = json.loads(line[5:].strip())
        except:
            continue
        if isinstance(msg, dict) and msg.get("msg") == "process_completed":
            audio_url = _audio_url(msg.get("output", {}).get("data", []))
        else:
            audio_url = _audio_url(msg)
        if audio_url:
            break
    if not audio_url:
        raise ValueError("Keine Audio-Datei vom Kokoro-Server erhalten.")
    try:
        if audio_url.startswith("http"):
            with urllib.request.urlopen(audio_url, timeout=30) as r:
                return r.read()
        if not audio_url.startswith("/"):
            audio_url = "/" + audio_url
        return _gradio_get(audio_url, timeout=30)
    except Exception:
        raise ValueError("Audio-Datei konnte nicht geladen werden.")

HTML_LAUNCHER = r"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<title>bagueDev Community Launcher v__VERSION__</title>
<link rel="icon" type="image/png" href="data:image/png;base64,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">

<style>
  :root {
    --bg:#0a0a0f;--surface:#111118;--border:#1e1e2e;
    --accent:#ff6b35;--accent2:#e040fb;--text:#e8e8f0;
    --muted:#555570;--green:#00e5a0;
    --mono: monospace;--sans: sans-serif;
  }
  *{margin:0;padding:0;box-sizing:border-box;}
  body{background:var(--bg);color:var(--text);font-family:var(--mono);
       min-height:100vh;display:flex;flex-direction:column;align-items:center;
       padding:40px 20px;}
  h1{font-family:var(--sans);font-size:1.6rem;font-weight:800;
     color:var(--accent);margin-bottom:4px;letter-spacing:-0.02em;}
  h1 span{color:var(--text);}
  .sub{font-size:0.7rem;color:var(--muted);margin-bottom:32px;letter-spacing:0.08em;text-transform:uppercase;}
  .card{background:var(--surface);border:1px solid var(--border);border-radius:10px;
        padding:24px;width:100%;max-width:640px;margin-bottom:16px;}
  .section-title{font-size:0.65rem;text-transform:uppercase;letter-spacing:0.12em;
                 color:var(--muted);margin-bottom:12px;}

  /* Verzeichnis-Manager */
  .dir-list{display:flex;flex-direction:column;gap:6px;margin-bottom:10px;}
  .dir-item{display:flex;align-items:center;gap:8px;padding:7px 10px;
            border-radius:5px;border:1px solid var(--border);background:var(--bg);}
  .dir-path{font-size:0.72rem;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--muted);}
  .dir-remove{background:transparent;border:none;color:var(--muted);cursor:pointer;
              font-size:0.9rem;padding:0 4px;height:auto;min-width:0;
              transition:color .15s;}
  .dir-remove:hover{color:var(--accent);}
  .dir-add-row{display:flex;gap:6px;}
  .dir-input{flex:1;background:var(--bg);border:1px solid var(--border);border-radius:4px;
             color:var(--text);font-family:var(--mono);font-size:0.75rem;
             padding:7px 10px;outline:none;transition:border-color .2s;}
  .dir-input:focus{border-color:var(--accent);}
  .dir-input::placeholder{color:var(--muted);}
  .btn-add{background:var(--accent);color:#000;border:none;border-radius:4px;
           padding:7px 14px;font-family:var(--sans);font-weight:700;font-size:0.75rem;
           cursor:pointer;white-space:nowrap;height:auto;letter-spacing:.03em;}
  .btn-add:hover{opacity:.85;}
  .btn-browse{background:transparent;color:var(--text);border:1px solid var(--border);border-radius:4px;
              padding:7px 12px;font-family:var(--sans);font-weight:600;font-size:0.75rem;
              cursor:pointer;white-space:nowrap;height:auto;}
  .btn-browse:hover{border-color:var(--accent);color:var(--accent);}
  .browse-overlay{display:none;position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.65);
                  align-items:center;justify-content:center;padding:16px;}
  .browse-overlay.open{display:flex;}
  .browse-modal{background:var(--surface);border:1px solid var(--border);border-radius:8px;
                width:min(560px,100%);max-height:80vh;display:flex;flex-direction:column;overflow:hidden;}
  .browse-head{padding:12px 14px;border-bottom:1px solid var(--border);display:flex;align-items:center;gap:8px;}
  .browse-title{font-size:0.8rem;font-weight:700;flex:1;}
  .browse-close{background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:1rem;padding:0 4px;height:auto;min-width:0;}
  .browse-close:hover{color:var(--accent);}
  .browse-roots{display:flex;gap:6px;flex-wrap:wrap;padding:8px 14px 0;}
  .browse-root{background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--muted);
               font-size:0.68rem;padding:3px 8px;cursor:pointer;height:auto;}
  .browse-root:hover{border-color:var(--accent);color:var(--accent);}
  .browse-path{padding:8px 14px 2px;font-family:var(--mono);font-size:0.72rem;color:var(--text);word-break:break-all;}
  .browse-info{padding:0 14px 8px;font-size:0.65rem;color:var(--muted);}
  .browse-list{overflow-y:auto;border-top:1px solid var(--border);flex:1;min-height:120px;}
  .browse-item{display:flex;align-items:center;gap:8px;width:100%;text-align:left;background:transparent;
               border:none;border-bottom:1px solid var(--border);color:var(--text);font-size:0.75rem;
               padding:8px 14px;cursor:pointer;height:auto;border-radius:0;}
  .browse-item:hover{background:var(--bg);}
  .browse-item .cnt{margin-left:auto;font-size:0.65rem;color:var(--green);}
  .browse-empty{padding:14px;font-size:0.72rem;color:var(--muted);}
  .browse-foot{padding:10px 14px;border-top:1px solid var(--border);display:flex;justify-content:flex-end;gap:8px;}

  .model-list{display:flex;flex-direction:column;gap:6px;max-height:260px;overflow-y:auto;
              scrollbar-width:thin;scrollbar-color:var(--border) transparent;}
  .model-item{display:flex;align-items:center;gap:10px;padding:10px 12px;
              border-radius:6px;border:1px solid var(--border);cursor:pointer;
              transition:border-color .15s,background .15s;}
  .model-item:hover{background:var(--border);}
  .model-item.selected{border-color:var(--accent);background:rgba(255,107,53,.08);}
  .model-name{font-size:0.8rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  .model-dir{font-size:0.6rem;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  .model-size{font-size:0.65rem;color:var(--muted);flex-shrink:0;}

  .options{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;margin-top:12px;}
  .options>*{min-width:0;}
  .opt-group{display:flex;flex-direction:column;gap:4px;}
  .opt-label{font-size:0.65rem;color:var(--muted);text-transform:uppercase;letter-spacing:.06em;}
  .opt-input{background:var(--bg);border:1px solid var(--border);border-radius:4px;
             color:var(--text);font-family:var(--mono);font-size:0.8rem;
             padding:7px 10px;outline:none;transition:border-color .2s;width:100%;}
  .opt-input:focus{border-color:var(--accent);}
  .gguf-hint{font-size:0.65rem;color:var(--muted);line-height:1.5;}
  .gguf-hint:empty{display:none;}
  .fit-box{font-size:0.7rem;line-height:1.7;background:var(--bg);border:1px solid var(--border);
           border-radius:6px;padding:10px 12px;margin-top:12px;overflow-wrap:anywhere;}
  .fit-box .muted{color:var(--muted);}
  .fit-status{font-weight:700;}
  .fit-status.ok{color:var(--green);}
  .fit-status.warn{color:#facc15;}
  .fit-status.fail{color:var(--accent);}
  .fit-bar{height:5px;background:var(--border);border-radius:3px;overflow:hidden;margin:3px 0;}
  .fit-bar div{height:100%;background:var(--green);}
  .fit-bar.warn div{background:#facc15;}
  .fit-bar.fail div{background:var(--accent);}
  .fit-box button{padding:3px 10px;font-size:0.65rem;margin-left:8px;background:var(--green);color:#000;}
  .btn-row{display:flex;gap:8px;margin-top:16px;}
  button{border:none;border-radius:7px;padding:10px 20px;font-family:var(--sans);
         font-weight:700;font-size:0.8rem;cursor:pointer;
         transition:opacity .2s,transform .1s;letter-spacing:.03em;}
  button:active{transform:scale(.97);}
  button:disabled{opacity:.3;cursor:not-allowed;}
  .btn-start{background:var(--green);color:#000;flex:1;}
  .btn-stop{background:var(--accent);color:#000;}
  .btn-chat{background:var(--accent2);color:#000;}
  .btn-llama{background:#60a5fa;color:#000;}
  .btn-reload{background:transparent;color:var(--muted);border:1px solid var(--border);
              font-family:var(--mono);font-weight:400;font-size:0.75rem;}
  .status-bar{display:flex;align-items:center;gap:10px;padding:12px 16px;
              background:var(--bg);border:1px solid var(--border);border-radius:7px;
              margin-top:4px;}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--muted);flex-shrink:0;transition:background .3s;}
  .dot.running{background:var(--green);box-shadow:0 0 8px var(--green);}
  .dot.error{background:var(--accent);box-shadow:0 0 8px var(--accent);}
  .status-txt{font-size:0.75rem;color:var(--muted);flex:1;}
  .status-txt.running{color:var(--green);}
  .status-txt.error{color:var(--accent);}
  .log{background:var(--bg);border:1px solid var(--border);border-radius:6px;
       padding:12px;font-size:0.7rem;line-height:1.7;color:var(--muted);
       max-height:160px;overflow-y:auto;white-space:pre-wrap;word-break:break-all;
       scrollbar-width:thin;scrollbar-color:var(--border) transparent;margin-top:8px;}
  .cmd-preview{font-size:0.68rem;color:var(--muted);background:var(--bg);
               border:1px solid var(--border);border-radius:6px;padding:10px 12px;
               margin-top:10px;white-space:pre-wrap;word-break:break-all;line-height:1.6;}
  .cmd-preview span{color:var(--accent2);}
  .no-models{text-align:center;padding:20px;color:var(--muted);font-size:0.8rem;}
  .dev-notes-bar{display:flex;align-items:center;justify-content:center;gap:8px;padding:16px 0 4px;font-size:0.7rem;color:var(--muted);}
  .dev-notes-bar a{display:inline-flex;align-items:center;gap:5px;color:var(--muted);text-decoration:none;transition:color .15s;}
  .dev-notes-bar a:hover{color:var(--accent2);}
  .dev-sep{color:var(--border);}
  .btn-about{background:transparent;color:var(--muted);border:1px solid var(--border);border-radius:6px;padding:4px 10px;font-family:var(--mono);font-size:.72rem;cursor:pointer;transition:color .2s,border-color .2s;flex-shrink:0;height:30px;}
  .btn-about:hover{color:var(--text);border-color:var(--muted);}
  .overlay{display:none;position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.6);backdrop-filter:blur(2px);align-items:center;justify-content:center;}
  .overlay.show{display:flex;}
  .modal{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:28px 32px;max-width:420px;width:90%;max-height:80vh;overflow-y:auto;position:relative;animation:fadeUp .2s ease;}
  .modal-close{position:absolute;top:12px;right:16px;background:none;border:none;color:var(--muted);font-size:1.2rem;cursor:pointer;padding:4px;line-height:1;}
  .modal-close:hover{color:var(--text);}
  .modal-title{font-family:var(--sans);font-weight:800;font-size:1.1rem;color:var(--accent);margin-bottom:4px;}
  .modal-sub{font-size:.65rem;color:var(--muted);text-transform:uppercase;letter-spacing:.12em;margin-bottom:16px;}
  .modal-section{font-size:.6rem;color:var(--muted);text-transform:uppercase;letter-spacing:.1em;margin-top:16px;margin-bottom:8px;}
  .modal-links{display:flex;gap:16px;margin-bottom:12px;}
  .modal-links a{color:var(--muted);text-decoration:none;font-size:.75rem;display:inline-flex;align-items:center;gap:5px;transition:color .15s;}
  .modal-links a:hover{color:var(--accent2);}
  .modal-grid{display:grid;grid-template-columns:auto 1fr;gap:4px 16px;font-size:.72rem;line-height:1.8;}
  .modal-grid .cat{color:var(--muted);white-space:nowrap;}
  .modal-grid .val{color:var(--text);}
  /* Aufklappbare Abschnitte */
  details.sec{padding:0;margin-bottom:10px;}
  details.sec>summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:10px;
                      padding:15px 22px;user-select:none;border-radius:10px;}
  details.sec>summary::-webkit-details-marker{display:none;}
  details.sec>summary::before{content:'▸';color:var(--muted);font-size:.75rem;transition:transform .15s;}
  details.sec[open]>summary::before{transform:rotate(90deg);}
  details.sec>summary:hover{background:rgba(255,255,255,.02);}
  details.sec>summary:hover .section-title{color:var(--text);}
  details.sec>summary .section-title{margin:0;flex-shrink:0;}
  .sec-sum{flex:1;min-width:0;text-align:right;font-size:.7rem;color:var(--text);opacity:.7;
           overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  details.sec[open] .sec-sum{opacity:.4;}
  .sec-body{padding:2px 22px 20px;}
  .sec-body>.options,.sec-body>.fit-box,.sec-body>.cmd-preview,.sec-body>.log{margin-top:0;}

  .dir-add-row{flex-wrap:wrap;}
  .dir-add-row .dir-input{min-width:160px;}

  /* Aktionsleiste unten */
  .action-bar{position:sticky;bottom:12px;z-index:50;width:100%;max-width:640px;margin-top:6px;
              background:var(--surface);border:1px solid var(--border);border-radius:10px;
              padding:12px 16px;box-shadow:0 10px 30px rgba(0,0,0,.7);}
  .action-top{display:flex;align-items:center;gap:10px;min-width:0;}
  .action-top .status-txt{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;}
  .action-bar .btn-row{margin-top:10px;flex-wrap:wrap;}
  button.fit-pill{font-size:.68rem;font-weight:400;padding:3px 10px;border-radius:999px;border:1px solid var(--border);
            background:var(--bg);color:var(--muted);white-space:nowrap;flex-shrink:0;}
  button.fit-pill.ok{color:var(--green);border-color:rgba(0,229,160,.35);}
  button.fit-pill.warn{color:#facc15;border-color:rgba(250,204,21,.4);}
  button.fit-pill.fail{color:var(--accent);border-color:rgba(255,107,53,.4);}
  /* Rolle Host/Helfer, RPC */
  .role-bar{width:100%;max-width:640px;display:flex;align-items:center;gap:12px;margin:-4px 0 16px;flex-wrap:wrap;}
  .role-label{font-size:.65rem;text-transform:uppercase;letter-spacing:.12em;color:var(--muted);}
  .role-seg{display:inline-flex;border:1px solid var(--border);border-radius:8px;overflow:hidden;background:var(--surface);}
  .role-seg button{background:transparent;border:0;color:var(--muted);font-family:var(--mono);font-size:.75rem;
                   padding:7px 18px;cursor:pointer;}
  .role-seg button+button{border-left:1px solid var(--border);}
  .role-seg button.on{background:var(--accent);color:#000;font-weight:600;}
  .role-hint{font-size:.68rem;color:var(--muted);}
  body.role-helper .host-only{display:none !important;}
  body:not(.role-helper) .helper-only{display:none !important;}
  .helper-addr{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 14px;background:var(--bg);
               border:1px solid var(--border);border-radius:8px;font-size:.72rem;color:var(--muted);margin-bottom:14px;}
  .helper-addr code{color:var(--green);font-size:.85rem;}
  .btn-mini{background:transparent;color:var(--muted);border:1px solid var(--border);border-radius:4px;
            font-family:var(--mono);font-size:.65rem;padding:3px 8px;cursor:pointer;}
  .btn-mini:hover{color:var(--text);border-color:var(--muted);}
  .helper-note,.rpc-hint{font-size:.68rem;color:var(--muted);margin-top:10px;line-height:1.6;}
  .helper-note.warn{color:#facc15;}
  .rpc-hint{margin:0 0 10px;}
  .rpc-row{display:flex;gap:8px;align-items:center;}
  .rpc-list{margin-top:10px;display:flex;flex-direction:column;gap:6px;font-size:.72rem;}
  .rpc-item{display:flex;justify-content:space-between;gap:10px;padding:7px 12px;background:var(--bg);
            border:1px solid var(--border);border-radius:6px;}
  .rpc-item.ok .rpc-state{color:var(--green);} .rpc-item.bad .rpc-state{color:var(--accent);}
  .hm-grid{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;}
  .hm-card{background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:10px 12px;min-width:0;}
  .hm-label{font-size:.62rem;color:var(--muted);text-transform:uppercase;letter-spacing:.06em;}
  .hm-val{font-size:.95rem;margin-top:4px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
  .hm-sub{font-size:.62rem;color:var(--muted);margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
</style>
</head>
<body>
<div style="display:flex;align-items:flex-start;gap:16px;width:100%;max-width:640px;">
  <div style="flex:1;">
    <h1>bagueDev Community Launcher</h1>
    <div class="sub">llama.cpp · Vulkan · Nvidia CUDA · 🐧 Linux Edition · v__VERSION__</div>
  </div>
  <button class="btn-about" id="btnSetup" onclick="window.location.href='/setup'" title="Einrichtung" style="display:none;">⚙</button>
  <button class="btn-about" onclick="showAbout()" title="About">ℹ</button>
</div>

<div class="role-bar">
  <span class="role-label">Rolle</span>
  <div class="role-seg">
    <button id="roleHost" onclick="setRole('host')" title="Lädt ein Modell und startet llama-server (optional mit Helfern über RPC)">Host</button>
    <button id="roleHelper" onclick="setRole('helper')" title="Stellt diese GPU über ggml-rpc-server einem anderen Rechner zur Verfügung">Helfer</button>
  </div>
  <span class="role-hint" id="roleHint"></span>
</div>

<!-- HELFER (nur Rolle Helfer) -->
<details class="card sec helper-only" id="foldHelper" open>
  <summary><span class="section-title">Helfer · RPC-Server</span><span class="sec-sum" id="sumHelper">gestoppt</span></summary>
  <div class="sec-body">
  <div class="helper-addr">Auf dem Host eintragen: <code id="helperAddr">–</code>
    <button class="btn-mini" onclick="copyHelperAddr()">Kopieren</button></div>
  <div class="options">
    <div class="opt-group">
      <div class="opt-label" title="Muss dieselbe llama.cpp-Version sein wie auf dem Host">Build</div>
      <select class="opt-input" id="helperBuild" style="cursor:pointer;"></select>
    </div>
    <div class="opt-group">
      <div class="opt-label">Port</div>
      <input class="opt-input" id="helperPort" value="50052" type="number">
    </div>
    <div class="opt-group">
      <div class="opt-label" title="RPC hat keine Anmeldung: nur LAN-Adresse ist die sichere Wahl">Erreichbar über</div>
      <select class="opt-input" id="helperBind" style="cursor:pointer;">
        <option value="lan">nur LAN-Adresse</option>
        <option value="all">alle Netzwerke (0.0.0.0)</option>
      </select>
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;"
         title="Modellteile zwischenspeichern: ab dem zweiten Start muss der Host sie nicht mehr übers Netz schicken">
      <input type="checkbox" id="helperCache" checked style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);">Cache</span>
    </div>
  </div>
  <div class="helper-note" id="helperNote"></div>
  </div>
</details>

<details class="card sec helper-only" id="foldMetrics" open>
  <summary><span class="section-title">GPU und Verbindung</span><span class="sec-sum" id="sumMetrics"></span></summary>
  <div class="sec-body">
  <div class="hm-grid">
    <div class="hm-card"><div class="hm-label">GPU-Last</div><div class="hm-val" id="mUtil">–</div><div class="hm-sub" id="mTemp">&nbsp;</div></div>
    <div class="hm-card"><div class="hm-label">VRAM</div><div class="hm-val" id="mVram">–</div><div class="hm-sub" id="mVramSub">&nbsp;</div></div>
    <div class="hm-card"><div class="hm-label">Leistung</div><div class="hm-val" id="mPower">–</div><div class="hm-sub" id="mFan">&nbsp;</div></div>
    <div class="hm-card"><div class="hm-label">Netzwerk</div><div class="hm-val" id="mNet">–</div><div class="hm-sub" id="mNetSub">&nbsp;</div></div>
    <div class="hm-card" style="grid-column:span 2;"><div class="hm-label">Verbundener Host</div><div class="hm-val" id="mPeers">–</div><div class="hm-sub" id="mPeersSub">&nbsp;</div></div>
  </div>
  </div>
</details>

<!-- EINSTELLUNGEN -->
<details class="card sec host-only" data-key="dirs">
  <summary><span class="section-title">Modell-Verzeichnisse</span><span class="sec-sum" id="sumDirs"></span></summary>
  <div class="sec-body">
  <div class="dir-list" id="dirList"></div>
  <div class="dir-add-row">
    <input class="dir-input" id="dirInput" placeholder="/Pfad/zu/gguf/Ordner" />
    <button class="btn-browse" onclick="openBrowse(document.getElementById('dirInput').value.trim())">&#128193; Durchsuchen</button>
    <button class="btn-add" onclick="addDir()">+ Hinzufügen</button>
  </div>
  </div>
</details>

<!-- ORDNER-BROWSER (Overlay) -->
<div class="browse-overlay" id="browseOverlay" onclick="if(event.target===this)closeBrowse()">
  <div class="browse-modal">
    <div class="browse-head">
      <div class="browse-title">Ordner auswählen</div>
      <button class="browse-close" onclick="closeBrowse()" title="Schließen">&#10005;</button>
    </div>
    <div class="browse-roots" id="browseRoots"></div>
    <div class="browse-path" id="browsePath"></div>
    <div class="browse-info" id="browseInfo"></div>
    <div class="browse-list" id="browseList"></div>
    <div class="browse-foot">
      <button class="btn-browse" onclick="closeBrowse()">Abbrechen</button>
      <button class="btn-add" onclick="selectBrowse()">Diesen Ordner übernehmen</button>
    </div>
  </div>
</div>

<details class="card sec host-only" data-key="model" open>
  <summary><span class="section-title">Modell</span><span class="sec-sum" id="sumModel"></span></summary>
  <div class="sec-body">
  <div class="model-list" id="modelList">
    <div class="no-models">Lade Modelle...</div>
  </div>
  </div>
</details>

<details class="card sec host-only" data-key="basis" open>
  <summary><span class="section-title">Basis</span><span class="sec-sum" id="sumBasis"></span></summary>
  <div class="sec-body">
  <div class="options">
    <div class="opt-group" style="grid-column:1/-1;" id="buildGroup">
      <div class="opt-label">llama.cpp-Build</div>
      <select class="opt-input" id="buildSel" style="cursor:pointer;"></select>
    </div>
    <div class="opt-group">
      <div class="opt-label">Kontext</div>
      <input class="opt-input" id="ctxSize" value="4096" type="number" step="512">
    </div>
    <div class="opt-group">
      <div class="opt-label">GPU Layers</div>
      <input class="opt-input" id="ngl" value="99" type="number">
    </div>
    <div class="opt-group">
      <div class="opt-label">Cache K</div>
      <select class="opt-input" id="cacheTypeK" style="cursor:pointer;">
        <option value="q4_0">q4_0</option>
        <option value="q5_0">q5_0</option>
        <option value="q8_0">q8_0</option>
        <option value="f16">f16</option>
      </select>
    </div>
    <div class="opt-group">
      <div class="opt-label">Cache V</div>
      <select class="opt-input" id="cacheTypeV" style="cursor:pointer;">
        <option value="q4_0" selected>q4_0</option>
        <option value="q5_0">q5_0</option>
        <option value="q8_0">q8_0</option>
        <option value="f16">f16</option>
      </select>
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;">
      <input type="checkbox" id="flashAttn" checked style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);">Flash Attn</span>
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;grid-column:1/-1;flex-wrap:wrap;">
      <input type="radio" name="chatTemplate" id="ctDefault" value="" checked style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);">Default</span>
      <input type="radio" name="chatTemplate" id="ctQwen" value="qwen" style="width:16px;height:16px;cursor:pointer;margin-left:4px;">
      <span style="font-size:0.7rem;color:var(--muted);">Qwen CLI FIX</span>
      <input type="radio" name="chatTemplate" id="ctGemma" value="gemma" style="width:16px;height:16px;cursor:pointer;margin-left:4px;">
      <span style="font-size:0.7rem;color:var(--muted);">Gemma CLI FIX</span>
      <input type="radio" name="chatTemplate" id="ctGptoss" value="gptoss" style="width:16px;height:16px;cursor:pointer;margin-left:4px;">
      <span style="font-size:0.7rem;color:var(--muted);">GPT-OSS FIX</span>
    </div>
    <div class="gguf-hint" id="ctHint" style="grid-column:1/-1;"></div>
  </div>
  </div>
</details>

<details class="card sec host-only" data-key="adv">
  <summary><span class="section-title">Erweitert</span><span class="sec-sum" id="sumAdv"></span></summary>
  <div class="sec-body">
  <div class="options">
    <div class="opt-group">
      <div class="opt-label">Port</div>
      <input class="opt-input" id="port" value="8080" type="number">
    </div>
    <div class="opt-group">
      <div class="opt-label">Threads</div>
      <input class="opt-input" id="threads" value="6" type="number">
    </div>
    <div class="opt-group">
      <div class="opt-label">Batch</div>
      <input class="opt-input" id="batchSize" value="512" type="number" step="32">
    </div>
    <div class="opt-group">
      <div class="opt-label">U-Batch</div>
      <input class="opt-input" id="ubatchSize" value="64" type="number" step="8">
    </div>
    <div class="opt-group">
      <div class="opt-label">Max Tokens</div>
      <input class="opt-input" id="maxTokens" value="2048" type="number" step="512">
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;">
      <input type="checkbox" id="mcpProxy" style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);" title="Mit MCP Proxy ist llama-server nur auf diesem Rechner erreichbar, nicht im LAN">MCP Proxy (nur lokal)</span>
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;">
      <input type="checkbox" id="useJinja" checked style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);">Jinja</span>
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;flex-wrap:wrap;">
      <span style="font-size:0.7rem;color:var(--muted);">Reasoning-Format</span>
      <select id="reasoning" style="width:90px;padding:4px 6px;border-radius:6px;border:1px solid #333;background:#161618;color:#e4e4e7;font-size:.7rem;">
        <option value="deepseek" selected>deepseek</option>
        <option value="auto">auto</option>
        <option value="deepseek-legacy">deepseek-legacy</option>
        <option value="none">none</option>
      </select>
    </div>
  </div>
  </div>
</details>

<details class="card sec host-only" data-key="spec">
  <summary><span class="section-title">Speculative · MoE · Router</span><span class="sec-sum" id="sumSpec"></span></summary>
  <div class="sec-body">
  <div class="options">
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;flex-wrap:wrap;">
      <div class="opt-label" style="margin:0;">Speculative Decoding</div>
      <select class="opt-input" id="specType" style="width:130px;padding:4px 6px;">
        <option value="none">Aus (kein Spec)</option>
        <option value="draft-mtp">MTP (draft-mtp)</option>
        <option value="draft">Draft-Modell (draft)</option>
        <option value="ngram">N-Gram (ngram)</option>
        <option value="ngram-mod">N-Gram-Mod (ngram-mod)</option>
      </select>
      <input class="opt-input" id="specDraftNMax" value="4" type="number" min="1" max="16" style="width:50px;padding:4px 6px;" title="Anzahl Draft-Tokens">
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;flex-wrap:wrap;">
      <input type="checkbox" id="cpuMoe" checked style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);">CPU-MoE</span>
      <input class="opt-input" id="nCpuMoe" value="15" type="number" min="0" max="128" style="width:50px;padding:4px 6px;">
    </div>
    <div class="opt-group" id="turboGroup" style="display:none;flex-direction:row;align-items:center;gap:8px;padding-top:14px;grid-column:1/-1;flex-wrap:wrap;"
         title="Setzt beim Start CPU-MoE 99, Batch 2048, Ubatch 1024 und --moe-cache-mib. Die Felder bleiben unverändert. Mit RPC-Helfern oder im Router-Modus ohne Wirkung.">
      <input type="checkbox" id="moeTurbo" style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);">MoE-Cache (Turbo)</span>
      <select class="opt-input" id="moeCache" style="width:110px;padding:4px 6px;">
        <option value="auto">Auto</option>
        <option value="2048">2048 MiB</option>
        <option value="4096">4096 MiB</option>
        <option value="6144">6144 MiB</option>
        <option value="8192">8192 MiB</option>
      </select>
      <span style="font-size:0.65rem;color:var(--muted);">schneller bei MoE-Modellen, wird je Modell gemerkt</span>
    </div>
    <div class="opt-group" style="flex-direction:row;align-items:center;gap:8px;padding-top:14px;grid-column:1/-1;flex-wrap:wrap;">
      <input type="checkbox" id="routerMode" style="width:16px;height:16px;cursor:pointer;">
      <span style="font-size:0.7rem;color:var(--muted);">Router-Modus</span>
      <input class="opt-input" id="modelsMax" value="1" type="number" min="0" max="10" style="width:50px;padding:4px 6px;" title="Max. gleichzeitig geladene Modelle (0=unbegrenzt)">
      <span style="font-size:0.7rem;color:var(--muted);">Models Max</span>
    </div>
    <div class="opt-group" style="grid-column:1/-1;" id="routerPresetGroup">
      <div class="opt-label">Models-Preset (INI, optional)</div>
      <input class="opt-input" id="modelsPreset" placeholder="/pfad/zur/modelfile.ini – leer = auto-generiert">
    </div>
    <div class="opt-group" style="grid-column:1/-1;">
      <div class="opt-label">Draft Model (optional)</div>
      <select class="opt-input" id="modelDraftSelect" style="width:100%;padding:4px 6px;margin-bottom:4px;">
        <option value="">— kein MTP-Head —</option>
      </select>
      <input class="opt-input" id="modelDraft" placeholder="oder eigener Pfad..." style="width:100%;">
      <div style="font-size:0.65rem;color:var(--muted);margin-top:4px;">MTP-Head (mtp-*.gguf) für draft-mtp · kleines LLM für draft · leer für ngram</div>
    </div>
  </div>
  </div>
</details>

<details class="card sec host-only" data-key="sampling">
  <summary><span class="section-title">Sampling</span><span class="sec-sum" id="sumSampling"></span></summary>
  <div class="sec-body">
  <div class="options">
    <div class="opt-group" style="grid-column:1/-1;margin-top:8px;">
      <div class="opt-label">Sampling</div>
      <select id="samplingPreset" style="width:100%;padding:6px 8px;border-radius:6px;border:1px solid #333;background:#161618;color:#e4e4e7;font-size:.8rem;">
        <option value="default" id="samplingDefaultOpt">Default (llama.cpp-Standard)</option>
        <option value="chat">Chat/Agent</option>
        <option value="creative">Creative</option>
        <option value="code">Code/Precise</option>
        <option value="custom">Custom</option>
      </select>
    </div>
    <div class="gguf-hint" id="samplingHint" style="grid-column:1/-1;"></div>
    <div id="samplingCustom" style="display:none;grid-column:1/-1;">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px;">
        <div class="opt-group">
          <div class="opt-label">Temperature</div>
          <input class="opt-input" id="samplingTemp" value="0.80" type="number" step="0.05" min="0" max="2">
        </div>
        <div class="opt-group">
          <div class="opt-label">Repeat Penalty</div>
          <input class="opt-input" id="samplingRepeat" value="1.00" type="number" step="0.05" min="0" max="2">
        </div>
        <div class="opt-group">
          <div class="opt-label">Top-K</div>
          <input class="opt-input" id="samplingTopK" value="40" type="number" step="1" min="0" max="200">
        </div>
        <div class="opt-group">
          <div class="opt-label">Top-P</div>
          <input class="opt-input" id="samplingTopP" value="0.95" type="number" step="0.05" min="0" max="1">
        </div>
      </div>
    </div>
  </div>
  </div>
</details>

<details class="card sec host-only" data-key="extra">
  <summary><span class="section-title">Extra Flags</span><span class="sec-sum" id="sumExtra"></span></summary>
  <div class="sec-body">
    <div class="opt-group">
      <div class="opt-label">Zusätzliche llama-server-Flags (werden ans Ende des Aufrufs gehängt)</div>
      <input class="opt-input" id="extraFlags" placeholder="--rpc 192.168.1.20:50052 --seed 42 …" spellcheck="false" autocomplete="off">
    </div>
  </div>
</details>

<details class="card sec host-only" data-key="rpc" id="foldRpc">
  <summary><span class="section-title" title="llama-server --rpc: weitere Rechner steuern GPU-Speicher bei">RPC-Verbund</span><span class="sec-sum" id="sumRpc">aus</span></summary>
  <div class="sec-body">
  <div class="rpc-hint">Weitere Rechner steuern GPU-Speicher bei. Dort läuft <code>ggml-rpc-server</code>
    (in diesem Launcher: Rolle „Helfer“). Alle Rechner brauchen denselben llama.cpp-Build.
    <b>RPC hat weder Passwort noch Verschlüsselung, nur im eigenen Netz nutzen.</b></div>
  <div class="rpc-row">
    <input class="opt-input" id="rpcServers" style="flex:1;" placeholder="192.168.1.30:50052, …" spellcheck="false" autocomplete="off"
           title="Helfer als host:port, mehrere mit Komma. Leer = kein RPC.">
    <button class="btn-mini" style="padding:7px 12px;" onclick="checkRpc()">Helfer prüfen</button>
  </div>
  <div class="rpc-row" style="margin-top:10px;">
    <span class="opt-label" style="white-space:nowrap;">Verteilung</span>
    <select class="opt-input" id="rpcDist" style="flex:1;cursor:pointer;"
            title="Eigene GPU zuerst: sie wird bis auf 1 GB Reserve gefüllt, nur der Rest geht an die Helfer. Nach Speicher: llama.cpp verteilt nach freiem Speicher jedes Geräts.">
      <option value="gpu">Eigene GPU zuerst, Rest auf die Helfer (schneller)</option>
      <option value="mem">nach freiem Speicher (llama.cpp-Standard)</option>
    </select>
  </div>
  <div class="rpc-list" id="rpcList"></div>
  </div>
</details>

<details class="card sec host-only" data-key="fit" id="secFit" open>
  <summary><span class="section-title">Speicher-Prognose</span><span class="sec-sum" id="sumFit"></span></summary>
  <div class="sec-body">
  <div class="fit-box" id="fitBox"><span class="muted">Speicher-Prognose: Modell wählen …</span></div>
  </div>
</details>

<details class="card sec host-only" data-key="cmd">
  <summary><span class="section-title">Befehl</span><span class="sec-sum" id="sumCmd"></span></summary>
  <div class="sec-body">
  <div class="cmd-preview" id="cmdPreview">← Modell wählen</div>
  </div>
</details>

<details class="card sec" data-key="log" id="secLog">
  <summary><span class="section-title">Log</span><span class="sec-sum" id="sumLog"></span></summary>
  <div class="sec-body">
  <div class="log" id="log">Bereit.</div>
  </div>
</details>

<div class="action-bar">
  <div class="action-top">
    <div class="dot" id="dot"></div>
    <div class="status-txt" id="statusTxt">Server gestoppt</div>
    <button type="button" class="fit-pill host-only" id="fitPill" onclick="showFit()" title="Speicher-Prognose anzeigen">Prognose –</button>
  </div>
  <div class="btn-row">
    <button class="btn-start" id="btnStart" onclick="startAction()" disabled>▶ Starten</button>
    <button class="btn-stop"  id="btnStop"  onclick="stopAction()"  disabled>■ Stoppen</button>
    <button class="btn-chat host-only"  id="btnChat"  onclick="openChat()"    disabled>Chat →</button>
    <button class="btn-llama host-only" id="btnLlama" onclick="openLlama()"   disabled>🦙 Llama</button>
    <button class="btn-reload host-only" onclick="loadModels()" title="Modelle neu laden">⟳</button>
  </div>
</div>

<div class="dev-notes-bar">
  <a href="https://github.com/bagueDev" target="_blank" rel="noopener">
    <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z"/></svg>
    bagueDev
  </a>
  <span class="dev-sep">·</span>
  <a href="https://youtube.com/@bagueDev" target="_blank" rel="noopener">
    <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M23.498 6.186a3.016 3.016 0 00-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 00.502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 002.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 002.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>
    @bagueDev
  </a>
</div>

<script>
let selectedModel = null;
let models_dirs = [];
let pollInterval = null;

// ── Verzeichnis-Manager ──────────────────────────────────────
function renderDirs(dirs) {
  const list = document.getElementById('dirList');
  list.innerHTML = '';
  dirs.forEach(d => {
    const el = document.createElement('div');
    el.className = 'dir-item';
    const pathEl = document.createElement('div');
    pathEl.className = 'dir-path';
    pathEl.textContent = d;
    const rm = document.createElement('button');
    rm.className = 'dir-remove';
    rm.title = 'Entfernen';
    rm.innerHTML = '&#10005;';
    rm.addEventListener('click', () => removeDir(d));
    el.appendChild(pathEl);
    el.appendChild(rm);
    list.appendChild(el);
  });
}

async function loadDirs() {
  const r = await fetch('/api/dirs');
  const dirs = await r.json();
  models_dirs = dirs;
  renderDirs(dirs);
}

async function addDir() {
  const input = document.getElementById('dirInput');
  const path = input.value.trim();
  if (!path) return;
  const r = await fetch('/api/dirs/add', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({path})
  });
  const d = await r.json();
  if (d.ok) {
    input.value = '';
    renderDirs(d.dirs);
    loadModels();
    loadMtpModels();
  } else {
    addLog('Fehler: ' + d.error);
  }
}

async function removeDir(path) {
  const r = await fetch('/api/dirs/remove', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({path})
  });
  const d = await r.json();
  renderDirs(d.dirs);
  loadModels();
  loadMtpModels();
}

// ── Ordner-Browser (Overlay) ─────────────────────────────────
let browsePath = '';

function openBrowse(startPath) {
  document.getElementById('browseOverlay').classList.add('open');
  loadBrowse(startPath || '');
}

function closeBrowse() {
  document.getElementById('browseOverlay').classList.remove('open');
}

function selectBrowse() {
  if (!browsePath) return;
  document.getElementById('dirInput').value = browsePath;
  closeBrowse();
  addDir();
}

function _browseBtn(cls, label, path, count) {
  const b = document.createElement('button');
  b.className = cls;
  b.textContent = label;
  if (count) {
    const c = document.createElement('span');
    c.className = 'cnt';
    c.textContent = count + ' GGUF';
    b.appendChild(c);
  }
  b.addEventListener('click', () => loadBrowse(path));
  return b;
}

async function loadBrowse(path) {
  const list = document.getElementById('browseList');
  list.innerHTML = '<div class="browse-empty">Lade...</div>';
  try {
    const r = await fetch('/api/browse?path=' + encodeURIComponent(path));
    const d = await r.json();
    if (!d.ok) { list.innerHTML = ''; const e = document.createElement('div'); e.className = 'browse-empty'; e.textContent = d.error || 'Fehler'; list.appendChild(e); return; }
    browsePath = d.path;
    document.getElementById('browsePath').textContent = d.path;
    document.getElementById('browseInfo').textContent = d.gguf_here + ' GGUF-Datei(en) in diesem Ordner';
    const roots = document.getElementById('browseRoots');
    roots.innerHTML = '';
    d.roots.forEach(rp => roots.appendChild(_browseBtn('browse-root', rp, rp, 0)));
    list.innerHTML = '';
    if (d.parent) list.appendChild(_browseBtn('browse-item', '\u2B06  .. (nach oben)', d.parent, 0));
    d.dirs.forEach(x => list.appendChild(_browseBtn('browse-item', '\uD83D\uDCC1  ' + x.name, d.path.replace(/\/$/, '') + '/' + x.name, x.gguf)));
    if (!d.dirs.length) { const e = document.createElement('div'); e.className = 'browse-empty'; e.textContent = 'Keine Unterordner'; list.appendChild(e); }
  } catch (err) {
    list.innerHTML = '';
    const e = document.createElement('div'); e.className = 'browse-empty'; e.textContent = 'Verbindungsfehler: ' + err; list.appendChild(e);
  }
}

document.addEventListener('keydown', e => { if (e.key === 'Escape') closeBrowse(); });

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('dirInput').addEventListener('keydown', e => {
    if (e.key === 'Enter') addDir();
  });
  updateSamplingFields();
  loadMtpModels();
});

if (window.VINCENT_APP) document.getElementById('btnSetup').style.display = '';

// ── Aufklappbare Abschnitte: Zustand merken, Zusammenfassung im Kopf ──
document.querySelectorAll('details.sec[data-key]').forEach(d => {
  try {
    const saved = localStorage.getItem('sec:' + d.dataset.key);
    if (saved !== null) d.open = saved === '1';
  } catch {}
  d.addEventListener('toggle', () => { try { localStorage.setItem('sec:' + d.dataset.key, d.open ? '1' : '0'); } catch {} });
});

function setSum(id, text) {
  const el = document.getElementById(id);
  if (el && el.textContent !== text) { el.textContent = text; el.title = text; }
}

function updateSummaries() {
  const v = id => document.getElementById(id).value;
  const c = id => document.getElementById(id).checked;
  const opt = id => { const o = document.getElementById(id).selectedOptions[0]; return o ? o.textContent : ''; };
  const dirs = document.querySelectorAll('#dirList .dir-item').length;
  const count = document.querySelectorAll('#modelList .model-item').length;
  setSum('sumDirs', dirs + ' Ordner' + (count ? ' · ' + count + ' Modelle' : ''));
  setSum('sumModel', c('routerMode') ? 'Router-Modus (alle Modelle)'
    : selectedModel ? selectedModel.name + ' · ' + selectedModel.size : 'kein Modell gewählt');
  const ctx = parseInt(v('ctxSize')) || 0;
  const ct = document.querySelector('input[name="chatTemplate"]:checked');
  setSum('sumBasis', (ctx >= 1024 ? Math.round(ctx / 1024) + 'k' : ctx) + ' Kontext · Cache ' + v('cacheTypeK') + '/' +
    v('cacheTypeV') + (ct && ct.value ? ' · ' + CT_LABELS[ct.value] : '') +
    (document.getElementById('buildSel').options.length > 1 ? ' · ' + opt('buildSel') : ''));
  setSum('sumAdv', v('threads') + ' Threads · Batch ' + v('batchSize') + '/' + v('ubatchSize') + ' · Port ' + v('port') +
    (c('mcpProxy') ? ' · MCP' : ''));
  const spec = [];
  if (v('specType') !== 'none') spec.push(v('specType') + ' (' + v('specDraftNMax') + ')');
  if (turboOn()) spec.push('MoE-Cache Turbo');
  else if (c('cpuMoe')) spec.push('CPU-MoE ' + v('nCpuMoe'));
  if (c('routerMode')) spec.push('Router');
  setSum('sumSpec', spec.length ? spec.join(' · ') : 'aus');
  setSum('sumSampling', opt('samplingPreset'));
  setSum('sumExtra', v('extraFlags').trim() || 'keine');
  setSum('sumCmd', 'llama-server-Aufruf ansehen');
  setSum('sumLog', document.getElementById('log').textContent.trim().split('\n').pop());
}
setInterval(updateSummaries, 700);
document.addEventListener('change', updateSummaries);

function setFitPill(status, text) {
  const pill = document.getElementById('fitPill');
  pill.className = 'fit-pill' + (status ? ' ' + status : '');
  pill.textContent = text;
  setSum('sumFit', text);
}

function showFit() {
  const d = document.getElementById('secFit');
  d.open = true;
  d.scrollIntoView({behavior: 'smooth', block: 'center'});
}

// ── Modelle ──────────────────────────────────────────────────
async function loadModels() {
  const list = document.getElementById('modelList');
  list.innerHTML = '<div class="no-models">Lade...</div>';
  try {
    const r = await fetch('/api/models');
    const models = await r.json();
    if (!models.length) {
      list.innerHTML = '<div class="no-models">Keine .gguf Dateien gefunden</div>';
      return;
    }
    list.innerHTML = '';
    models.forEach(m => {
      const el = document.createElement('div');
      el.className = 'model-item';
      el.innerHTML =
        '<div style="flex:1;min-width:0">' +
          '<div class="model-name">' + m.name + '</div>' +
          '<div class="model-dir">' + m.dir + '</div>' +
        '</div>' +
        '<div class="model-size">' + m.size + '</div>';
      el.onclick = () => selectModel(m, el);
      el.model = m; el.modelPath = m.path;
      list.appendChild(el);
    });
  } catch(e) {
    list.innerHTML = '<div class="no-models">Fehler beim Laden</div>';
  }
}

function selectModel(m, el) {
  document.querySelectorAll('.model-item').forEach(i => i.classList.remove('selected'));
  el.classList.add('selected');
  selectedModel = m;
  document.getElementById('btnStart').disabled = false;
  // Auto-detect MTP head file: mtp-<modelname>.gguf in same dir
  const dir = m.dir || '';
  const base = m.name;
  const mtpName = 'mtp-' + base;
  const mtpPath = dir + '/' + mtpName;
  // Check via a quick fetch to see if file exists is not possible client-side;
  // instead, try to construct path and let user confirm. We probe via /api/file-exists.
  fetch('/api/file-exists', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({path: mtpPath})
  }).then(r => r.json()).then(d => {
    if (d.exists) {
      document.getElementById('modelDraft').value = mtpPath;
      const sel = document.getElementById('modelDraftSelect');
      let found = false;
      for (const opt of sel.options) {
        if (opt.value === mtpPath) { sel.value = mtpPath; found = true; break; }
      }
      if (!found) {
        const opt = document.createElement('option');
        opt.value = mtpPath;
        opt.textContent = mtpName;
        sel.appendChild(opt);
        sel.value = mtpPath;
      }
      if (document.getElementById('specType').value === 'none') {
        document.getElementById('specType').value = 'draft-mtp';
      }
      updatePreview();
    }
  }).catch(() => {});
  const info = loadModelInfo(m);
  updatePreview();
  scheduleFitCheck(400);
  return info;
}

// ── Werte aus dem GGUF: Vorlage, Cache, Sampling-Empfehlung ──
const CT_LABELS = {'': 'Default', qwen: 'Qwen CLI FIX', gemma: 'Gemma CLI FIX', gptoss: 'GPT-OSS FIX'};
let cacheBeforeGemma = null;
async function postJson(url, body) {
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  return r.json();
}

async function loadModelInfo(m) {
  const ctHint = document.getElementById('ctHint');
  const sHint = document.getElementById('samplingHint');
  const defOpt = document.getElementById('samplingDefaultOpt');
  ctHint.textContent = ''; sHint.textContent = '';
  showTurbo(m.path, false);
  defOpt.textContent = 'Default (llama.cpp-Standard)';
  try {
    const d = await postJson('/api/model-info', {path: m.path, build: document.getElementById('buildSel').value});
    if (!d.ok || selectedModel !== m) return;
    showTurbo(m.path, d.moe_cache);
    const radio = document.querySelector('input[name="chatTemplate"][value="' + d.template + '"]');
    if (radio) radio.checked = true;
    const k = document.getElementById('cacheTypeK'), v = document.getElementById('cacheTypeV');
    const gemma = d.arch.startsWith('gemma');
    if (gemma) {
      if (!cacheBeforeGemma) cacheBeforeGemma = [k.value, v.value];
      k.value = v.value = 'f16';
    } else if (cacheBeforeGemma) {
      [k.value, v.value] = cacheBeforeGemma;
      cacheBeforeGemma = null;
    }
    let info = 'GGUF: ' + (d.arch || '?');
    if (d.experts) info += ' · MoE mit ' + d.experts + ' Experten';
    if (d.ctx_train) info += ' · trainiert bis ' + Math.round(d.ctx_train / 1024) + 'k Kontext';
    info += ' → Vorlage: ' + CT_LABELS[d.template];
    if (gemma) info += ' · Cache auf f16 gestellt (empfohlen für Gemma)';
    ctHint.textContent = info;
    const parts = Object.entries(d.sampling).map(([n, x]) => n + ' ' + x);
    if (parts.length) {
      defOpt.textContent = 'Default (Empfehlung des Modells)';
      sHint.textContent = 'Modell empfiehlt: ' + parts.join(' · ') + ' – gilt bei „Default“.';
    }
    updatePreview();
    scheduleFitCheck(100);
  } catch {}
}

// ── MoE-Cache (Turbo): Schalter nur bei MoE-Modell und passendem Build, je Modell gemerkt ──
let turboShown = false;
function turboOn() { return turboShown && document.getElementById('moeTurbo').checked; }
function showTurbo(path, available) {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem('turbo:' + path)) || {}; } catch {}
  turboShown = !!available;
  document.getElementById('turboGroup').style.display = turboShown ? 'flex' : 'none';
  document.getElementById('moeTurbo').checked = !!saved.on;
  document.getElementById('moeCache').value = saved.size || 'auto';
}
async function refreshTurbo() {
  const m = selectedModel;
  if (!m) return;
  try {
    const d = await postJson('/api/model-info', {path: m.path, build: document.getElementById('buildSel').value});
    if (selectedModel === m) { showTurbo(m.path, d.moe_cache); updatePreview(); scheduleFitCheck(); }
  } catch {}
}
['moeTurbo','moeCache'].forEach(id => document.getElementById(id).addEventListener('change', () => {
  if (selectedModel) {
    const data = {on: document.getElementById('moeTurbo').checked, size: document.getElementById('moeCache').value};
    try { localStorage.setItem('turbo:' + selectedModel.path, JSON.stringify(data)); } catch {}
  }
  updatePreview(); updateSummaries(); scheduleFitCheck(100);
}));
document.getElementById('buildSel').addEventListener('change', refreshTurbo);

// ── Speicher-Prognose (llama-fit-params) ─────────────────────
let fitTimer = null, fitSeq = 0;
function scheduleFitCheck(delay = 700) {
  clearTimeout(fitTimer);
  fitSeq++;
  fitTimer = setTimeout(runFitCheck, delay);
}

function fitLine(box, text, cls) {
  const d = document.createElement('div');
  d.className = cls || '';
  d.textContent = text;
  box.appendChild(d);
  return d;
}

function fitGb(mb) { return (mb / 1024).toFixed(1).replace('.', ',') + ' GB'; }

function fitSettings() {
  const v = id => document.getElementById(id).value;
  const on = id => document.getElementById(id).checked;
  return {
    model: selectedModel.path, build: v('buildSel'), ctx_size: parseInt(v('ctxSize')), ngl: parseInt(v('ngl')),
    cache_type_k: v('cacheTypeK'), cache_type_v: v('cacheTypeV'), flash_attn: on('flashAttn'),
    batch_size: parseInt(v('batchSize')), ubatch_size: parseInt(v('ubatchSize')),
    cpu_moe: on('cpuMoe'), n_cpu_moe: parseInt(v('nCpuMoe')),
    spec_type: v('specType'), model_draft: v('modelDraft').trim(),
    rpc_servers: rpcList(), rpc_dist: v('rpcDist'),
    moe_turbo: turboOn(), moe_cache: v('moeCache'),
  };
}

async function runFitCheck() {
  const box = document.getElementById('fitBox');
  const router = document.getElementById('routerMode').checked;
  if (router || !selectedModel) {
    box.textContent = '';
    fitLine(box, router ? 'Speicher-Prognose: im Router-Modus nicht verfügbar' : 'Speicher-Prognose: Modell wählen …', 'muted');
    setFitPill('', 'Prognose –');
    return;
  }
  const seq = fitSeq;
  box.textContent = '';
  fitLine(box, 'Speicher-Prognose wird berechnet …', 'muted');
  setFitPill('', 'Prognose …');
  try {
    const d = await postJson('/api/fit-check', fitSettings());
    if (seq === fitSeq) renderFit(d);
  } catch {
    if (seq === fitSeq) { box.textContent = ''; fitLine(box, 'Speicher-Prognose nicht möglich', 'muted'); setFitPill('', 'Prognose ?'); }
  }
}

function renderFit(d) {
  const box = document.getElementById('fitBox');
  box.textContent = '';
  if (d.status === 'unknown') { fitLine(box, 'Speicher-Prognose: ' + d.error, 'muted'); setFitPill('', 'Prognose ?'); return; }
  const label = {ok: '✓ Passt', warn: '⚠ Knapp', fail: '✕ Passt nicht'}[d.status];
  setFitPill(d.status, label + (d.vram ? ' · ' + fitGb(d.vram.need_mb) + ' / ' + fitGb(d.vram.free_mb) : ''));
  fitLine(box, label + (d.notes.length ? ' – ' + d.notes.join(' · ') : ''), 'fit-status ' + d.status);
  const g = d.vram;
  if (g) {
    fitLine(box, g.name + ': braucht ' + fitGb(g.need_mb) + ' · frei ' + fitGb(g.free_mb) + ' von ' + fitGb(g.total_mb));
    const bar = fitLine(box, '', 'fit-bar ' + (g.need_mb > g.free_mb ? 'fail' : g.free_mb - g.need_mb < 1024 ? 'warn' : ''));
    const fill = document.createElement('div');
    fill.style.width = Math.min(100, Math.round(g.need_mb / g.total_mb * 100)) + '%';
    bar.appendChild(fill);
    fitLine(box, 'Modell ' + fitGb(g.model_mb) + ' · Kontext ' + fitGb(g.context_mb) + ' · Rechenpuffer ' + fitGb(g.compute_mb) +
            (g.draft_mb ? ' · Draft ' + fitGb(g.draft_mb) : ''), 'muted');
    if (g.own_mb) fitLine(box, 'Frei inklusive ca. ' + fitGb(g.own_mb) + ' vom laufenden Server (wird beim Start beendet)', 'muted');
  } else {
    fitLine(box, 'Keine GPU erkannt – alles im Arbeitsspeicher', 'muted');
  }
  if (d.ram) fitLine(box, 'RAM: braucht ' + fitGb(d.ram.need_mb) + ' · verfügbar ' + fitGb(d.ram.free_mb));
  const sug = d.suggestion;
  if (sug) {
    const line = fitLine(box, 'Vorschlag von llama.cpp: GPU-Layer ' + sug.ngl +
                         (sug.n_cpu_moe ? ', CPU-MoE ' + sug.n_cpu_moe : ''));
    const btn = document.createElement('button');
    btn.textContent = 'Übernehmen';
    btn.onclick = () => {
      document.getElementById('ngl').value = sug.ngl;
      document.getElementById('cpuMoe').checked = !!sug.n_cpu_moe;
      if (sug.n_cpu_moe) document.getElementById('nCpuMoe').value = sug.n_cpu_moe;
      updatePreview();
      scheduleFitCheck(0);
    };
    line.appendChild(btn);
  }
}

['ctxSize','ngl','batchSize','ubatchSize','nCpuMoe','modelDraft'].forEach(id =>
  document.getElementById(id).addEventListener('input', () => scheduleFitCheck(1000)));
['cacheTypeK','cacheTypeV','flashAttn','cpuMoe','buildSel','specType','routerMode','modelDraftSelect'].forEach(id =>
  document.getElementById(id).addEventListener('change', () => scheduleFitCheck()));
['cacheTypeK','cacheTypeV'].forEach(id =>
  document.getElementById(id).addEventListener('change', () => { cacheBeforeGemma = null; }));

async function loadBuilds() {
  const sel = document.getElementById('buildSel');
  try {
    const names = await (await fetch('/api/builds')).json();
    names.forEach(n => sel.add(new Option(n, n)));
    let saved = null;
    try { saved = localStorage.getItem('build'); } catch {}
    if (names.includes(saved)) sel.value = saved;
    document.getElementById('buildGroup').style.display = names.length > 1 ? '' : 'none';
  } catch {}
}
document.getElementById('buildSel').addEventListener('change', e => {
  try { localStorage.setItem('build', e.target.value); } catch {}
});

const SAMPLING_PRESETS = {
  chat:     { t:0.70, r:1.10, k:40, p:0.90 },
  creative: { t:0.90, r:1.15, k:60, p:0.95 },
  code:     { t:0.50, r:1.15, k:30, p:0.85 },
};

function updateSamplingFields() {
  const sel = document.getElementById('samplingPreset');
  const cust = document.getElementById('samplingCustom');
  cust.style.display = sel.value === 'custom' ? 'block' : 'none';
}

document.getElementById('samplingPreset').addEventListener('change', () => {
  updateSamplingFields();
  updatePreview();
});

function getSamplingFlags() {
  const preset = document.getElementById('samplingPreset').value;
  if (preset === 'default') return '';
  if (preset === 'custom') {
    const t = document.getElementById('samplingTemp').value;
    const r = document.getElementById('samplingRepeat').value;
    const k = document.getElementById('samplingTopK').value;
    const p = document.getElementById('samplingTopP').value;
    return ' --temp ' + t + ' --repeat-penalty ' + r + ' --top-k ' + k + ' --top-p ' + p;
  }
  const v = SAMPLING_PRESETS[preset];
  return ' --temp ' + v.t + ' --repeat-penalty ' + v.r + ' --top-k ' + v.k + ' --top-p ' + v.p;
}

function updatePreview() {
  const routerMode = document.getElementById('routerMode').checked;
  if (!routerMode && !selectedModel) return;
  const ctx = document.getElementById('ctxSize').value;
  const ngl = document.getElementById('ngl').value;
  const port = document.getElementById('port').value;
  const threads = document.getElementById('threads').value;
  const cacheTypeK = document.getElementById('cacheTypeK').value;
  const cacheTypeV = document.getElementById('cacheTypeV').value;
  const batch = document.getElementById('batchSize').value;
  const ubatch = document.getElementById('ubatchSize').value;
  const mt = document.getElementById('maxTokens').value;
  const fa = document.getElementById('flashAttn').checked ? ' --flash-attn 1' : '';
  const mcp = document.getElementById('mcpProxy').checked ? ' --webui-mcp-proxy (lokale Adressen erlaubt, falls der Build das kennt) --host 127.0.0.1 --cors-origins (nur lokal, passend zum Build)' : '';
  const reasoning = ' --reasoning-format ' + document.getElementById('reasoning').value;
  const ct = document.querySelector('input[name="chatTemplate"]:checked');
  const ctFlag = ct && ct.value === 'qwen' ? ' --chat-template-file qwen_fixed.jinja' : ct && ct.value === 'gemma' ? ' --chat-template-file gemma_fixed.jinja' : ct && ct.value === 'gptoss' ? ' --chat-template-file gptoss_fixed.jinja' : '';
  if (ct && ct.value === 'gptoss') document.getElementById('reasoning').value = 'none';
  const specType = document.getElementById('specType').value;
  const specDraftNMax = document.getElementById('specDraftNMax').value;
  const modelDraft = document.getElementById('modelDraft').value.trim();
  let specFlags = '';
  if (specType !== 'none') {
    specFlags = ' --spec-type ' + specType + ' --spec-draft-n-max ' + specDraftNMax;
    if (modelDraft) specFlags += ' -md ' + modelDraft;
    if (specType === 'ngram-mod') specFlags += ' --spec-ngram-mod-n-match 24 --spec-ngram-mod-n-min 48 --spec-ngram-mod-n-max 64';
  }
  const cpuMoe = document.getElementById('cpuMoe').checked;
  const nCpuMoe = document.getElementById('nCpuMoe').value;
  let moeFlags = '';
  if (cpuMoe) moeFlags = ' --n-cpu-moe ' + nCpuMoe;
  const modelsMax = document.getElementById('modelsMax').value;
  const modelsPreset = document.getElementById('modelsPreset').value.trim();
  const modelsDir = (models_dirs.length ? models_dirs[0] : '');
  let cmdStr;
  if (routerMode) {
    cmdStr = '<span>llama-server</span> --models-dir ' + modelsDir +
      ' --models-max ' + modelsMax +
      (modelsPreset ? ' --models-preset ' + modelsPreset : '') +
      ' -ngl ' + ngl +
      ' --ctx-size ' + ctx + ' --threads ' + threads + ' --port ' + port +
      ' --cache-type-k ' + cacheTypeK + ' --cache-type-v ' + cacheTypeV +
      ' --batch-size ' + batch + ' --ubatch-size ' + ubatch +
      ' --n-predict ' + mt + fa + mcp + moeFlags + getSamplingFlags() + reasoning;
  } else {
    cmdStr = '<span>llama-server</span> -m ' + selectedModel.name +
      ' -ngl ' + ngl +
      ' --ctx-size ' + ctx + ' --threads ' + threads + ' --port ' + port +
      ' --cache-type-k ' + cacheTypeK + ' --cache-type-v ' + cacheTypeV +
      ' --batch-size ' + batch + ' --ubatch-size ' + ubatch +
      ' --n-predict ' + mt + fa + mcp + ctFlag + specFlags + moeFlags + getSamplingFlags() + reasoning;
  }
  const rpcs = rpcList();
  if (rpcs.length) cmdStr += ' --rpc ' + rpcs.join(',') + ' --device ‹lokale GPU›,' + rpcs.map((_, i) => 'RPC' + i).join(',') +
    (document.getElementById('rpcDist').value === 'gpu' ? ' --tensor-split ‹eigene GPU zuerst, wird beim Start berechnet›' : '');
  if (turboOn() && !routerMode && !rpcs.length) {
    const size = document.getElementById('moeCache').value;
    cmdStr = cmdStr.replace(/ --batch-size \S+ --ubatch-size \S+/, ' --batch-size 2048 --ubatch-size 1024')
      .replace(/ --n-cpu-moe \S+/, '');
    cmdStr += ' --n-cpu-moe 99 --moe-cache-mib ' + (size === 'auto' ? '‹Auto›' : size) +
      ' --fit off --lazy-mode on --load-mode mmap -ot per_layer_token_embd=CPU';
  }
  const extra = document.getElementById('extraFlags').value.trim();
  if (extra) cmdStr += ' ' + extra.replace(/&/g, '&amp;').replace(/</g, '&lt;');
  document.getElementById('cmdPreview').innerHTML = cmdStr;
}

['ctxSize','ngl','port','threads','batchSize','ubatchSize','maxTokens','specDraftNMax','nCpuMoe'].forEach(id =>
  document.getElementById(id).addEventListener('input', updatePreview)
);
['cacheTypeK','cacheTypeV'].forEach(id =>
  document.getElementById(id).addEventListener('change', updatePreview)
);
['mcpProxy','flashAttn','useJinja','cpuMoe','reasoning','routerMode'].forEach(id =>
  document.getElementById(id).addEventListener('change', () => {
    document.getElementById('btnStart').disabled = !(selectedModel || document.getElementById('routerMode').checked);
    updatePreview();
  })
);
document.getElementById('specType').addEventListener('change', updatePreview);
document.getElementById('modelsMax').addEventListener('input', updatePreview);
document.getElementById('modelsPreset').addEventListener('input', updatePreview);
document.querySelectorAll('input[name="chatTemplate"]').forEach(el =>
  el.addEventListener('change', updatePreview)
);
function suggestSpecType() {
  const draft = document.getElementById('modelDraft').value.trim().toLowerCase();
  if (!draft) return;
  const sel = document.getElementById('specType');
  if (draft.includes('mtp')) {
    if (sel.value !== 'draft-mtp') {
      // Nur vorschlagen, nicht überschreiben wenn User manuell gewählt hat
      // Aber wenn noch "none", dann setzen
      if (sel.value === 'none') sel.value = 'draft-mtp';
    }
  } else {
    if (sel.value === 'none') sel.value = 'draft';
  }
  updatePreview();
}
function loadMtpModels() {
  const sel = document.getElementById('modelDraftSelect');
  fetch('/api/mtp-models').then(r => r.json()).then(models => {
    sel.innerHTML = '<option value="">— kein MTP-Head —</option>';
    models.forEach(m => {
      const opt = document.createElement('option');
      opt.value = m.path;
      opt.textContent = m.name;
      sel.appendChild(opt);
    });
  }).catch(() => {});
}

document.getElementById('modelDraftSelect').addEventListener('change', () => {
  const sel = document.getElementById('modelDraftSelect');
  if (sel.value) {
    document.getElementById('modelDraft').value = sel.value;
  } else {
    document.getElementById('modelDraft').value = '';
  }
  suggestSpecType();
  updatePreview();
});

document.getElementById('modelDraft').addEventListener('input', () => {
  const sel = document.getElementById('modelDraftSelect');
  // Wenn manuell getippt, Select auf "eigener Pfad" setzen
  const val = document.getElementById('modelDraft').value.trim();
  let found = false;
  for (const opt of sel.options) {
    if (opt.value === val) { sel.value = val; found = true; break; }
  }
  if (!found && val) sel.value = '';
  suggestSpecType();
  updatePreview();
});
try { document.getElementById('extraFlags').value = localStorage.getItem('extraFlags') || ''; } catch {}
document.getElementById('extraFlags').addEventListener('input', e => {
  try { localStorage.setItem('extraFlags', e.target.value); } catch {}
});
['samplingTemp','samplingRepeat','samplingTopK','samplingTopP','extraFlags'].forEach(id =>
  document.getElementById(id).addEventListener('input', updatePreview)
);

// ── Server ───────────────────────────────────────────────────
async function startServer() {
  const routerMode = document.getElementById('routerMode').checked;
  if (!routerMode && !selectedModel) return;
  document.getElementById('btnStart').disabled = true;
  setStatus('starting', 'Starte Server...');
  addLog('Starte: ' + (routerMode ? 'Router-Modus' : selectedModel.name));
  const body = {
    router_mode: routerMode,
    build: document.getElementById('buildSel').value,
    model: routerMode ? '' : selectedModel.path,
    models_dir: '',
    models_max: routerMode ? parseInt(document.getElementById('modelsMax').value) : 1,
    models_preset: routerMode ? document.getElementById('modelsPreset').value.trim() : '',

    ctx_size: parseInt(document.getElementById('ctxSize').value),
    ngl: parseInt(document.getElementById('ngl').value),
    port: parseInt(document.getElementById('port').value),
    threads: parseInt(document.getElementById('threads').value),
    cache_type_k: document.getElementById('cacheTypeK').value,
    cache_type_v: document.getElementById('cacheTypeV').value,
    batch_size: parseInt(document.getElementById('batchSize').value),
    ubatch_size: parseInt(document.getElementById('ubatchSize').value),
    max_tokens: parseInt(document.getElementById('maxTokens').value),
    flash_attn: document.getElementById('flashAttn').checked,
    mcp_proxy: document.getElementById('mcpProxy').checked,
    use_jinja: document.getElementById('useJinja').checked,
    chat_template: document.querySelector('input[name="chatTemplate"]:checked')?.value || '',
    reasoning: document.getElementById('reasoning').value,
    spec_type: document.getElementById('specType').value,
    spec_draft_n_max: parseInt(document.getElementById('specDraftNMax').value),
    model_draft: document.getElementById('modelDraft').value.trim(),
    cpu_moe: document.getElementById('cpuMoe').checked,
    n_cpu_moe: parseInt(document.getElementById('nCpuMoe').value),
    sampling_preset: document.getElementById('samplingPreset').value,
    sampling_temp: parseFloat(document.getElementById('samplingTemp').value),
    sampling_repeat: parseFloat(document.getElementById('samplingRepeat').value),
    sampling_top_k: parseInt(document.getElementById('samplingTopK').value),
    sampling_top_p: parseFloat(document.getElementById('samplingTopP').value),
    extra_flags: document.getElementById('extraFlags').value.trim(),
    rpc_servers: rpcList(), rpc_dist: document.getElementById('rpcDist').value,
    moe_turbo: turboOn(), moe_cache: document.getElementById('moeCache').value,
  };
  try {
    let d = await postJson('/api/start', body);
    if (d.external && confirm(d.error + (d.external.model ? '\nModell: ' + d.external.model : '') +
                              '\n\nDiesen Server beenden und neu starten?')) {
      d = await postJson('/api/start', Object.assign({stop_external: true}, body));
    }
    if (d.ok) {
      localStorage.setItem('ctxSize', body.ctx_size);
      localStorage.setItem('maxTokens', body.max_tokens);
      document.getElementById('btnStop').disabled = false;
      document.getElementById('btnChat').disabled = false;
      document.getElementById('btnLlama').disabled = false;
      externalServer = false;
      chatStale = true;
      pollStatus();
      scheduleFitCheck(8000);
    } else {
      setStatus('error', 'Fehler: ' + d.error);
      addLog('Fehler: ' + d.error);
      document.getElementById('btnStart').disabled = false;
    }
  } catch(e) {
    setStatus('error', 'Fehler: ' + e.message);
    document.getElementById('btnStart').disabled = false;
  }
}

let externalServer = false;

async function stopServer() {
  if (externalServer && !confirm('Dieser llama-server wurde nicht von diesem Launcher gestartet.\nTrotzdem beenden?')) return;
  const d = await postJson('/api/stop', {stop_external: externalServer});
  if (!d.ok) { setStatus('error', 'Fehler: ' + d.error); return; }
  externalServer = false;
  clearInterval(pollInterval);
  scheduleFitCheck(1500);
  setStatus('stopped', 'Server gestoppt');
  addLog('Server gestoppt.');
  document.getElementById('btnStart').disabled = !(selectedModel || document.getElementById('routerMode').checked);
  document.getElementById('btnStop').disabled = true;
  document.getElementById('btnChat').disabled = true;
  document.getElementById('btnLlama').disabled = true;
}

function pollStatus() {
  clearInterval(pollInterval);
  pollInterval = setInterval(async () => {
    try {
      const r = await fetch('/api/status');
      const d = await r.json();
      if (d.log_line) addLog(d.log_line);
      if (d.running) {
        showRunning(d);
      } else {
        setStatus('stopped', 'Server beendet – siehe Log');
        document.getElementById('secLog').open = true;
        clearInterval(pollInterval);
        document.getElementById('btnStart').disabled = !(selectedModel || document.getElementById('routerMode').checked);
        document.getElementById('btnStop').disabled = true;
        document.getElementById('btnChat').disabled = true;
        document.getElementById('btnLlama').disabled = true;
      }
    } catch {}
  }, 1500);
}

// ── Rolle: Host (llama-server) oder Helfer (ggml-rpc-server) ─────────────
const $id = id => document.getElementById(id);
let role = localStorage.getItem('role') === 'helper' ? 'helper' : 'host';
let helperRunning = false, helperTimer = null;
const rpcState = {};
function rpcList() {
  return $id('rpcServers').value.split(/[\s,;]+/).filter(Boolean).map(a => a.includes(':') ? a : a + ':50052');
}
const fmtRate = k => k == null ? '–' : (k >= 1024 ? (k / 1024).toFixed(1).replace('.', ',') + ' MB/s' : k + ' KB/s');
const fmtMb = mb => (mb / 1024).toFixed(1).replace('.', ',') + ' GB';
function setRole(r, force) {
  if (!force) {
    if (r === role) return;
    const busy = role === 'helper' ? helperRunning : !$id('btnStop').disabled;
    if (busy) { addLog('Erst stoppen, dann die Rolle wechseln.'); $id('secLog').open = true; return; }
  }
  role = r;
  localStorage.setItem('role', r);
  document.body.classList.toggle('role-helper', r === 'helper');
  $id('roleHost').classList.toggle('on', r !== 'helper');
  $id('roleHelper').classList.toggle('on', r === 'helper');
  $id('roleHint').textContent = r === 'helper' ? 'stellt diese GPU einem anderen Rechner zur Verfügung'
                                                : 'lädt ein Modell und startet llama-server';
  clearInterval(helperTimer);
  if (r === 'helper') {
    $id('btnStart').disabled = helperRunning;
    $id('btnStop').disabled = !helperRunning;
    if (!helperRunning) setStatus('stopped', 'Helfer gestoppt');
    pollHelper();
    helperTimer = setInterval(pollHelper, 2000);
  } else {
    $id('btnStart').disabled = !(selectedModel || $id('routerMode').checked);
    $id('btnStop').disabled = true;
    setStatus('stopped', 'Server gestoppt');
    checkRunning();
  }
}
function startAction() { return role === 'helper' ? startHelper() : startServer(); }
function stopAction() { return role === 'helper' ? stopHelper() : stopServer(); }

['helperPort', 'helperBind', 'helperCache'].forEach(id => {
  const el = $id(id), key = 'helper:' + id, saved = localStorage.getItem(key);
  if (saved !== null) { if (el.type === 'checkbox') el.checked = saved === '1'; else el.value = saved; }
  el.addEventListener('change', () => localStorage.setItem(key, el.type === 'checkbox' ? (el.checked ? '1' : '0') : el.value));
});

async function startHelper() {
  $id('btnStart').disabled = true;
  setStatus('starting', 'Starte Helfer …');
  try {
    const d = await postJson('/api/helper/start', {
      build: $id('helperBuild').value, port: parseInt($id('helperPort').value) || 50052,
      bind: $id('helperBind').value, cache: $id('helperCache').checked});
    if (!d.ok) { setStatus('error', 'Fehler: ' + d.error); addLog('Fehler: ' + d.error); $id('btnStart').disabled = false; return; }
    helperRunning = true;
    $id('btnStop').disabled = false;
    addLog('Helfer gestartet: ' + d.address);
    pollHelper();
  } catch (e) { setStatus('error', 'Fehler: ' + e.message); $id('btnStart').disabled = false; }
}
async function stopHelper() {
  try { await postJson('/api/helper/stop', {}); } catch {}
  helperRunning = false;
  setStatus('stopped', 'Helfer gestoppt');
  $id('btnStart').disabled = false;
  $id('btnStop').disabled = true;
  pollHelper();
}
function copyHelperAddr() {
  const t = $id('helperAddr').textContent;
  if (navigator.clipboard) navigator.clipboard.writeText(t).then(() => addLog('Kopiert: ' + t)).catch(() => {});
}
async function pollHelper() {
  try {
    const d = await (await fetch('/api/helper/status')).json();
    if (role !== 'helper') return;
    if (d.log_line) addLog(d.log_line);
    const sel = $id('helperBuild');
    if (!sel.options.length && d.rpc_builds) {
      d.rpc_builds.forEach(n => sel.add(new Option(n, n)));
      const saved = localStorage.getItem('helperBuild');
      if (d.rpc_builds.includes(saved)) sel.value = saved;
      else if (d.rpc_builds.includes($id('buildSel').value)) sel.value = $id('buildSel').value;
      sel.addEventListener('change', () => localStorage.setItem('helperBuild', sel.value));
      if (!d.rpc_builds.length) sel.add(new Option('kein Build mit RPC', ''));
    }
    const was = helperRunning;
    helperRunning = !!d.running;
    const port = d.port || parseInt($id('helperPort').value) || 50052;
    if (d.running && d.port && document.activeElement !== $id('helperPort')) $id('helperPort').value = d.port;
    $id('helperAddr').textContent = d.ip ? d.ip + ':' + port : 'keine Netzwerkadresse';
    const notes = [];
    if (!d.rpc_builds || !d.rpc_builds.length) notes.push('Kein Build mit ggml-rpc-server gefunden (llama.cpp mit -DGGML_RPC=ON bauen).');
    if (d.wifi) notes.push('Verbindung über WLAN (' + d.iface + '): mit Kabel überträgt RPC deutlich schneller.');
    if (d.server_running && !helperRunning) notes.push('Ein llama-server läuft noch; beim Start des Helfers wird er beendet.');
    $id('helperNote').textContent = notes.join(' ');
    $id('helperNote').className = 'helper-note' + (notes.length ? ' warn' : '');
    const peers = d.peers || [];
    if (helperRunning) {
      setStatus('running', 'Helfer läuft · ' + (d.ip || d.bind) + ':' + port + ' · ' +
        (peers.length ? 'verbunden mit ' + peers.join(', ') : 'wartet auf Host'));
      setSum('sumHelper', peers.length ? peers.length + ' Host verbunden' : 'wartet auf Host');
    } else {
      if (was) setStatus(d.exit_code > 0 ? 'error' : 'stopped',
        d.exit_code > 0 ? 'Helfer beendet (Code ' + d.exit_code + '), siehe Log' : 'Helfer gestoppt');
      setSum('sumHelper', 'gestoppt');
    }
    $id('btnStart').disabled = helperRunning;
    $id('btnStop').disabled = !helperRunning;
    $id('mNet').textContent = d.net ? '↓ ' + fmtRate(d.net.rx_kbs) : '–';
    $id('mNetSub').textContent = (d.net ? '↑ ' + fmtRate(d.net.tx_kbs) + ' · ' : '') + (d.iface ? d.iface + (d.wifi ? ' · WLAN' : ' · Kabel') : '');
    $id('mPeers').textContent = !helperRunning ? 'Helfer gestoppt' : (peers.length ? peers.join(', ') : 'noch keiner verbunden');
    $id('mPeersSub').textContent = helperRunning
      ? [d.protocol ? 'RPC ' + d.protocol : '', d.build, d.cache ? 'Cache an' : 'Cache aus'].filter(Boolean).join(' · ') : ' ';
  } catch {}
  try {
    const s = await (await fetch('/api/sensors', {signal: AbortSignal.timeout(5000)})).json();
    const g = s.gpu;
    if (g) {
      $id('mUtil').textContent = Math.round(g.util) + ' %';
      $id('mTemp').textContent = Math.round(g.temp) + ' °C';
      $id('mVram').textContent = fmtMb(g.vram_used);
      $id('mVramSub').textContent = 'von ' + fmtMb(g.vram_total);
      $id('mPower').textContent = Math.round(g.power) + ' W';
      $id('mFan').textContent = isNaN(g.fan) ? ' ' : 'Lüfter ' + Math.round(g.fan) + ' %';
    }
  } catch {}
}

function renderRpc() {
  const list = $id('rpcList'), rpcs = rpcList();
  list.textContent = '';
  let freeMb = 0, ok = 0;
  rpcs.forEach(a => {
    const x = rpcState[a], row = document.createElement('div');
    row.className = 'rpc-item' + (x ? (x.ok ? ' ok' : ' bad') : '');
    const l = document.createElement('span'), r = document.createElement('span');
    l.textContent = a; r.className = 'rpc-state';
    r.textContent = !x ? 'nicht geprüft' : (x.ok ? 'bereit · ' + fmtMb(x.free_mb) + ' frei von ' + fmtMb(x.total_mb) : x.error);
    if (x && x.ok) { freeMb += x.free_mb; ok++; }
    row.append(l, r); list.appendChild(row);
  });
  setSum('sumRpc', !rpcs.length ? 'aus' : rpcs.length + ' Helfer' + (ok ? ' · ' + ok + ' bereit · ' + fmtMb(freeMb) + ' frei' : ''));
}
async function checkRpc() {
  const servers = rpcList();
  if (!servers.length) { $id('rpcList').innerHTML = '<span class="muted">Keine Helfer eingetragen.</span>'; return; }
  $id('rpcList').innerHTML = '<span class="muted">Prüfe ' + servers.length + ' Helfer …</span>';
  try {
    const d = await postJson('/api/rpc/check', {servers, build: $id('buildSel').value});
    if (d.ok) d.servers.forEach(x => { rpcState[x.addr] = x; });
  } catch (e) { addLog('RPC-Prüfung fehlgeschlagen: ' + e.message); }
  renderRpc();
}
(() => {
  const ds = $id('rpcDist'), el = $id('rpcServers');
  ds.value = localStorage.getItem('rpcDist') || 'gpu';
  el.value = localStorage.getItem('rpcServers') || '';
  ds.addEventListener('change', () => { localStorage.setItem('rpcDist', ds.value); updatePreview(); scheduleFitCheck(0); });
  let t = null;
  el.addEventListener('input', () => {
    localStorage.setItem('rpcServers', el.value);
    updatePreview(); renderRpc();
    clearTimeout(t); t = setTimeout(() => scheduleFitCheck(0), 900);
  });
  renderRpc();
})();
fetch('/api/helper/status').then(r => r.json()).then(d => {
  if (d.running) { helperRunning = true; setRole('helper', true); } else setRole(role, true);
}).catch(() => setRole(role, true));

function showRunning(d) {
  externalServer = d.external;
  setStatus('running', (d.external ? 'Laeuft extern' : 'Laeuft') + ' · Port ' + d.port + ' · ' + d.model);
  ['btnStop', 'btnChat', 'btnLlama'].forEach(id => document.getElementById(id).disabled = false);
}

// Beim Öffnen der Seite: läuft schon ein Server (eigener oder fremder)?
async function checkRunning() {
  try {
    const d = await (await fetch('/api/status')).json();
    if (!d.running) return;
    document.getElementById('port').value = d.port;
    showRunning(d);
    if (d.log_line) addLog(d.log_line);
    pollStatus();
  } catch {}
}

function setStatus(state, text) {
  if (state === 'error') document.getElementById('secLog').open = true;
  document.getElementById('statusTxt').title = text;
  const dot = document.getElementById('dot');
  const txt = document.getElementById('statusTxt');
  dot.className = 'dot' + (state === 'running' ? ' running' : state === 'error' ? ' error' : '');
  txt.className = 'status-txt' + (state === 'running' ? ' running' : state === 'error' ? ' error' : '');
  txt.textContent = text;
}

function addLog(line) {
  const log = document.getElementById('log');
  log.textContent = (log.textContent + '\n' + line).split('\n').slice(-500).join('\n');
  log.scrollTop = log.scrollHeight;
  updateSummaries();
}

function openChat() {
  const port = document.getElementById('port').value;
  if (window.VINCENT_APP) { showChat(port); return; }
  window.open('/chat?port=' + port, '_blank');
}

// App-Fenster: der Chat liegt als eigene Ebene über dem Launcher, beide Seiten bleiben erhalten
let chatFrame = null, chatPort = '', chatStale = false;
function showChat(port) {
  if (!chatFrame) {
    chatFrame = document.createElement('iframe');
    chatFrame.id = 'chatFrame';
    chatFrame.allow = 'autoplay; clipboard-write';
    chatFrame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;border:0;z-index:1000;background:#0c0c0e;';
    document.body.appendChild(chatFrame);
  }
  if (chatPort !== port) { chatPort = port; chatFrame.src = '/chat?port=' + port; }
  else if (chatStale && chatFrame.contentWindow.connect) chatFrame.contentWindow.connect();
  chatStale = false;
  chatFrame.style.display = 'block';
  document.body.style.overflow = 'hidden';
}
window.addEventListener('message', e => {
  if (e.origin !== location.origin || e.data !== 'vincent:launcher' || !chatFrame) return;
  chatFrame.style.display = 'none';
  document.body.style.overflow = '';
});

// App-Fenster: Modell und Einstellungen über Neustarts hinweg merken
const REMEMBER = ['ctxSize','ngl','port','threads','cacheTypeK','cacheTypeV','batchSize','ubatchSize','maxTokens',
  'flashAttn','mcpProxy','useJinja','reasoning','routerMode','modelsMax','modelsPreset','cpuMoe','nCpuMoe',
  'specType','specDraftNMax','modelDraft','samplingPreset','samplingTemp','samplingRepeat','samplingTopK','samplingTopP'];
function saveSettings() {
  const data = {model: selectedModel ? selectedModel.path : '', values: {}};
  REMEMBER.forEach(id => {
    const el = document.getElementById(id);
    data.values[id] = el.type === 'checkbox' ? el.checked : el.value;
  });
  data.template = document.querySelector('input[name="chatTemplate"]:checked')?.value || '';
  try { localStorage.setItem('settings', JSON.stringify(data)); } catch {}
}
async function restoreSettings(modelsLoaded) {
  await modelsLoaded;
  let data = null;
  try { data = JSON.parse(localStorage.getItem('settings')); } catch {}
  if (data) {
    const item = [...document.querySelectorAll('#modelList .model-item')].find(el => el.modelPath === data.model);
    if (item) await selectModel(item.model, item);     // erst die Vorschläge aus dem Modell, dann das Gemerkte
    REMEMBER.forEach(id => {
      const el = document.getElementById(id), value = data.values?.[id];
      if (value === undefined) return;
      if (el.type === 'checkbox') el.checked = value; else el.value = value;
      el.dispatchEvent(new Event('change', {bubbles: true}));
    });
    const radio = document.querySelector('input[name="chatTemplate"][value="' + data.template + '"]');
    if (radio) radio.checked = true;
    updateSamplingFields(); updatePreview(); updateSummaries(); scheduleFitCheck(400);
  }
  setInterval(saveSettings, 1000);
  window.addEventListener('pagehide', saveSettings);
}

function openLlama() {
  const port = document.getElementById('port').value;
  window.open('http://localhost:' + port, '_blank');
}

loadDirs();
const buildsLoaded = loadBuilds();
const modelsLoaded = loadModels();
checkRunning();
if (window.VINCENT_APP) restoreSettings(Promise.all([buildsLoaded, modelsLoaded]));

function showAbout() { document.getElementById('aboutOverlay').classList.add('show'); }
function hideAbout() { document.getElementById('aboutOverlay').classList.remove('show'); }
document.addEventListener('keydown', e => { if (e.key === 'Escape') hideAbout(); });
</script>

<div class="overlay" id="aboutOverlay" onclick="if(event.target===this)hideAbout()">
  <div class="modal">
    <button class="modal-close" onclick="hideAbout()">✕</button>
    <div class="modal-title">bagueDev Community Launcher</div>
    <div class="modal-sub">Developed by bagueDev</div>
    <div class="modal-links">
      <a href="https://github.com/bagueDev" target="_blank" rel="noopener">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z"/></svg>
        github.com/bagueDev
      </a>
      <a href="https://youtube.com/@bagueDev" target="_blank" rel="noopener">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M23.498 6.186a3.016 3.016 0 00-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 00.502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 002.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 002.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>
        youtube.com/@bagueDev
      </a>
    </div>
    <div class="modal-section">Frameworks</div>
    <div class="modal-grid">
      <span class="cat">Inference</span><span class="val">llama.cpp</span>
      <span class="cat">Server</span><span class="val">uvicorn · h11</span>
      <span class="cat">MCP</span><span class="val">MCP Python SDK</span>
      <span class="cat">HTTP</span><span class="val">requests · http.server</span>
      <span class="cat">Scraping</span><span class="val">beautifulsoup4 · crawl4ai</span>
      <span class="cat">Media</span><span class="val">yt-dlp</span>
      <span class="cat">Trends</span><span class="val">pytrends · ddgs</span>
      <span class="cat">Browser</span><span class="val">Playwright</span>
      <span class="cat">Database</span><span class="val">ChromaDB</span>
    </div>
  </div>
</div>
</body>
</html>"""

HTML_CHAT = r"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>bagueDev Chat</title>
<link rel="icon" type="image/png" href="data:image/png;base64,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">

<style>
  :root {
    --bg: #0a0a0f;--surface: #111118;--border: #1e1e2e;--accent: #ff6b35;
    --accent2: #e040fb;--text: #e8e8f0;--muted: #555570;--green: #00e5a0;
    --mono: monospace;--sans: sans-serif;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    background: var(--bg);color: var(--text);font-family: var(--mono);
    height: 100vh;display: grid;
    grid-template-rows: auto 1fr auto;grid-template-columns: minmax(0,1fr) 339px;
    grid-template-areas: "header header" "chat sidebar" "input sidebar";
    overflow: hidden;
  }
  header {
    grid-area: header;padding: 14px 24px;border-bottom: 1px solid var(--border);
    display: flex;align-items: center;gap: 12px;background: var(--surface);
  }
  .back-btn {
    background: transparent;color: var(--muted);border: 1px solid var(--border);
    border-radius: 6px;padding: 6px 12px;font-family: var(--mono);font-size: 0.72rem;
    cursor: pointer;height: 30px;transition: color .2s,border-color .2s;
  }
  .back-btn:hover { color: var(--text); border-color: var(--muted); }
  .logo { font-family: var(--sans);font-weight: 800;font-size: 1.1rem;color: var(--accent);letter-spacing: -0.02em; }
  .logo span { color: var(--text); }
  .status-dot { width: 8px;height: 8px;border-radius: 50%;background: var(--muted);transition: background .3s;flex-shrink: 0; }
  .status-dot.online { background: var(--green);box-shadow: 0 0 8px var(--green); }
  .status-dot.error { background: var(--accent); }
  .status-text { font-size: 0.7rem;color: var(--muted);letter-spacing: .05em;text-transform: uppercase; }
  .model-badge { margin-left: auto;font-size: 0.65rem;color: var(--muted);background: var(--border);padding: 4px 10px;border-radius: 4px;max-width: 300px;overflow: hidden;text-overflow: ellipsis;white-space: nowrap; }
  #chat { grid-area: chat;overflow-y: auto;padding: 20px 24px;display: flex;flex-direction: column;gap: 16px;scrollbar-width: thin;scrollbar-color: var(--border) transparent; }
  .msg { display: flex;gap: 12px;animation: fadeUp 0.2s ease; }
  @keyframes fadeUp { from { opacity: 0;transform: translateY(6px); } to { opacity: 1;transform: translateY(0); } }
  .msg-role { font-size: 0.6rem;text-transform: uppercase;letter-spacing: .1em;padding-top: 3px;flex-shrink: 0;width: 40px; }
  .msg.user .msg-role { color: var(--accent); }
  .msg.assistant .msg-role { color: var(--accent2); }
  .msg.system .msg-role { color: var(--muted); }
  .msg-content { font-size: 0.85rem;line-height: 1.7;color: var(--text);flex: 1;white-space: pre-wrap;word-break: break-word; }
  .msg.user .msg-content { color: #c8c8e0; }
  .cursor { display: inline-block;width: 2px;height: 1em;background: var(--accent2);animation: blink .8s infinite;vertical-align: text-bottom;margin-left: 2px; }
  @keyframes blink { 0%,100% { opacity: 1; } 50% { opacity: 0; } }
  .input-area { grid-area: input;padding: 16px 24px 20px;border-top: 1px solid var(--border);background: var(--surface);display: flex;gap: 10px;align-items: flex-end; }
  textarea { flex: 1;background: var(--bg);border: 1px solid var(--border);border-radius: 8px;color: var(--text);font-family: var(--mono);font-size: 0.85rem;padding: 10px 14px;resize: none;min-height: 44px;max-height: 140px;outline: none;transition: border-color .2s;line-height: 1.5; }
  textarea:focus { border-color: var(--accent); }
  textarea::placeholder { color: var(--muted); }
  button { background: var(--accent);color: #000;border: none;border-radius: 8px;padding: 10px 18px;font-family: var(--sans);font-weight: 700;font-size: 0.8rem;cursor: pointer;transition: opacity .2s,transform .1s;white-space: nowrap;height: 44px;letter-spacing: .03em; }
  button:hover { opacity: .85; }
  button:active { transform: scale(.97); }
  button:disabled { opacity: .3;cursor: not-allowed; }
  .btn-clear { background: transparent;color: var(--muted);border: 1px solid var(--border);font-family: var(--mono);font-weight: 400;font-size: .75rem; }
  aside { grid-area: sidebar;border-left: 1px solid var(--border);background: var(--surface);padding: 20px 16px;overflow-y: auto;display: flex;flex-direction: column;gap: 6px;scrollbar-width: thin;scrollbar-color: var(--border) transparent; }
  .section-title { font-family: var(--sans);font-size: .65rem;text-transform: uppercase;letter-spacing: .12em;color: var(--muted);margin-bottom: 10px; }
  /* Aufklappbare Abschnitte in der Seitenleiste */
  .side-sec { border: 1px solid var(--border);border-radius: 8px;background: var(--bg);flex-shrink: 0; }
  .side-sec > summary { list-style: none;cursor: pointer;display: flex;align-items: center;gap: 8px;padding: 10px 12px;user-select: none; }
  .side-sec > summary::-webkit-details-marker { display: none; }
  .side-sec > summary::before { content: '▸';color: var(--muted);font-size: .7rem;transition: transform .15s; }
  .side-sec[open] > summary::before { transform: rotate(90deg); }
  .side-sec > summary .section-title { margin: 0;flex-shrink: 0; }
  .side-sec > summary:hover .section-title { color: var(--text); }
  .side-sum { flex: 1;min-width: 0;text-align: right;font-size: .65rem;color: var(--text);opacity: .7;overflow: hidden;text-overflow: ellipsis;white-space: nowrap; }
  .side-sec[open] .side-sum { opacity: .35; }
  .side-body { padding: 0 12px 12px; }
  #sendBtn.stop { background: #ef4444;color: #fff; }
  .input-area { flex-wrap: wrap; }
  .input-area textarea { min-width: 220px; }
  header .model-badge { min-width: 0; }
  @media (max-width: 1150px) {
    .input-area textarea { flex-basis: 100%; }
    #sendBtn { margin-left: auto; }
  }
  .stat-grid { display: grid;grid-template-columns: 1fr 1fr;gap: 8px; }
  .stat-card { background: var(--bg);border: 1px solid var(--border);border-radius: 6px;padding: 10px 12px; }
  .stat-label { font-size: .6rem;color: var(--muted);text-transform: uppercase;letter-spacing: .08em;margin-bottom: 4px; }
  .stat-value { font-size: 1.1rem;font-weight: 600;color: var(--text); }
  .stat-value.green { color: var(--green); }
  .stat-value.orange { color: var(--accent); }
  .stat-value.purple { color: var(--accent2); }
  .stat-value.blue { color: #60a5fa; }
  .token-bar-wrap { background: var(--bg);border: 1px solid var(--border);border-radius: 6px;padding: 10px 12px; }
  .token-bar-label { display: flex;justify-content: space-between;font-size: .65rem;color: var(--muted);margin-bottom: 6px; }
  .token-bar { height: 4px;background: var(--border);border-radius: 2px;overflow: hidden; }
  .token-bar-fill { height: 100%;background: linear-gradient(90deg,var(--green),var(--accent2));border-radius: 2px;transition: width .3s;width: 0%; }
  .api-block { background: var(--bg);border: 1px solid var(--border);border-radius: 6px;padding: 10px 12px; }
  .api-url { font-size: .7rem;color: var(--green);word-break: break-all;margin-bottom: 8px; }
  .api-snippet { font-size: .62rem;color: var(--muted);line-height: 1.6;white-space: pre;overflow-x: auto; }
  .dev-links { display: flex;flex-direction: column;gap: 8px; }
  .dev-link { display: flex;align-items: center;gap: 8px;color: var(--muted);text-decoration: none;font-size: .7rem;padding: 6px 8px;border-radius: 6px;background: var(--bg);border: 1px solid var(--border);transition: color .15s,border-color .15s; }
  .dev-link:hover { color: var(--fg);border-color: var(--accent); }
  .dev-icon { width: 16px;height: 16px;flex-shrink: 0; }
  .empty-state { text-align: center;padding: 40px 20px;color: var(--muted);font-size: .8rem;line-height: 1.8; }
  .empty-state .big { font-size: 2rem;margin-bottom: 8px; }
  .sysprompt { width: 100%;height: 80px;background: var(--bg);border: 1px solid var(--border);border-radius: 6px;color: var(--text);font-family: var(--mono);font-size: .72rem;padding: 8px 10px;resize: vertical;outline:none;transition: border-color .2s; }
  .sysprompt:focus { border-color: var(--accent); }
  .sensor-grid { display: grid;grid-template-columns: 1fr 1fr;gap: 6px; }
  .sensor-card { background: var(--bg);border: 1px solid var(--border);border-radius: 6px;padding: 8px 10px; }
  .sensor-label { font-size: .55rem;color: var(--muted);text-transform: uppercase;letter-spacing: .08em;margin-bottom: 2px; }
  .sensor-value { font-size: .85rem;font-weight: 600;color: var(--text); }
  .sensor-value.hot { color: var(--accent); }
  .sensor-value.cool { color: var(--green); }
  .btn-about{background:transparent;color:var(--muted);border:1px solid var(--border);border-radius:6px;padding:4px 10px;font-family:var(--mono);font-size:.72rem;cursor:pointer;transition:color .2s,border-color .2s;flex-shrink:0;height:30px;}
  .btn-about:hover{color:var(--text);border-color:var(--muted);}
  .overlay{display:none;position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.6);backdrop-filter:blur(2px);align-items:center;justify-content:center;}
  .overlay.show{display:flex;}
  .modal{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:28px 32px;max-width:420px;width:90%;max-height:80vh;overflow-y:auto;position:relative;animation:fadeUp .2s ease;}
  .modal-close{position:absolute;top:12px;right:16px;background:none;border:none;color:var(--muted);font-size:1.2rem;cursor:pointer;padding:4px;line-height:1;}
  .modal-close:hover{color:var(--text);}
  .modal-title{font-family:var(--sans);font-weight:800;font-size:1.1rem;color:var(--accent);margin-bottom:4px;}
  .modal-sub{font-size:.65rem;color:var(--muted);text-transform:uppercase;letter-spacing:.12em;margin-bottom:16px;}
  .modal-section{font-size:.6rem;color:var(--muted);text-transform:uppercase;letter-spacing:.1em;margin-top:16px;margin-bottom:8px;}
  .modal-links{display:flex;gap:16px;margin-bottom:12px;}
  .modal-links a{color:var(--muted);text-decoration:none;font-size:.75rem;display:inline-flex;align-items:center;gap:5px;transition:color .15s;}
  .modal-links a:hover{color:var(--accent2);}
  .modal-grid{display:grid;grid-template-columns:auto 1fr;gap:4px 16px;font-size:.72rem;line-height:1.8;}
  .modal-grid .cat{color:var(--muted);white-space:nowrap;}
  .modal-grid .val{color:var(--text);}
</style>
</head>
<body>

<header>
  <button class="back-btn" onclick="window.parent !== window ? window.parent.postMessage('vincent:launcher', location.origin) : window.location.href='/'">&#8592; Launcher</button>
  <div class="logo">bagueDev<span> Chat</span></div>
  <div class="status-dot" id="statusDot"></div>
  <div class="status-text" id="statusText">verbinde...</div>
  <div class="model-badge" id="modelBadge">&#8212;</div>
  <button class="btn-about" onclick="showAbout()" title="About">ℹ</button>
</header>

<div id="chat">
  <div class="empty-state"><div class="big">&#9889;</div>Verbinde mit llama-server...</div>
</div>

<div class="input-area">
  <textarea id="input" placeholder="Nachricht... (Enter = senden, Shift+Enter = Zeilenumbruch)" rows="1"></textarea>
  <button class="btn-clear" onclick="clearChat()">Leeren</button>
  <button class="btn-clear" onclick="exportChat()">Export MD</button>
  <label class="btn-clear" style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;" title="Antwort vorlesen (Kokoro, EN/DE)">
    <input type="checkbox" id="ttsSpeak" style="width:14px;height:14px;cursor:pointer;">&#128266;
  </label>
  <select id="ttsVoice" class="btn-clear" style="cursor:pointer;" title="TTS-Stimme (EN/DE)">
    <option value="am_liam" selected>Liam (EN)</option>
    <option value="af_heart">Heart (EN)</option>
    <option value="af_bella">Bella (EN)</option>
    <option value="bf_emma">Emma (EN)</option>
    <option value="DE Thorsten (m)">Thorsten (DE)</option>
    <option value="DE Martin (m)">Martin (DE)</option>
    <option value="DE Victoria (w)">Victoria (DE)</option>
  </select>
  <button id="sendBtn" onclick="sendOrStop()" disabled>Senden</button>
</div>
<audio id="ttsAudio" style="display:none;" controls></audio>
<a id="ttsDl" class="btn-clear" style="display:none;" download="tts.wav">WAV</a>

<aside>
  <details class="side-sec" data-key="tokens" open>
    <summary><span class="section-title">Token Monitor</span><span class="side-sum" id="sumTokens"></span></summary>
    <div class="side-body">
    <div class="stat-grid">
      <div class="stat-card"><div class="stat-label">Tokens/s</div><div class="stat-value green" id="statTps">&#8212;</div></div>
      <div class="stat-card"><div class="stat-label">Gesamt</div><div class="stat-value orange" id="statTotal">0</div></div>
      <div class="stat-card"><div class="stat-label">Prompt</div><div class="stat-value" id="statPrompt">0</div></div>
      <div class="stat-card"><div class="stat-label">Antwort</div><div class="stat-value purple" id="statCompletion">0</div></div>
      <div class="stat-card"><div class="stat-label">Letzte Antwort</div><div class="stat-value blue" id="statTime">&#8212;</div></div>
      <div class="stat-card"><div class="stat-label">Gesamt Zeit</div><div class="stat-value" id="statTimeTotal">0s</div></div>
    </div>
    <div style="margin-top:8px">
      <div class="token-bar-wrap">
        <div class="token-bar-label"><span>Kontext</span><span id="ctxUsed">0 / 4096</span></div>
        <div class="token-bar"><div class="token-bar-fill" id="ctxBar"></div></div>
      </div>
    </div>
    </div>
  </details>

  <details class="side-sec" data-key="sensors" open>
    <summary><span class="section-title">Sensoren</span><span class="side-sum" id="sumSensors"></span></summary>
    <div class="side-body">
    <div class="sensor-grid" id="sensors">
      <div class="sensor-card"><div class="sensor-label">GPU</div><div class="sensor-value" id="senGpu">--</div></div>
      <div class="sensor-card"><div class="sensor-label">VRAM</div><div class="sensor-value" id="senJunc">--</div></div>
      <div class="sensor-card"><div class="sensor-label">Fan GPU</div><div class="sensor-value" id="senFan">--</div></div>
      <div class="sensor-card"><div class="sensor-label">Power</div><div class="sensor-value" id="senPpt">--</div></div>
      <div class="sensor-card"><div class="sensor-label">CPU</div><div class="sensor-value" id="senCpu">--</div></div>
      <div class="sensor-card"><div class="sensor-label">Fan CPU</div><div class="sensor-value" id="senFanCpu">--</div></div>
    </div>
    </div>
  </details>

  <details class="side-sec" data-key="sysprompt">
    <summary><span class="section-title">System Prompt</span><span class="side-sum" id="sumSys"></span></summary>
    <div class="side-body">
    <textarea class="sysprompt" id="sysprompt" placeholder="Optional: Rolle / Anweisung..."></textarea>
    </div>
  </details>

  <details class="side-sec" data-key="continue">
    <summary><span class="section-title">Continue.dev</span><span class="side-sum" id="sumApi"></span></summary>
    <div class="side-body">
    <div class="api-block">
      <div class="api-url" id="apiUrl">&#8212;</div>
      <div class="api-snippet" id="apiSnippet">Verbinde zuerst...</div>
    </div>
    </div>
  </details>

  <details class="side-sec" data-key="devnotes">
    <summary><span class="section-title">Dev Notes</span><span class="side-sum" id="sumDev"></span></summary>
    <div class="side-body">
    <div class="dev-links">
      <a class="dev-link" href="https://github.com/bagueDev" target="_blank" rel="noopener">
        <svg class="dev-icon" viewBox="0 0 24 24" fill="currentColor"><path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z"/></svg>
        <span>github.com/bagueDev</span>
      </a>
      <a class="dev-link" href="https://youtube.com/@bagueDev" target="_blank" rel="noopener">
        <svg class="dev-icon" viewBox="0 0 24 24" fill="currentColor"><path d="M23.498 6.186a3.016 3.016 0 00-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 00.502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 002.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 002.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>
        <span>youtube.com/@bagueDev</span>
      </a>
    </div>
    </div>
  </details>

</aside>

<script>
  // ── Seitenleiste: Auf/Zu merken, Zusammenfassung im Kopf ──
  document.querySelectorAll('details.side-sec[data-key]').forEach(d => {
    try {
      const saved = localStorage.getItem('side:' + d.dataset.key);
      if (saved !== null) d.open = saved === '1';
    } catch {}
    d.addEventListener('toggle', () => { try { localStorage.setItem('side:' + d.dataset.key, d.open ? '1' : '0'); } catch {} });
  });
  function sideSummaries() {
    const t = id => document.getElementById(id).textContent.trim();
    const set = (id, text) => { const el = document.getElementById(id); if (el.textContent !== text) { el.textContent = text; el.title = text; } };
    const known = x => x && x !== '--' && x !== '\u2014';
    set('sumTokens', (known(t('statTps')) ? t('statTps') + ' t/s \u00b7 ' : '') + t('ctxUsed'));
    const parts = [];
    if (known(t('senGpu'))) parts.push('GPU ' + t('senGpu'));
    if (known(t('senCpu'))) parts.push('CPU ' + t('senCpu'));
    if (known(t('senPpt'))) parts.push(t('senPpt'));
    set('sumSensors', parts.join(' \u00b7 ') || '--');
    const sp = document.getElementById('sysprompt').value.trim().replace(/\s+/g, ' ');
    set('sumSys', sp || 'leer');
    set('sumApi', known(t('apiUrl')) ? t('apiUrl').replace(/^https?:\/\//, '') : 'nicht verbunden');
    set('sumDev', 'GitHub \u00b7 YouTube');
  }
  setInterval(sideSummaries, 1000);

  const params = new URLSearchParams(window.location.search);
  const SERVER_PORT = params.get('port') || 8080;
  const SERVER_URL  = 'http://localhost:' + SERVER_PORT;
  let messages = [], totalPromptTokens = 0, totalCompletionTokens = 0;
  let ctxLimit = parseInt(localStorage.getItem('ctxSize')) || 4096, isConnected = false;
  document.getElementById('ctxUsed').textContent = '0 / ' + ctxLimit;
  let totalElapsed = 0;
  let timerInterval = null;

  const chatEl  = document.getElementById('chat');
  const inputEl = document.getElementById('input');
  const sendBtn = document.getElementById('sendBtn');

  inputEl.addEventListener('input', () => {
    inputEl.style.height = 'auto';
    inputEl.style.height = Math.min(inputEl.scrollHeight, 140) + 'px';
  });
  inputEl.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); if (!sendBtn.disabled && !currentAbort) sendMessage(); }
  });

  async function connect() {
    try {
      const r = await fetch(SERVER_URL + '/v1/models', {signal: AbortSignal.timeout(4000)});
      if (!r.ok) throw new Error();
      const data = await r.json();
      const modelName = data.data?.[0]?.id || 'local';
      document.getElementById('statusDot').className = 'status-dot online';
      document.getElementById('statusText').textContent = 'verbunden';
      document.getElementById('modelBadge').textContent = modelName;
      document.getElementById('apiUrl').textContent = SERVER_URL + '/v1';
      document.getElementById('apiSnippet').textContent =
        '- name: bagueDev\n  provider: openai\n  model: ' + modelName + '\n  apiBase: ' + SERVER_URL + '/v1\n  apiKey: none';
      isConnected = true;
      sendBtn.disabled = false;
      addSystemMsg('Verbunden: ' + modelName + ' auf Port ' + SERVER_PORT);
    } catch {
      document.getElementById('statusDot').className = 'status-dot error';
      document.getElementById('statusText').textContent = 'fehler';
      addSystemMsg('Kein Server auf Port ' + SERVER_PORT);
      setTimeout(connect, 4000);
    }
  }

  function addSystemMsg(text) {
    if (chatEl.querySelector('.empty-state')) chatEl.innerHTML = '';
    const el = document.createElement('div'); el.className = 'msg system';
    el.innerHTML = '<div class="msg-role">sys</div><div class="msg-content">' + text + '</div>';
    chatEl.appendChild(el); chatEl.scrollTop = chatEl.scrollHeight;
  }

  function escHtml(t) { return t.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

  let currentAbort = null;   // AbortController der laufenden Antwort
  let chatEpoch = 0;         // erhöht sich beim Leeren, alte Antworten zählen dann nicht mehr

  function setSendMode(streaming) {
    sendBtn.textContent = streaming ? '■ Stopp' : 'Senden';
    sendBtn.classList.toggle('stop', streaming);
    sendBtn.title = streaming ? 'Antwort abbrechen' : '';
  }

  function sendOrStop() {
    if (currentAbort) { currentAbort.abort(); stopSpeaking(); return; }
    sendMessage();
  }

  async function sendMessage() {
    const text = inputEl.value.trim();
    if (!text || !isConnected || currentAbort) return;
    inputEl.value = ''; inputEl.style.height = 'auto';
    const abort = currentAbort = new AbortController();
    const epoch = chatEpoch;
    stopSpeaking();
    setSendMode(true);
    messages.push({role: 'user', content: text});

    const uel = document.createElement('div'); uel.className = 'msg user';
    uel.innerHTML = '<div class="msg-role">du</div><div class="msg-content">' + escHtml(text) + '</div>';
    chatEl.appendChild(uel);

    const ael = document.createElement('div'); ael.className = 'msg assistant';
    const cur = document.createElement('span'); cur.className = 'cursor';
    const ac  = document.createElement('div');  ac.className  = 'msg-content'; ac.appendChild(cur);
    ael.innerHTML = '<div class="msg-role">ki</div>'; ael.appendChild(ac);
    chatEl.appendChild(ael); chatEl.scrollTop = chatEl.scrollHeight;

  // Einfache Token-Zaehlung (approximativ)
  function countTokens(text) {
    if (!text) return 0;
    const words = text.split(/\s+/).filter(w => w.length > 0).length;
    const chars = text.replace(/\s/g, '').length;
    return Math.max(1, Math.round((words * 1.3 + chars) / 4));
  }

  let response = '', ct = 0, t0 = Date.now();
  const sp = document.getElementById('sysprompt').value.trim();
  
  // Qwen-Format Nachrichten mit <|im_start|> tokens
  // Qwen3 verwendet Standardmessages-Format, nur System wird eingebettet
  const modelBadge = document.getElementById('modelBadge').textContent.toLowerCase();
  const isQwen = modelBadge.includes('qwen');
  const isLlama = modelBadge.includes('llama') || modelBadge.includes('meta');
  
  let apiMsgs;
  if (isQwen) {
    apiMsgs = [];
    const sysContent = sp || 'You are Qwen, created by Alibaba Cloud. You are a helpful assistant.';
    apiMsgs.push({role: 'system', content: '<|im_start|>system\n' + sysContent + '<|im_end|>\n'});
    messages.forEach(m => {
      const role = m.role === 'user' ? 'user' : 'assistant';
      apiMsgs.push({role: role, content: '<|im_start|>' + role + '\n' + m.content + '<|im_end|>\n'});
    });
    // KEINE prefilled assistant message bei Qwen3 mit Thinking
  } else if (isLlama) {
    // Llama 3/4 Format mit special tokens
    apiMsgs = [];
    if (sp) {
      apiMsgs.push({role: 'system', content: sp});
    }
    messages.forEach(m => {
      apiMsgs.push(m);
    });
    apiMsgs.push({role: 'assistant', content: ''});
  } else {
    apiMsgs = [...(sp ? [{role:'system', content:sp}] : []), ...messages];
  }

  // Debug: log what's being sent
  console.log('Model:', modelBadge);
  console.log('Messages:', JSON.stringify(apiMsgs, null, 2));
  
  // Zähle Prompt-Token VOR dem Senden
  const promptText = apiMsgs.map(m => m.content).join('\n');
  totalPromptTokens = countTokens(promptText);
  document.getElementById('statPrompt').textContent = totalPromptTokens;

  // Hole Modelldetails fuer Kontextgroesse
  try {
    const mr = await fetch(SERVER_URL + '/v1/models', {signal: AbortSignal.timeout(4000)});
    if (mr.ok) {
      const mdata = await mr.json();
      const model = mdata.data?.[0];
      if (model?.permission?.[0]?.max_model_len) {
        ctxLimit = model.permission[0].max_model_len;
        document.getElementById('ctxUsed').textContent = '0 / ' + ctxLimit;
      }
    }
  } catch {}

  // Live-Timer
  clearInterval(timerInterval);
  timerInterval = setInterval(() => {
    const s = ((Date.now() - t0) / 1000).toFixed(1);
    document.getElementById('statTime').textContent = s + 's';
  }, 100);

    try {
      const r = await fetch(SERVER_URL + '/v1/chat/completions', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        signal: abort.signal,
        body: JSON.stringify({
          model: 'local', 
          messages: apiMsgs, 
          stream: true, 
          max_tokens: parseInt(document.getElementById('maxTokens')?.value) || 2048
        })
      });
      if (!r.ok) {
        const errText = await r.text();
        throw new Error('Server responded with ' + r.status + ': ' + errText.slice(0, 200));
      }
      const reader = r.body.getReader(), decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const {done, value} = await reader.read(); 
        if (done) break;
        buffer += decoder.decode(value, {stream: true});
        const lines = buffer.split('\n');
        buffer = lines.pop() || '';
        for (const line of lines) {
          if (!line.startsWith('data: ')) continue;
          const d = line.slice(6).trim(); if (d === '[DONE]') continue;
          try {
            const j = JSON.parse(d);
            const delta = j.choices?.[0]?.delta?.content || '';
            response += delta; ct++;
            ac.textContent = response; ac.appendChild(cur); 
            if (chatEl.scrollHeight - chatEl.scrollTop - chatEl.clientHeight < 100) {
              chatEl.scrollTop = chatEl.scrollHeight;
            }
            const el = (Date.now() - t0) / 1000;
            document.getElementById('statTps').textContent = el > 0 ? (ct/el).toFixed(1) : '--';
            document.getElementById('statCompletion').textContent = ct;
            // Context-Bar immer aktualisieren
            const used = totalPromptTokens + ct;
            document.getElementById('ctxUsed').textContent = used + ' / ' + ctxLimit;
            document.getElementById('ctxBar').style.width = Math.min(used/ctxLimit*100, 100) + '%';
            document.getElementById('statTotal').textContent = totalPromptTokens + ct;
            if (j.usage) {
              totalPromptTokens = j.usage.prompt_tokens || totalPromptTokens;
              document.getElementById('statPrompt').textContent = totalPromptTokens;
            }
          } catch (e) {
            console.error('Parse error:', e, 'data:', d);
          }
        }
      }

      // Timer stoppen, Endergebnis
      clearInterval(timerInterval);
      const elapsed = (Date.now() - t0) / 1000;
      totalElapsed += elapsed;
      document.getElementById('statTime').textContent = elapsed.toFixed(1) + 's';
      document.getElementById('statTimeTotal').textContent = totalElapsed.toFixed(1) + 's';

      cur.remove(); messages.push({role: 'assistant', content: response});
      if (document.getElementById('ttsSpeak')?.checked && response.trim()) speakText(response);
      totalCompletionTokens += ct;
      document.getElementById('statTps').textContent = elapsed > 0 ? (ct/elapsed).toFixed(1) : '--';
      document.getElementById('statTotal').textContent = totalPromptTokens + totalCompletionTokens;
      document.getElementById('statPrompt').textContent = totalPromptTokens;
      document.getElementById('statCompletion').textContent = totalCompletionTokens;
    } catch(e) {
      clearInterval(timerInterval);
      cur.remove();
      if (e.name !== 'AbortError') {
        ac.textContent = 'Fehler: ' + e.message;
      } else if (epoch === chatEpoch) {
        // Abgebrochen: bisherigen Text behalten (llama-server stoppt, sobald die Verbindung zu ist)
        const elapsed = (Date.now() - t0) / 1000;
        totalElapsed += elapsed;
        totalCompletionTokens += ct;
        document.getElementById('statTime').textContent = elapsed.toFixed(1) + 's';
        document.getElementById('statTimeTotal').textContent = totalElapsed.toFixed(1) + 's';
        document.getElementById('statCompletion').textContent = totalCompletionTokens;
        const note = document.createElement('div');
        note.style.cssText = 'font-size:.7rem;color:var(--muted);margin-top:4px;';
        note.textContent = '⏹ abgebrochen';
        ac.appendChild(note);
        if (response.trim()) messages.push({role: 'assistant', content: response});
        else messages.pop();
      }
    }
    currentAbort = null;
    setSendMode(false);
    sendBtn.disabled = !isConnected; inputEl.focus();
  }

  // Denkprozess entfernen, je nach Modell anders markiert
  function ttsStripReasoning(s) {
    // gpt-oss: nur der final-Kanal ist die Antwort
    const final = s.lastIndexOf('<|channel|>final<|message|>');
    if (final >= 0) s = s.slice(final + '<|channel|>final<|message|>'.length);
    else s = s.replace(/<\|channel\|>(analysis|commentary)[\s\S]*?(<\|end\|>|<\|call\|>|$)/g, ' ');
    // Gemma: <|channel>thought ... <channel|>
    s = s.replace(/<\|channel>[\s\S]*?(<channel\|>|$)/g, ' ');
    // <think>...</think>; in `Backticks` erwähnte Tags bleiben Text
    s = s.replace(/(?<!`)<(think|thinking)>[\s\S]*?<\/\1>/gi, ' ');
    s = s.replace(/^\s*<(think|thinking)>[\s\S]*$/i, ' ');          // abgeschnitten, nie geschlossen
    return s.replace(/^[\s\S]*?(?<!`)<\/(think|thinking)>/i, ' ');   // öffnendes Tag stand schon im Prompt
  }

  function ttsClean(s) {
    return ttsStripReasoning(s)
      .replace(/(```|~~~)[\s\S]*?(\1|$)/g, '\nCode im Chat.\n')     // auch nicht geschlossene Blöcke
      .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
      .replace(/\bhttps?:\/\/[^\s<>()]*[^\s<>().,;:!?]/g, 'Link')
      .replace(/<\|[^|<>]*\|?>|<[^|<>]*\|>/g, ' ')                   // Steuer-Token
      .replace(/(?<!`)<\/?[a-zA-Z][^<>]*>(?!`)/g, ' ')               // HTML-Tags, nicht "a < b"
      .replace(/^[ \t]*([-*_])([ \t]*\1){2,}[ \t]*$/gm, '')          // Trennlinien
      .replace(/^[ \t]*\|?[ \t:|-]*-{3,}[ \t:|-]*$/gm, '')           // Tabellen-Trennzeile
      .replace(/^[ \t]*\|(.*)\|[ \t]*$/gm, (m, row) => row.split('|').map(c => c.trim()).filter(Boolean).join(', ') + '.')
      .replace(/^[ \t]*(>[ \t]*)+/gm, '')                            // Zitate
      .replace(/^[ \t]*(#{1,6}|[-*+•])[ \t]+(\[[ xX]\][ \t]+)?(.*?)[ \t#]*$/gm,   // Überschriften, Listen
               (m, mark, box, text) => /[.!?:;,]$/.test(text) || !text ? text : text + '.')
      .replace(/(\*\*|__|~~)(?=\S)([\s\S]*?\S)\1/g, '$2')
      .replace(/(^|[^\p{L}\p{N}*])\*(?=[^\s*])([^*\n]*[^\s*])\*(?![\p{L}\p{N}*])/gu, '$1$2')
      .replace(/(^|[^\p{L}\p{N}_])_(?=[^\s_])([^_\n]*[^\s_])_(?![\p{L}\p{N}_])/gu, '$1$2')   // snake_case bleibt
      .replace(/\*\*|~~|`/g, '')
      .replace(/(?![©®™])[\p{Extended_Pictographic}\p{Regional_Indicator}\u{1F3FB}-\u{1F3FF}\u{E0020}-\u{E007F}️‍⃣]/gu, '')
      .replace(/(^|\s)(?:[:;=]-?[()DPp]|:'\(|[xX]D|\^\^|<3)(?=$|\s|[.,!?])/gm, '$1')   // Text-Smileys
      .replace(/[ \t]+/g, ' ').replace(/ +([.,!?])(?=\s|$)/g, '$1')
      .replace(/ ?\n[ \n]*/g, '\n').trim();
  }

  function ttsChunks(s) {
    const out = [];
    let cur = '';
    for (const part of s.split(/(?<=[.!?])\s+/)) {
      if ((cur + ' ' + part).trim().length > 2000) { if (cur) out.push(cur.trim()); cur = part; }
      else cur = (cur + ' ' + part).trim();
    }
    if (cur) out.push(cur.trim());
    return out.length ? out : [s.slice(0, 2000)];
  }

  let ttsRun = 0;   // erhöht sich bei Stopp oder neuem Vorlesen, alte Läufe brechen ab
  function stopSpeaking() {
    ttsRun++;
    const audio = document.getElementById('ttsAudio');
    audio.onended = null; audio.pause();
  }

  (function rememberVoice() {
    const sel = document.getElementById('ttsVoice');
    try {
      const saved = localStorage.getItem('ttsVoice');
      if ([...sel.options].some(o => o.value === saved)) sel.value = saved;
    } catch {}
    sel.addEventListener('change', () => { try { localStorage.setItem('ttsVoice', sel.value); } catch {} });
  })();

  async function speakText(text) {
    const audio = document.getElementById('ttsAudio');
    stopSpeaking();
    const run = ttsRun;
    try {
      const clean = ttsClean(text);
      if (!clean) return;
      const voice = document.getElementById('ttsVoice').value;
      const wavs = [];
      for (const chunk of ttsChunks(clean)) {
        const r = await fetch('/api/tts', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({text: chunk, voice})
        });
        const d = await r.json();
        if (run !== ttsRun) return;
        if (!d.ok) { console.error('TTS:', d.error); return; }
        wavs.push(d.audio);
      }
      audio.style.display = 'block';
      let i = 0;
      audio.onended = () => {
        i++;
        if (i < wavs.length && run === ttsRun) { audio.src = wavs[i]; audio.play().catch(e => console.error('TTS play:', e)); }
      };
      audio.src = wavs[0];
      await audio.play().catch(e => console.error('TTS play:', e));
      const dl = document.getElementById('ttsDl');
      if (dl) { dl.href = wavs[0]; dl.style.display = ''; }
    } catch (e) { console.error('TTS:', e); }
  }

  function clearChat() {
    chatEpoch++;
    if (currentAbort) currentAbort.abort();
    stopSpeaking();
    messages = []; totalPromptTokens = 0; totalCompletionTokens = 0; totalElapsed = 0;
    clearInterval(timerInterval);
    chatEl.innerHTML = '<div class="empty-state"><div class="big">&#9889;</div>Chat geleert.</div>';
    document.getElementById('statTps').textContent = '--';
    document.getElementById('statTotal').textContent = '0';
    document.getElementById('statPrompt').textContent = '0';
    document.getElementById('statCompletion').textContent = '0';
    document.getElementById('statTime').textContent = '--';
    document.getElementById('statTimeTotal').textContent = '0s';
    document.getElementById('ctxUsed').textContent = '0 / ' + ctxLimit;
    document.getElementById('ctxBar').style.width = '0%';
  }

  function exportChat() {
    if (!messages.length) { alert('Keine Nachrichten zum Exportieren.'); return; }
    let md = '# bagueDev Chat Export\n\n';
    md += '**Datum:** ' + new Date().toLocaleString('de-DE') + '\n\n';
    md += '## Token Statistik\n\n';
    md += '- **Prompt Tokens:** ' + totalPromptTokens + '\n';
    md += '- **Completion Tokens:** ' + totalCompletionTokens + '\n';
    md += '- **Gesamt:** ' + (totalPromptTokens + totalCompletionTokens) + '\n';
    md += '- **Zeit:** ' + totalElapsed.toFixed(1) + 's\n\n';
    md += '## Chatverlauf\n\n';
    const allMsgs = chatEl.querySelectorAll('.msg');
    allMsgs.forEach(m => {
      const role = m.classList.contains('user') ? 'du' : m.classList.contains('assistant') ? 'KI' : 'sys';
      const content = m.querySelector('.msg-content').textContent;
      md += '### ' + role + '\n\n' + content + '\n\n';
    });
    const blob = new Blob([md], {type: 'text/markdown'});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'chat-' + Date.now() + '.md';
    a.click();
  }

  connect();
  setInterval(loadSensors, 4000);
  loadSensors();

  async function loadSensors() {
    try {
      const r = await fetch('/api/sensors', {signal: AbortSignal.timeout(5000)});
      const d = await r.json();
      if (!d.ok || !d.output) return;
      const out = d.output;

      if (d.gpu && d.gpu.backend === 'nvidia') {
        const g = d.gpu;
        const gpuEl = document.getElementById('senGpu');
        gpuEl.textContent = (g.temp != null ? g.temp + '°C' : '--');
        gpuEl.className = 'sensor-value' + (g.temp != null && g.temp > 83 ? ' hot' : g.temp != null && g.temp < 40 ? ' cool' : '');

        const vramEl = document.getElementById('senJunc');
        if (g.vram_used != null && g.vram_total) {
          const pct = Math.round(g.vram_used / g.vram_total * 100);
          vramEl.textContent = Math.round(g.vram_used) + ' / ' + Math.round(g.vram_total) + ' MiB (' + pct + '%)';
          vramEl.className = 'sensor-value' + (pct > 90 ? ' hot' : pct < 30 ? ' cool' : '');
        } else {
          vramEl.textContent = '--';
          vramEl.className = 'sensor-value';
        }

        document.getElementById('senFan').textContent = (g.fan != null ? g.fan + ' %' : '--');
        document.getElementById('senPpt').textContent = (g.power != null ? g.power + ' W' : '--');
      } else {
        const amd = out.split('amdgpu-pci-0300')[1] || '';

        const t = amd.match(/edge:\s+([+-]?[\d.]+)/);
        const gpuVal = t ? parseFloat(t[1]) : null;
        const gpuEl = document.getElementById('senGpu');
        gpuEl.textContent = gpuVal ? gpuVal + '°C' : '--';
        gpuEl.className = 'sensor-value' + (gpuVal && gpuVal > 75 ? ' hot' : gpuVal && gpuVal < 50 ? ' cool' : '');

        const j = amd.match(/junction:\s+([+-]?[\d.]+)/);
        const juncVal = j ? parseFloat(j[1]) : null;
        const juncEl = document.getElementById('senJunc');
        juncEl.textContent = juncVal ? juncVal + '°C' : '--';
        juncEl.className = 'sensor-value' + (juncVal && juncVal > 95 ? ' hot' : juncVal && juncVal < 60 ? ' cool' : '');

        const gf = amd.match(/fan1:\s+(\d+)\s+RPM/);
        document.getElementById('senFan').textContent = gf && gf[1] > 0 ? gf[1] + ' RPM' : '--';

        const p = amd.match(/PPT:\s+([\d.]+)\s+W/);
        document.getElementById('senPpt').textContent = p ? p[1] + ' W' : '--';
      }

      const c = out.match(/Package id 0:\s+([+-]?[\d.]+)/);
      const cpuVal = c ? parseFloat(c[1]) : null;
      const cpuEl = document.getElementById('senCpu');
      cpuEl.textContent = cpuVal ? cpuVal + '°C' : '--';
      cpuEl.className = 'sensor-value' + (cpuVal && cpuVal > 80 ? ' hot' : cpuVal && cpuVal < 45 ? ' cool' : '');
      
      const cf = out.match(/fan2:\s+(\d+)\s+RPM/);
      document.getElementById('senFanCpu').textContent = cf && cf[1] > 0 ? cf[1] + ' RPM' : '--';
    } catch {}
  }

function showAbout() { document.getElementById('aboutOverlay').classList.add('show'); }
function hideAbout() { document.getElementById('aboutOverlay').classList.remove('show'); }
document.addEventListener('keydown', e => { if (e.key === 'Escape') hideAbout(); });
</script>

<div class="overlay" id="aboutOverlay" onclick="if(event.target===this)hideAbout()">
  <div class="modal">
    <button class="modal-close" onclick="hideAbout()">✕</button>
    <div class="modal-title">bagueDev Chat</div>
    <div class="modal-sub">Developed by bagueDev</div>
    <div class="modal-links">
      <a href="https://github.com/bagueDev" target="_blank" rel="noopener">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z"/></svg>
        github.com/bagueDev
      </a>
      <a href="https://youtube.com/@bagueDev" target="_blank" rel="noopener">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M23.498 6.186a3.016 3.016 0 00-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 00.502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 002.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 002.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>
        youtube.com/@bagueDev
      </a>
    </div>
    <div class="modal-section">Frameworks</div>
    <div class="modal-grid">
      <span class="cat">Inference</span><span class="val">llama.cpp</span>
      <span class="cat">Server</span><span class="val">uvicorn · h11</span>
      <span class="cat">MCP</span><span class="val">MCP Python SDK</span>
      <span class="cat">HTTP</span><span class="val">requests · http.server</span>
      <span class="cat">Scraping</span><span class="val">beautifulsoup4 · crawl4ai</span>
      <span class="cat">Media</span><span class="val">yt-dlp</span>
      <span class="cat">Trends</span><span class="val">pytrends · ddgs</span>
      <span class="cat">Browser</span><span class="val">Playwright</span>
      <span class="cat">Database</span><span class="val">ChromaDB</span>
    </div>
  </div>
</div>
</body>
</html>"""


def _generate_modelfile_ini(preset_path, models_dir, body):
    """Generiert eine modelfile.ini aus aktuellen Einstellungen für Router-Modus."""
    import glob
    # Alle models_dirs rekursiv scannen (nicht nur das erste)
    gguf_files = []
    seen_names = set()
    for d in models_dirs:
        p = Path(d)
        if p.exists():
            for f in sorted(p.rglob("*.gguf")):
                if f.name.startswith("mtp-"):
                    continue
                if f.name not in seen_names:
                    seen_names.add(f.name)
                    gguf_files.append(f)
    gguf_files.sort(key=lambda f: f.name)
    
    ctx = body.get("ctx_size", 4096)
    cache_k = body.get("cache_type_k", "q4_0")
    cache_v = body.get("cache_type_v", "q4_0")
    batch = body.get("batch_size", 512)
    ubatch = body.get("ubatch_size", 64)
    mt = body.get("max_tokens", 2048)
    temp = body.get("sampling_temp", 0.80)
    top_p = body.get("sampling_top_p", 0.95)
    top_k = body.get("sampling_top_k", 40)
    repeat = body.get("sampling_repeat", 1.00)
    reasoning = body.get("reasoning", "deepseek")
    ngl = body.get("ngl", 99)
    cpu_moe = body.get("n_cpu_moe", 15) if body.get("cpu_moe", False) else None
    spec_type = body.get("spec_type", "none")
    spec_n_max = body.get("spec_draft_n_max", 4)
    model_draft = body.get("model_draft", "")
    chat_template = body.get("chat_template", "")
    use_jinja = body.get("use_jinja", True)
    
    lines = []
    # Globale Defaults
    lines.append("[*]")
    lines.append(f"ngl = {ngl}")
    lines.append(f"ctx-size = {ctx}")
    lines.append(f"cache-type-k = {cache_k}")
    lines.append(f"cache-type-v = {cache_v}")
    lines.append(f"batch-size = {batch}")
    lines.append(f"ubatch-size = {ubatch}")
    lines.append(f"n-predict = {mt}")
    lines.append(f"temp = {temp}")
    lines.append(f"top-p = {top_p}")
    lines.append(f"top-k = {top_k}")
    lines.append(f"repeat-penalty = {repeat}")
    lines.append(f"reasoning-format = {reasoning}")
    if use_jinja:
        lines.append("jinja = true")
    if cpu_moe is not None:
        lines.append(f"n-cpu-moe = {cpu_moe}")
    if spec_type and spec_type != "none":
        lines.append(f"spec-type = {spec_type}")
        lines.append(f"spec-draft-n-max = {spec_n_max}")
        if model_draft:
            lines.append(f"model-draft = {model_draft}")
        if spec_type in ("ngram-mod", "ngram"):
            lines.append("spec-ngram-mod-n-match = 24")
            lines.append("spec-ngram-mod-n-min = 48")
            lines.append("spec-ngram-mod-n-max = 64")
    lines.append("")
    
    # Per-Modell Sektionen
    for gguf in gguf_files:
        name = gguf.stem
        lines.append(f"[{name}]")
        lines.append(f"model = {gguf}")
        if chat_template == "qwen":
            lines.append(f"chat-template-file = {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'qwen_fixed.jinja')}")
        elif chat_template == "gemma":
            lines.append(f"chat-template-file = {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gemma_fixed.jinja')}")
        elif chat_template == "gptoss":
            lines.append(f"chat-template-file = {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gptoss_fixed.jinja')}")
        lines.append("")
    
    with open(preset_path, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines))
    print(f"✅ modelfile.ini generiert: {preset_path} ({len(gguf_files)} Modelle)")

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass

    def send_json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(body))
        _cors_headers(self)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global models_dirs
        path = self.path.split("?")[0]

        if path in ("/setup", "/api/setup") and not APP_MODE:
            self.send_response(404)
            self.end_headers()

        elif path == "/api/setup":
            if not _is_origin_allowed(self):
                self.send_json({"ok": False, "error": "Fremde Origin blockiert"}, 403)
                return
            first = models_dirs[0] if models_dirs and not models_dirs[0].startswith(DATA_DIR) else ""
            self.send_json({"ok": True, "needed": setup_needed(), "llama_server": LLAMA_SERVER,
                            "models_dir": first, "download": dict(_download),
                            "appimage": bool(os.environ.get("APPIMAGE"))})

        elif path == "/setup" or (path == "/" and setup_needed()):
            body = HTML_SETUP.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/":
            body = app_page(HTML_LAUNCHER.replace("__VERSION__", VERSION)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/chat":
            body = app_page(HTML_CHAT).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/api/browse":
            if not _is_origin_allowed(self):
                self.send_json({"ok": False, "error": "Fremde Origin blockiert"}, 403)
                return
            from urllib.parse import parse_qs, urlparse
            req = parse_qs(urlparse(self.path).query).get("path", [""])[0].strip()
            home = os.path.expanduser("~")
            start = req or (models_dirs[0] if models_dirs else "") or home
            try:
                p = Path(start).expanduser().resolve()
                while not p.is_dir() and p != p.parent:
                    p = p.parent
            except (OSError, RuntimeError):
                self.send_json({"ok": False, "error": "Ungültiger Pfad: " + start})
                return

            def _count_gguf(d):
                try:
                    with os.scandir(d) as it:
                        return sum(1 for e in it if e.name.lower().endswith(".gguf") and e.is_file())
                except OSError:
                    return 0

            dirs = []
            try:
                with os.scandir(p) as it:
                    for e in it:
                        if e.name.startswith("."):
                            continue
                        try:
                            if e.is_dir():
                                dirs.append(e.name)
                        except OSError:
                            continue
            except PermissionError:
                self.send_json({"ok": False, "error": "Keine Berechtigung für: " + str(p)})
                return
            except OSError as e:
                self.send_json({"ok": False, "error": "Ordner nicht lesbar: " + str(e)})
                return
            dirs.sort(key=str.lower)
            dirs = [{"name": n, "gguf": _count_gguf(p / n)} for n in dirs[:500]]
            roots = [r for r in (home, "/media", "/mnt", "/") if os.path.isdir(r)]
            self.send_json({
                "ok": True,
                "path": str(p),
                "parent": str(p.parent) if p.parent != p else None,
                "dirs": dirs,
                "gguf_here": _count_gguf(p),
                "roots": roots,
            })

        elif path == "/api/models":
            models = []
            seen = set()
            for d in models_dirs:
                p = Path(d)
                if p.exists():
                    for f in sorted(p.glob("*.gguf")):
                        if f.name.startswith("mtp-"):
                            continue
                        if f.name not in seen:
                            seen.add(f.name)
                            size_mb = f.stat().st_size / (1024 * 1024)
                            size_str = f"{size_mb/1024:.1f} GB" if size_mb >= 1024 else f"{size_mb:.0f} MB"
                            models.append({"name": f.name, "path": str(f), "size": size_str, "dir": d})
            self.send_json(models)

        elif path == "/api/mtp-models":
            mtp_models = []
            seen = set()
            for d in models_dirs:
                p = Path(d)
                if p.exists():
                    for f in sorted(p.glob("mtp-*.gguf")):
                        if f.name not in seen:
                            seen.add(f.name)
                            mtp_models.append({"name": f.name, "path": str(f)})
            self.send_json(mtp_models)

        elif path == "/api/dirs":
            self.send_json(models_dirs)

        elif path == "/api/builds":
            self.send_json([b["name"] for b in BUILDS])

        elif path == "/api/status":
            global server_process
            with proc_lock:
                running = server_process is not None and server_process.poll() is None
                new_lines = []
                while server_log:
                    new_lines.append(server_log.popleft())
            model = ""
            if running:
                model = "Router-Modus" if globals().get("_router_mode", False) else _current_model
            foreign = None if running else foreign_llama_server(SERVER_PORT)
            if foreign:
                model = foreign["model"] or "llama-server"
            self.send_json({
                "running": running or bool(foreign),
                "external": bool(foreign),
                "port": SERVER_PORT,
                "model": model,
                "log_line": "\n".join(new_lines),
            })

        elif path == "/api/helper/status":
            running = helper_running()
            iface, ip = lan_info()
            lines = []
            while helper_log and len(lines) < 50:
                lines.append(helper_log.popleft())
            info = dict(_helper_info) if running else {}
            port = info.get("port", RPC_DEFAULT_PORT)
            self.send_json({
                "running": running, **info,
                "peers": helper_peers(port) if running else [],
                "iface": iface, "ip": ip, "wifi": is_wifi(iface), "net": net_rate(iface),
                "exit_code": helper_process.returncode if helper_process is not None and not running else None,
                "log_line": "\n".join(lines),
                "rpc_builds": [b["name"] for b in BUILDS if rpc_server_binary(b)],
                "server_running": server_process is not None and server_process.poll() is None,
            })

        elif self.path == "/api/sensors":
            try:
                result = subprocess.run(["sensors"], capture_output=True, text=True, timeout=5)
                data = {"ok": True, "output": result.stdout}
            except Exception as e:
                data = {"ok": False, "error": str(e)}
            # NVIDIA-Zweig (CUDA): strukturierte GPU-Werte, sensors-Output bleibt für CPU/Lüfter
            try:
                nv = subprocess.run(
                    ["nvidia-smi", "--query-gpu=temperature.gpu,power.draw,fan.speed,utilization.gpu,memory.used,memory.total",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5)
                parts = [p.strip() for p in nv.stdout.strip().split(",")]
                if nv.returncode == 0 and len(parts) == 6:
                    data["gpu"] = {
                        "backend": "nvidia",
                        "temp": float(parts[0]),
                        "power": float(parts[1]),
                        "fan": float(parts[2]),
                        "util": float(parts[3]),
                        "vram_used": float(parts[4]),
                        "vram_total": float(parts[5]),
                    }
                else:
                    data["gpu"] = None
            except Exception:
                data["gpu"] = None
            self.send_json(data)

        elif self.path == "/api/config":
            self.send_json({"models_dirs": models_dirs})

        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        global server_process, server_log, SERVER_PORT, models_dirs, _running_fit, _current_model, helper_process, _helper_info

        if self.path.startswith("/api/"):
            if not _is_origin_allowed(self):
                self.send_json({"ok": False, "error": "Fremde Origin blockiert"}, 403)
                return
            ctype = self.headers.get("Content-Type", "")
            if "application/json" not in ctype and self.path in ("/api/start", "/api/stop", "/api/dirs/add", "/api/dirs/remove",
                                                         "/api/model-info", "/api/fit-check",
                                                         "/api/helper/start", "/api/helper/stop", "/api/rpc/check",
                                                         "/api/setup", "/api/setup/download"):
                self.send_json({"ok": False, "error": "Content-Type application/json erforderlich"}, 403)
                return

        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length)) if length else {}
        except:
            self.send_json({"ok": False, "error": "Ungültiges JSON"}, 400)
            return

        if self.path in ("/api/setup", "/api/setup/download"):
            if not APP_MODE:
                self.send_json({"ok": False, "error": "Nur in der App verfügbar"}, 404)
                return
            try:
                if self.path == "/api/setup":
                    apply_setup(body.get("llama_server", ""), body.get("models_dir", ""))
                    if body.get("menu_entry"):
                        install_menu_entry()
                else:
                    start_download(body.get("variant", ""))
                self.send_json({"ok": True})
            except (ValueError, OSError) as e:
                self.send_json({"ok": False, "error": str(e)}, 400)

        elif self.path == "/api/start":
            try:
                port = int(body.get("port", 8080))
            except (TypeError, ValueError):
                self.send_json({"ok": False, "error": "Ungültiger Port"}, 400)
                return
            try:
                extra_flags = shlex.split(str(body.get("extra_flags", "")))
            except ValueError:
                self.send_json({"ok": False, "error": "Extra Flags: Anführungszeichen nicht geschlossen"}, 400)
                return
            foreign = foreign_llama_server(port)
            if foreign and not body.get("stop_external"):
                self.send_json({"ok": False, "external": foreign,
                                "error": "Auf Port %d läuft bereits ein llama-server (PID %d)" % (port, foreign["pid"])})
                return
            build = _build_for(body.get("build", ""))
            with proc_lock:
                _stop_process(server_process)
                _stop_process(helper_process)
            if foreign and not stop_foreign(port):
                self.send_json({"ok": False, "error": "Der laufende llama-server ließ sich nicht beenden"})
                return
            SERVER_PORT = port
            turbo_cmd, turbo_notes = [], []
            size, reason = turbo_request(body, build)
            if size == "auto":
                try:
                    with _fit_lock:
                        size = turbo_auto_mb(_fit_params(body))
                except ValueError:
                    size = 0
                reason = "" if size else "zu wenig freier Grafikspeicher"
            if size:
                body = dict(body, cpu_moe=True, n_cpu_moe=TURBO_N_CPU_MOE, batch_size=TURBO_BATCH,
                            ubatch_size=TURBO_UBATCH, moe_cache=str(size))
                turbo_cmd = turbo_flags(size)
                turbo_notes = ["MoE-Cache (Turbo) aktiv: %d MiB, CPU-MoE %d, Batch %d/%d"
                               % (size, TURBO_N_CPU_MOE, TURBO_BATCH, TURBO_UBATCH)]
            else:
                body = dict(body, moe_turbo=False)
                if reason:
                    turbo_notes = ["MoE-Cache: %s, Start ohne Turbo" % reason]
            cache_type_k = body.get("cache_type_k", "q4_0")
            cache_type_v = body.get("cache_type_v", "q4_0")
            flash_attn = body.get("flash_attn", True)
            batch_size = body.get("batch_size", 512)
            ubatch_size = body.get("ubatch_size", 64)
            mcp_proxy = body.get("mcp_proxy", False)
            mcp_flag = ["--webui-mcp-proxy"] if mcp_proxy else []
            # Neuere Builds sperren lokale Adressen im Proxy; der MCP-Server läuft aber lokal.
            # Vertretbar, weil lock_down_tools den Server dann nur auf 127.0.0.1 lauschen lässt.
            if mcp_proxy and build_supports(build, "--ui-mcp-proxy-allow-private-urls"):
                mcp_flag.append("--ui-mcp-proxy-allow-private-urls")
            spec_type = body.get("spec_type", "none")
            spec_flag = []
            if spec_type and spec_type != "none":
                spec_flag += ["--spec-type", spec_type, "--spec-draft-n-max", str(body.get("spec_draft_n_max", 4))]
                model_draft = body.get("model_draft", "")
                if model_draft:
                    spec_flag += ["-md", model_draft]
                if spec_type in ("ngram-mod", "ngram"):
                    spec_flag += ["--spec-ngram-mod-n-match", "24", "--spec-ngram-mod-n-min", "48", "--spec-ngram-mod-n-max", "64"]
            
            # Validierungswarnung: MTP mit non-MTP-Draft
            model_draft = body.get("model_draft", "")
            if spec_type == "draft-mtp" and model_draft and "mtp" not in model_draft.lower():
                print(f"⚠️  MTP benötigt einen MTP-Head (mtp-*.gguf), kein reguläres Draft-Modell: {model_draft}")
            moe_flag = []
            if body.get("cpu_moe", False):
                try:
                    n_cpu_moe = max(0, int(body.get("n_cpu_moe", 15)))
                except:
                    n_cpu_moe = 15
                moe_flag += ["--n-cpu-moe", str(n_cpu_moe)]
            rpc_flags, rpc_notes = [], list(turbo_notes)
            rpc_list = rpc_addresses(body.get("rpc_servers", []))
            if rpc_list:
                up = [a for a in rpc_list if tcp_reachable(a)]
                rpc_notes += ["RPC: Helfer %s nicht erreichbar, übersprungen" % a for a in rpc_list if a not in up]
                if up:
                    local = local_devices(build)
                    rpc_flags = ["--rpc", ",".join(up), "--device",
                                 ",".join(local + ["RPC%d" % i for i in range(len(up))])]
                    if body.get("rpc_dist", "gpu") == "gpu" and len(local) == 1 and not body.get("router_mode"):
                        try:
                            fp = _fit_params(dict(body, rpc_servers=up))
                            binary = os.path.join(os.path.dirname(os.path.realpath(build["server"])), "llama-fit-params")
                            split = gpu_first_split(binary, fp) if os.path.isfile(binary) else None
                        except ValueError:
                            split = None
                        if split:
                            rpc_flags += ["--tensor-split", ",".join(str(x) for x in split)]
                            rpc_notes.append("RPC: Verteilung (eigene GPU zuerst): " + " / ".join("%s %%" % x for x in split))
                        else:
                            rpc_notes.append("RPC: Verteilung nach freiem Speicher (llama.cpp)")
                    rpc_notes.append("RPC: %d Helfer aktiv (%s)" % (len(up), ", ".join(up)))
                else:
                    rpc_notes.append("RPC: kein Helfer erreichbar, Start ohne RPC")
            use_jinja = body.get("use_jinja", True)
            router_mode = body.get("router_mode", False)
            globals()["_router_mode"] = router_mode
            if router_mode:
                # Bestes Verzeichnis für Router-Modus: das mit den meisten .gguf-Dateien
                _best_dir = body.get("models_dir") or ""
                if not _best_dir:
                    _best_count = 0
                    for d in models_dirs:
                        p = Path(d)
                        if p.exists():
                            _c = len([f for f in p.rglob("*.gguf") if not f.name.startswith("mtp-")])
                            if _c > _best_count:
                                _best_count = _c
                                _best_dir = d
                if not _best_dir and models_dirs:
                    _best_dir = models_dirs[0]
                models_dir = _best_dir
                models_max = body.get("models_max", 1)
                models_preset = body.get("models_preset", "")
                cmd = [
                    build["server"],
                    "--models-dir",   models_dir,
                    "--models-max",   str(models_max),
                ]
                if models_preset:
                    cmd += ["--models-preset", models_preset]
                cmd += [
                    "-ngl",           str(body.get("ngl", 99)),
                    "--ctx-size",     str(body.get("ctx_size", 4096)),
                    "--threads",      str(body.get("threads", 6)),
                    "--port",         str(SERVER_PORT),
                    "--host",         SERVER_HOST,
                    "--cache-type-k", cache_type_k,
                    "--cache-type-v", cache_type_v,
                    "--batch-size",   str(batch_size),
                    "--ubatch-size",  str(ubatch_size),
                    "--n-predict", str(body.get("max_tokens", 2048)),
                ] + mcp_flag + moe_flag
                # spec_flag only if no per-model INI (global default)
                if not models_preset:
                    cmd += spec_flag
            else:
                cmd = [
                    build["server"],
                    "-m",             body["model"],
                    "-ngl",           str(body.get("ngl", 99)),
                    "--ctx-size",     str(body.get("ctx_size", 4096)),
                    "--threads",      str(body.get("threads", 6)),
                    "--port",         str(SERVER_PORT),
                    "--host",         SERVER_HOST,
                    "--cache-type-k", cache_type_k,
                    "--cache-type-v", cache_type_v,
                    "--batch-size",   str(batch_size),
                    "--ubatch-size",  str(ubatch_size),
                    "--n-predict", str(body.get("max_tokens", 2048)),
                ] + mcp_flag + spec_flag + moe_flag
            reasoning = body.get("reasoning", "deepseek")
            chat_template = body.get("chat_template", "")
            if chat_template == "gptoss":
                reasoning = "none"
            if reasoning in ("auto", "none", "deepseek", "deepseek-legacy"):
                cmd += ["--reasoning-format", reasoning]
            base = os.path.dirname(os.path.abspath(__file__))
            if chat_template == "gptoss":
                cmd += ["--chat-template-file", os.path.join(base, "gptoss_fixed.jinja")]
            elif chat_template == "qwen":
                cmd += ["--chat-template-file", os.path.join(base, "qwen_fixed.jinja")]
            elif chat_template == "gemma":
                cmd += ["--chat-template-file", os.path.join(base, "gemma_fixed.jinja")]
            elif use_jinja:
                cmd += ["--jinja"]
            sampling_preset = body.get("sampling_preset", "default")
            if sampling_preset == "custom":
                cmd += ["--temp", str(body.get("sampling_temp", 0.80)),
                        "--repeat-penalty", str(body.get("sampling_repeat", 1.00)),
                        "--top-k", str(body.get("sampling_top_k", 40)),
                        "--top-p", str(body.get("sampling_top_p", 0.95))]
            elif sampling_preset != "default":
                _sp = {
                    "chat":     (0.70, 1.10, 40,  0.90),
                    "creative": (0.90, 1.15, 60,  0.95),
                    "code":     (0.50, 1.15, 30,  0.85),
                }
                if sampling_preset in _sp:
                    t, r, k, p = _sp[sampling_preset]
                    cmd += ["--temp", str(t), "--repeat-penalty", str(r), "--top-k", str(k), "--top-p", str(p)]
            if flash_attn:
                cmd += ["--flash-attn", "1"]
            # Router-Modus: modelfile.ini generieren falls kein Preset angegeben
            if body.get("router_mode", False) and not body.get("models_preset", ""):
                # Bestes Verzeichnis für Router-Modus: das mit den meisten .gguf-Dateien
                _best_dir = body.get("models_dir") or ""
                if not _best_dir:
                    _best_count = 0
                    for d in models_dirs:
                        p = Path(d)
                        if p.exists():
                            _c = len([f for f in p.rglob("*.gguf") if not f.name.startswith("mtp-")])
                            if _c > _best_count:
                                _best_count = _c
                                _best_dir = d
                if not _best_dir and models_dirs:
                    _best_dir = models_dirs[0]
                models_dir = _best_dir
                preset_path = os.path.join(CONFIG_DIR, "modelfile.ini")
                _generate_modelfile_ini(preset_path, models_dir, body)
                cmd += ["--models-preset", preset_path]
            cmd += rpc_flags
            cmd += turbo_cmd
            cmd += extra_flags           # am Ende: bei doppelten Flags gewinnt die eigene Angabe
            cmd = lock_down_tools(cmd)   # danach, damit die Absicherung nicht überschrieben wird
            try:
                with proc_lock:
                    server_process = subprocess.Popen(
                        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        cwd=build["root"] if os.path.isdir(build["root"]) else None,
                    )
                    server_log = deque(rpc_notes, maxlen=200)
                threading.Thread(target=_drain_stderr, args=(server_process, server_log), daemon=True).start()
                _current_model = "" if router_mode else os.path.basename(str(body.get("model", "")))
                try:
                    _running_fit = None if router_mode else _fit_params(body)
                except ValueError:
                    _running_fit = None
                self.send_json({"ok": True})
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 500)

        elif self.path == "/api/helper/start":
            build = _build_for(body.get("build", ""))
            binary = rpc_server_binary(build)
            if not binary:
                self.send_json({"ok": False, "error": "Der Build „%s“ hat keinen ggml-rpc-server "
                                "(llama.cpp mit -DGGML_RPC=ON bauen)" % build["name"]})
                return
            try:
                port = int(body.get("port", RPC_DEFAULT_PORT))
                if not 1 <= port <= 65535:
                    raise ValueError
            except (TypeError, ValueError):
                self.send_json({"ok": False, "error": "Ungültiger Port"}, 400)
                return
            iface, ip = lan_info()
            bind = "0.0.0.0" if body.get("bind") == "all" or not ip else ip
            cmd = [binary, "-H", bind, "-p", str(port)]
            if body.get("cache", True):
                cmd += ["-c"]
            with proc_lock:
                # Host-Betrieb beenden: als Host und Helfer zugleich teilen sich beide den Grafikspeicher
                _stop_process(server_process)
                _stop_process(helper_process)
            foreign = foreign_llama_server(SERVER_PORT)
            if foreign:
                stop_foreign(SERVER_PORT)
            if tcp_reachable("127.0.0.1:%d" % port, 0.5):
                self.send_json({"ok": False, "error": "Port %d ist schon belegt" % port})
                return
            helper_log.clear()
            helper_log.append("Helfer: " + build["name"])
            if bind == "0.0.0.0":
                helper_log.append("⚠ Offen für alle Netzwerke (0.0.0.0): RPC hat keine Anmeldung, nur im eigenen LAN nutzen.")
            if is_wifi(iface):
                helper_log.append("Hinweis: Verbindung über WLAN (%s), ein Kabel macht RPC deutlich schneller." % iface)
            try:
                with proc_lock:
                    helper_process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                                      cwd=build["root"] if os.path.isdir(build["root"]) else None)
            except OSError as e:
                self.send_json({"ok": False, "error": str(e)}, 500)
                return
            _helper_info = {"build": build["name"], "port": port, "bind": bind,
                            "cache": bool(body.get("cache", True)), "started": time.time(),
                            "devices": local_devices(build)}
            threading.Thread(target=_drain_helper, args=(helper_process,), daemon=True).start()
            self.send_json({"ok": True, "address": "%s:%d" % (ip or bind, port)})

        elif self.path == "/api/helper/stop":
            with proc_lock:
                _stop_process(helper_process)
            self.send_json({"ok": True})

        elif self.path == "/api/rpc/check":
            servers = rpc_addresses(body.get("servers", []))
            build = _build_for(body.get("build", ""))
            self.send_json({"ok": True, "build": build["name"], "servers": rpc_check(servers, build)})

        elif self.path == "/api/stop":
            with proc_lock:
                own = server_process is not None and server_process.poll() is None
                _stop_process(server_process)
            globals()["_router_mode"] = False
            if not own and body.get("stop_external") and not stop_foreign(SERVER_PORT):
                self.send_json({"ok": False, "error": "Der llama-server ließ sich nicht beenden"})
                return
            self.send_json({"ok": True})

        elif self.path == "/api/model-info":
            path = str(body.get("path", ""))
            info = model_info(path) if path.lower().endswith(".gguf") else {"ok": False}
            if info.get("experts"):
                info["moe_cache"] = moe_cache_supported(_build_for(body.get("build", "")))
            self.send_json(info)

        elif self.path == "/api/fit-check":
            try:
                params = _fit_params(body)
            except ValueError as e:
                self.send_json({"status": "unknown", "error": str(e)})
                return
            self.send_json(fit_check(params))

        elif self.path == "/api/file-exists":
            p = body.get("path", "")
            self.send_json({"exists": os.path.isfile(p)})

        elif self.path == "/api/dirs/add":
            path = body.get("path", "").strip()
            if not path:
                self.send_json({"ok": False, "error": "Kein Pfad angegeben"})
                return
            p = Path(path)
            if not p.exists():
                self.send_json({"ok": False, "error": "Verzeichnis nicht gefunden: " + path})
                return
            if path not in models_dirs:
                models_dirs.append(path)
                if APP_MODE:
                    save_config({"models_dir": list(models_dirs)})
            self.send_json({"ok": True, "dirs": models_dirs})

        elif self.path == "/api/dirs/remove":
            path = body.get("path", "")
            if path in models_dirs and len(models_dirs) > 1:
                models_dirs.remove(path)
                if APP_MODE:
                    save_config({"models_dir": list(models_dirs)})
            self.send_json({"ok": True, "dirs": models_dirs})

        elif self.path == "/api/tts":
            try:
                wav = kokoro_tts(body.get("text", ""), body.get("voice", "am_liam"))
                self.send_json({"ok": True,
                                "audio": "data:audio/wav;base64," + base64.b64encode(wav).decode()})
            except ValueError as e:
                self.send_json({"ok": False, "error": str(e)})
            except Exception:
                self.send_json({"ok": False, "error": "TTS fehlgeschlagen."}, 500)

        else:
            self.send_response(404)
            self.end_headers()

    def do_OPTIONS(self):
        origin = self.headers.get("Origin", "")
        self.send_response(200 if not origin or origin in ALLOWED_ORIGINS else 403)
        _cors_headers(self)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()


def main():
    print(f"bagueDev Community Launcher v{VERSION}  ->  http://localhost:{LAUNCHER_PORT}")
    print(f"Modelle: {', '.join(models_dirs)}")
    print("llama.cpp-Builds: " + (", ".join(b["name"] for b in BUILDS) or "keiner gefunden: " + LLAMA_SERVER))
    print(f"llama-server lauscht auf {SERVER_HOST}" + ("  (im LAN erreichbar)" if SERVER_HOST == "0.0.0.0" else ""))
    print("Ctrl+C zum Beenden\n")

    httpd = http.server.ThreadingHTTPServer(("localhost", LAUNCHER_PORT), Handler)

    def open_browser():
        import time
        time.sleep(0.8)
        webbrowser.open(f"http://localhost:{LAUNCHER_PORT}")

    threading.Thread(target=open_browser, daemon=True).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nBeende...")
        _stop_process(server_process)
        httpd.server_close()


if __name__ == "__main__":
    main()
