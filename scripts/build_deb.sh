#!/usr/bin/env bash
# The Ubuntu 24.04 x64 package of OpenSolid with its own server inside (docs/ADR-002-desktop-packaging.md).
# Needs: Rust, Node, python3 3.12+, libwebkit2gtk-4.1-dev, libgtk-3-dev, build-essential, pkg-config, dpkg-deb.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="1.2.0~rc4"
PKG="opensolid-desktop"
OUT="$ROOT_DIR/dist/${PKG}_${VERSION}_amd64.deb"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git -C "$ROOT_DIR" log -1 --format=%ct 2>/dev/null || echo 0)}"

(cd "$ROOT_DIR/frontend" && npm ci --no-audit --no-fund && npm run build)
(cd "$ROOT_DIR/src-tauri" && cargo build --release --locked --features custom-protocol)
python3 -B "$ROOT_DIR/scripts/bundle_runtime.py"

LIB="$STAGE/usr/lib/$PKG"
install -Dm755 "$ROOT_DIR/src-tauri/target/release/opensolid-desktop" "$STAGE/usr/bin/opensolid-desktop"
install -Dm644 "$ROOT_DIR/src-tauri/icons/128x128.png" "$STAGE/usr/share/icons/hicolor/128x128/apps/opensolid.png"
mkdir -p "$LIB" "$STAGE/usr/share/applications" "$STAGE/usr/share/doc/$PKG" "$STAGE/DEBIAN" "$ROOT_DIR/dist"
cp -a "$ROOT_DIR/build/runtime" "$LIB/runtime"
ln -s "../../../lib/$PKG/runtime/licenses" "$STAGE/usr/share/doc/$PKG/licenses"

for tool in backup:backup restore-verify:verify; do
  cat > "$STAGE/usr/bin/opensolid-${tool%:*}" <<SH
#!/bin/sh
# Copies of the local database of OpenSolid, see docs/OPERATIONS.md
: "\${OPENSOLID_DATA_DIR:=\${XDG_DATA_HOME:-\$HOME/.local/share}/opensolid}"
: "\${BACKUP_DIR:=\$OPENSOLID_DATA_DIR/backups}"
export OPENSOLID_DATA_DIR BACKUP_DIR
exec /usr/lib/$PKG/runtime/python/bin/python3 -I -B /usr/lib/$PKG/runtime/ops/backup_tool.py ${tool#*:} "\$@"
SH
  chmod 755 "$STAGE/usr/bin/opensolid-${tool%:*}"
done

cat > "$STAGE/usr/share/applications/opensolid.desktop" <<'DESKTOP'
[Desktop Entry]
Name=OpenSolid
Comment=Parametric 3D CAD and assemblies (NURAS LABS)
Exec=/usr/bin/opensolid-desktop
Icon=opensolid
Terminal=false
Type=Application
Categories=Graphics;Engineering;3DGraphics;
DESKTOP

# libgl1 and the X libraries are what VTK inside the CAD kernel loads
cat > "$STAGE/DEBIAN/control" <<CONTROL
Package: $PKG
Version: $VERSION
Section: graphics
Priority: optional
Architecture: amd64
Maintainer: NURAS LABS <release@nuraslabs.kz>
Installed-Size: $(du -sk "$STAGE/usr" | cut -f1)
Depends: libwebkit2gtk-4.1-0, libgtk-3-0t64, libgl1, libx11-6, libxext6, libxrender1
Description: OpenSolid $VERSION, parametric CAD with its own local server
 The package carries Python, the CAD kernel and every library the server needs.
 Data is kept in the home folder of the user and survives removal of the package.
CONTROL

chmod -R u=rwX,go=rX "$STAGE"
dpkg-deb --build --root-owner-group -Zxz "$STAGE" "$OUT"
ls -l "$OUT"
