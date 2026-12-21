#!/usr/bin/env python3
"""V.I.N.CENT als App: der Launcher im eigenen Fenster statt im Browser.

Braucht pywebview mit Qt; der Launcher selbst bleibt bei der Standardbibliothek.
Einstellungen liegen in ~/.config/vincent, Daten in ~/.local/share/vincent.
"""
import fcntl
import http.server
import os
import signal
import socket
import sys
import threading

APP_PORT = 9997     # eigener Port: kollidiert nicht mit dem Launcher aus dem Quellcode (9999)


def _xdg(variable, fallback):
    return os.path.join(os.environ.get(variable) or os.path.expanduser(fallback), "vincent")


os.environ.setdefault("VINCENT_HOME", _xdg("XDG_CONFIG_HOME", "~/.config"))
os.environ.setdefault("VINCENT_DATA", _xdg("XDG_DATA_HOME", "~/.local/share"))
for _folder in (os.environ["VINCENT_HOME"], os.environ["VINCENT_DATA"]):
    os.makedirs(_folder, exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bagueDEV_Launcher as launcher  # noqa: E402  (erst nach den Umgebungsvariablen)


def single_instance():
    """Sperrdatei halten, solange die App läuft. None: es läuft schon eine."""
    handle = open(os.path.join(os.environ["VINCENT_DATA"], "app.lock"), "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def start_http():
    """Launcher-Oberfläche auf APP_PORT, ersatzweise auf einem freien Port."""
    for port in (APP_PORT, 0):
        try:
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), launcher.Handler)
            break
        except OSError:
            if port == 0:
                raise
    port = httpd.server_address[1]
    launcher.LAUNCHER_PORT = port
    launcher.ALLOWED_ORIGINS = {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d/" % port


def main():
    lock = single_instance()
    if lock is None:
        print("V.I.N.CENT läuft bereits.")
        return 0

    import webview

    httpd, url = start_http()
    webview.settings["ALLOW_DOWNLOADS"] = True          # Chat-Export und WAV
    window = webview.create_window("V.I.N.CENT by bagueDev · v%s" % launcher.VERSION, url, width=1100, height=900,
                                   min_size=(720, 560), background_color="#0c0c0e", text_select=True)
    # Beenden über Strg+C oder Abmelden soll denselben Weg gehen wie das Schließen
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: window.destroy())
    try:
        webview.start(gui="qt", private_mode=False,
                      storage_path=os.path.join(os.environ["VINCENT_DATA"], "webview"),
                      icon=os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png"))
    finally:
        launcher._stop_process(launcher.server_process)   # kein belegter Grafikspeicher zurücklassen
        launcher._stop_process(launcher.helper_process)   # auch ein laufender RPC-Helfer
        httpd.shutdown()
        lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
