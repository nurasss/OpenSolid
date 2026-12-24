#!/usr/bin/env bash
set -euo pipefail

# Build real Ubuntu 24.04 x64 .deb package for OpenSolid Desktop v1.2.0 (Tauri v2)
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="1.2.0~rc3"
ARCH="amd64"
PKG_NAME="opensolid-desktop_${VERSION}_${ARCH}"
OUT_DIR="$ROOT_DIR/dist"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

BIN="$ROOT_DIR/src-tauri/target/release/opensolid-desktop"
if [ ! -f "$BIN" ]; then
  echo "Release binary missing: $BIN. Run cargo build --release in src-tauri/ first." >&2
  exit 1
fi

mkdir -p "$OUT_DIR"
mkdir -p "$STAGE/DEBIAN"
mkdir -p "$STAGE/usr/bin"
mkdir -p "$STAGE/usr/share/applications"
mkdir -p "$STAGE/usr/share/icons/hicolor/128x128/apps"
mkdir -p "$STAGE/usr/share/opensolid/backend"

cp "$BIN" "$STAGE/usr/bin/opensolid-desktop"
chmod 755 "$STAGE/usr/bin/opensolid-desktop"

cp "$ROOT_DIR/src-tauri/icons/128x128.png" "$STAGE/usr/share/icons/hicolor/128x128/apps/opensolid.png"
cp -r "$ROOT_DIR/backend/app" "$ROOT_DIR/backend/alembic" "$ROOT_DIR/backend/alembic.ini" "$ROOT_DIR/backend/pyproject.toml" "$STAGE/usr/share/opensolid/backend/"
find "$STAGE/usr/share/opensolid/backend" -name "__pycache__" -type d -exec rm -rf {} +
find "$STAGE/usr/share/opensolid/backend" -name "*.pyc" -type f -delete

cat > "$STAGE/usr/share/applications/opensolid.desktop" <<'EOF'
[Desktop Entry]
Name=OpenSolid
Comment=Parametric 3D CAD & Assembly Platform (NURAS LABS, Wave 5)
Exec=/usr/bin/opensolid-desktop
Icon=opensolid
Terminal=false
Type=Application
Categories=Graphics;Engineering;3DGraphics;
EOF

cat > "$STAGE/DEBIAN/control" <<EOF
Package: opensolid-desktop
Version: ${VERSION}
Section: graphics
Priority: optional
Architecture: ${ARCH}
Maintainer: NURAS LABS <release@nuraslabs.kz>
Depends: libwebkit2gtk-4.1-0, libgtk-3-0t64, libayatana-appindicator3-1, librsvg2-2
Description: OpenSolid v${VERSION} Parametric 3D CAD & Assembly Desktop (Tauri v2)
 Local-first parametric CAD desktop shell embedding offline frontend assets,
 atomic WAL-journaled local outbox storage, and OpenCASCADE backend integration.
EOF

dpkg-deb --build --root-owner-group "$STAGE" "$OUT_DIR/${PKG_NAME}.deb"
ls -lh "$OUT_DIR/${PKG_NAME}.deb"
dpkg-deb -I "$OUT_DIR/${PKG_NAME}.deb" | head -n 15
