#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIST_DIR="$ROOT_DIR/dist"
BUILD_ROOT="$ROOT_DIR/.build-stage"
PKG_NAME="accentum-plus"
DESKTOP_ID="com.local.AccentumPlus.desktop"

RUN_TESTS=1
BUILD_DEB=1
BUILD_TAR=1
BUILD_WHEEL=1
CLEAN_ONLY=0

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Build native release artifacts (.deb, .tar.gz, .whl, SHA256SUMS) in dist/.

Options:
  --skip-tests    Skip running the unit test suite before building
  --no-deb        Skip building the Debian/Ubuntu .deb package
  --no-tar        Skip building the portable .tar.gz archive
  --no-wheel      Skip building the Python wheel
  --clean         Remove build/ and dist/ artifacts and exit
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --skip-tests)
            RUN_TESTS=0
            shift
            ;;
        --no-deb)
            BUILD_DEB=0
            shift
            ;;
        --no-tar)
            BUILD_TAR=0
            shift
            ;;
        --no-wheel)
            BUILD_WHEEL=0
            shift
            ;;
        --clean)
            CLEAN_ONLY=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

rm -rf "$BUILD_ROOT" "$ROOT_DIR/build" "$DIST_DIR" "$ROOT_DIR"/*.egg-info
if [[ "$CLEAN_ONLY" -eq 1 ]]; then
    echo "Cleaned build artifacts."
    exit 0
fi

VERSION="$(python3 -c '
import ast, pathlib
tree = ast.parse(pathlib.Path("'"$ROOT_DIR"'/accentum_plus/__init__.py").read_text())
for node in tree.body:
    if isinstance(node, ast.Assign):
        for t in node.targets:
            if getattr(t, "id", None) == "__version__":
                print(ast.literal_eval(node.value))
')"

if [[ -z "$VERSION" ]]; then
    echo "Failed to detect version from accentum_plus/__init__.py" >&2
    exit 1
fi

if [[ "$RUN_TESTS" -eq 1 ]]; then
    echo "[1/5] Running unit tests..."
    python3 -m unittest discover -s "$ROOT_DIR/tests" -v
fi

echo "[2/5] Rendering icons..."
python3 "$ROOT_DIR/scripts/render_icons.py"

mkdir -p "$DIST_DIR"

if [[ "$BUILD_DEB" -eq 1 ]]; then
    if ! command -v dpkg-deb >/dev/null 2>&1; then
        echo "Error: dpkg-deb not found (pass --no-deb to skip .deb packaging)." >&2
        exit 1
    fi
    echo "[3/5] Building Debian package..."
    DEB_STAGE="$BUILD_ROOT/deb/${PKG_NAME}_${VERSION}_all"
    install -d -m 755 \
        "$DEB_STAGE/DEBIAN" \
        "$DEB_STAGE/usr/bin" \
        "$DEB_STAGE/usr/lib/$PKG_NAME/accentum_plus" \
        "$DEB_STAGE/usr/share/applications"

    install -m 644 "$ROOT_DIR/accentum_plus/"*.py "$DEB_STAGE/usr/lib/$PKG_NAME/accentum_plus/"

    cat > "$DEB_STAGE/usr/bin/$PKG_NAME" <<'EOF'
#!/usr/bin/env python3
import sys

LIBDIR = "/usr/lib/accentum-plus"
if LIBDIR not in sys.path:
    sys.path.insert(0, LIBDIR)

from accentum_plus.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
EOF
    chmod 755 "$DEB_STAGE/usr/bin/$PKG_NAME"

    sed "s|@EXEC@|/usr/bin/${PKG_NAME}|g" \
        "$ROOT_DIR/assets/com.local.AccentumPlus.desktop.in" \
        > "$DEB_STAGE/usr/share/applications/$DESKTOP_ID"
    chmod 644 "$DEB_STAGE/usr/share/applications/$DESKTOP_ID"

    for rel in \
        "scalable/apps/accentum-plus.svg" \
        "scalable/apps/accentum-plus-symbolic.svg" \
        "64x64/apps/accentum-plus.png" \
        "128x128/apps/accentum-plus.png" \
        "256x256/apps/accentum-plus.png"; do
        install -d -m 755 "$DEB_STAGE/usr/share/icons/hicolor/$(dirname "$rel")"
        install -m 644 "$ROOT_DIR/assets/icons/hicolor/$rel" "$DEB_STAGE/usr/share/icons/hicolor/$rel"
    done

    INSTALLED_KB="$(du -sk "$DEB_STAGE/usr" | awk '{print $1}')"
    cat > "$DEB_STAGE/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $VERSION
Section: sound
Priority: optional
Architecture: all
Installed-Size: $INSTALLED_KB
Depends: python3 (>= 3.10), python3-gi, python3-dbus, gir1.2-gtk-4.0, gir1.2-adw-1, bluez
Maintainer: Cat-Ling <cat-ling@yemoja.xyz>
Description: Linux desktop, GNOME tray, and CLI controller for Sennheiser ACCENTUM Plus
 Controls ANC/Transparency, 5-band Equalizer, local EQ profiles, AutoEq
 import/export, battery alerts, and device settings over BlueZ GAIA v3.
EOF
    chmod 644 "$DEB_STAGE/DEBIAN/control"

    cat > "$DEB_STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v python3 >/dev/null 2>&1; then
    python3 -m compileall -q /usr/lib/accentum-plus/accentum_plus || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
EOF
    chmod 755 "$DEB_STAGE/DEBIAN/postinst"

    cat > "$DEB_STAGE/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
rm -rf /usr/lib/accentum-plus/accentum_plus/__pycache__
EOF
    chmod 755 "$DEB_STAGE/DEBIAN/prerm"

    cat > "$DEB_STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
EOF
    chmod 755 "$DEB_STAGE/DEBIAN/postrm"

    dpkg-deb --root-owner-group --build "$DEB_STAGE" "$DIST_DIR/${PKG_NAME}_${VERSION}_all.deb" >/dev/null
fi

if [[ "$BUILD_TAR" -eq 1 ]]; then
    echo "[4/5] Building portable Linux tarball..."
    TAR_NAME="${PKG_NAME}-${VERSION}-linux"
    TAR_STAGE="$BUILD_ROOT/tar/$TAR_NAME"
    mkdir -p "$TAR_STAGE/accentum_plus" "$TAR_STAGE/tests" "$TAR_STAGE/scripts" "$TAR_STAGE/assets"
    cp "$ROOT_DIR/accentum_plus/"*.py "$TAR_STAGE/accentum_plus/"
    cp "$ROOT_DIR/tests/"*.py "$TAR_STAGE/tests/"
    cp "$ROOT_DIR/scripts/render_icons.py" "$TAR_STAGE/scripts/"
    cp -a "$ROOT_DIR/assets/icons" "$TAR_STAGE/assets/"
    cp "$ROOT_DIR/assets/com.local.AccentumPlus.desktop.in" "$TAR_STAGE/assets/"
    cp "$ROOT_DIR/accentum-plus" "$ROOT_DIR/install.sh" "$ROOT_DIR/uninstall.sh" \
       "$ROOT_DIR/build.sh" "$ROOT_DIR/pyproject.toml" "$ROOT_DIR/README.md" \
       "$ROOT_DIR/LICENSE" "$ROOT_DIR/.gitignore" "$TAR_STAGE/"
    chmod 755 "$TAR_STAGE/accentum-plus" "$TAR_STAGE/install.sh" "$TAR_STAGE/uninstall.sh" \
              "$TAR_STAGE/build.sh" "$TAR_STAGE/scripts/render_icons.py"
    tar -C "$BUILD_ROOT/tar" -czf "$DIST_DIR/${TAR_NAME}.tar.gz" "$TAR_NAME"
fi

if [[ "$BUILD_WHEEL" -eq 1 ]]; then
    if python3 -I -c "import build.__main__" >/dev/null 2>&1; then
        echo "[5/5] Building Python wheel..."
        python3 -I -m build --wheel --no-isolation --outdir "$DIST_DIR" "$ROOT_DIR" >/dev/null
    elif python3 -I -c "import pip, setuptools, wheel" >/dev/null 2>&1; then
        echo "[5/5] Building Python wheel (via pip wheel)..."
        python3 -I -m pip wheel --no-deps --no-build-isolation --wheel-dir "$DIST_DIR" "$ROOT_DIR" >/dev/null
    else
        echo "[5/5] Skipping wheel (python3-build or python3-pip+setuptools+wheel not installed)."
    fi
fi

(
    cd "$DIST_DIR"
    shopt -s nullglob
    files=(*.deb *.tar.gz *.whl)
    if [[ "${#files[@]}" -gt 0 ]]; then
        sha256sum "${files[@]}" > SHA256SUMS
    fi
)

rm -rf "$BUILD_ROOT" "$ROOT_DIR/build" "$ROOT_DIR"/*.egg-info
echo
echo "Artifacts built in $DIST_DIR:"
ls -lh "$DIST_DIR"
