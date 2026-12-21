#!/usr/bin/env bash
# Baut dist/VINCENT-<Version>-x86_64.AppImage (Launcher im eigenen Fenster, ohne MCP-Server).
# Lädt ein eigenständiges Python, pywebview/PySide6 und appimagetool; am Rechner wird nichts installiert.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${VINCENT_BUILD_DIR:-$HOME/.cache/vincent-build}"
VERSION="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$ROOT/bagueDEV_Launcher.py")"

PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
PY_SHA="9c494efad4224aa6f6ed2e0083ff26abd2a743c6698451fd99758974b453a617"
TOOL_URL="https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
TOOL_SHA="e8c1169c4af66c3184d7ee110713d4be04befe671fa358e2c1591ee840553b03"

fetch() {   # URL Ziel SHA256
    [ -f "$2" ] && echo "$3  $2" | sha256sum -c --status && return
    curl -fL --retry 3 -o "$2" "$1"
    echo "$3  $2" | sha256sum -c --status || { echo "Prüfsumme falsch: $2" >&2; exit 1; }
}

mkdir -p "$WORK" "$ROOT/dist"
fetch "$PY_URL" "$WORK/python.tar.gz" "$PY_SHA"
fetch "$TOOL_URL" "$WORK/appimagetool" "$TOOL_SHA"
chmod +x "$WORK/appimagetool"

APPDIR="$WORK/VINCENT.AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/app/assets"
tar -xzf "$WORK/python.tar.gz" -C "$APPDIR"
"$APPDIR/python/bin/python3" -I -m pip install --quiet --no-warn-script-location \
    "pywebview==6.*" qtpy "PySide6-Essentials==6.12.1" "PySide6-Addons==6.12.1" "PySide6-WebEngine==6.12.1.*"

# Nicht benötigte Qt-Teile entfernen (Größe)
SITE="$("$APPDIR/python/bin/python3" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
( cd "$SITE/PySide6"
  rm -rf assistant designer linguist lupdate lrelease qmlls qmlformat qmllint qmlcachegen \
         include glue typesystems doc scripts examples Qt/metatypes Qt/modules
  rm -f Qt/resources/*.debug.* Qt/lib/libQt6Designer* Qt/lib/libQt6Quick3D* Qt/lib/libQt63D* \
        Qt/lib/libQt6Charts* Qt/lib/libQt6DataVisualization* Qt/lib/libQt6Graphs* Qt/lib/libQt6Pdf[A-Z]* \
        QtDesigner* QtQuick3D* Qt3D* QtCharts* QtDataVisualization* QtGraphs* QtPdf*
  find Qt/translations -type f ! -name '*_de.*' ! -name '*_en*' ! -path '*qtwebengine_locales*' -delete
  if [ -d Qt/translations/qtwebengine_locales ]; then
      find Qt/translations/qtwebengine_locales -type f ! -name 'de.pak' ! -name 'en-US.pak' -delete
  fi )

# Bibliotheken, die Qt unter X11 braucht und die nicht überall installiert sind
for lib in libxcb-cursor.so.0 libxcb-icccm.so.4 libxcb-keysyms.so.1 libxcb-image.so.0 \
           libxcb-render-util.so.0 libxcb-util.so.1 libxcb-xkb.so.1 libxkbcommon-x11.so.0; do
    path="$(/sbin/ldconfig -p | awk -v l="$lib" '$1 == l && /x86-64/ && !n++ {print $NF}')"
    if [ -n "$path" ]; then cp -L "$path" "$SITE/PySide6/Qt/lib/$lib"
    else echo "Warnung: $lib fehlt auf diesem Rechner und wird nicht eingepackt" >&2; fi
done

cp "$ROOT/bagueDEV_Launcher.py" "$ROOT/vincent_app.py" "$ROOT"/*_fixed.jinja "$ROOT/LICENSE" "$APPDIR/app/"
cp "$ROOT/assets/icon.png" "$ROOT/assets/icon_256.png" "$APPDIR/app/assets/"
cp "$ROOT/assets/icon_256.png" "$APPDIR/vincent.png"

cat > "$APPDIR/vincent.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=V.I.N.CENT
Comment=Lokaler KI-Launcher für llama.cpp
Exec=AppRun
Icon=vincent
Categories=Development;Utility;
Terminal=false
StartupWMClass=vincent_app.py
EOF

# Kein LD_LIBRARY_PATH: es würde sich auf den gestarteten llama-server vererben
cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/python/bin/python3" -I -B "$HERE/app/vincent_app.py" "$@"
EOF
chmod +x "$APPDIR/AppRun"

OUT="$ROOT/dist/VINCENT-$VERSION-x86_64.AppImage"
ARCH=x86_64 "$WORK/appimagetool" --appimage-extract-and-run "$APPDIR" "$OUT"
ls -lh "$OUT"
