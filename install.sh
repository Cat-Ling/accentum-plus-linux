#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="accentum-plus"
DESKTOP_ID="com.local.AccentumPlus.desktop"

MODE="user"
CUSTOM_PREFIX=""
ENABLE_AUTOSTART=0
RUN_CHECK=1

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Install ACCENTUM Plus for the current user or system-wide.

Options:
  --user          Install under \$HOME/.local (default)
  --system        Install system-wide under /usr/local and /usr/share (requires root)
  --prefix DIR    Install under DIR (lib, bin, share); honors DESTDIR
  --autostart     Also install a login autostart entry (--minimized to tray)
  --no-check      Skip runtime dependency preflight check
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --user)
            MODE="user"
            CUSTOM_PREFIX=""
            shift
            ;;
        --system)
            MODE="system"
            CUSTOM_PREFIX=""
            shift
            ;;
        --prefix)
            if [[ $# -lt 2 || -z "$2" ]]; then
                echo "Error: --prefix requires a directory argument." >&2
                exit 2
            fi
            MODE="prefix"
            CUSTOM_PREFIX="$2"
            shift 2
            ;;
        --autostart)
            ENABLE_AUTOSTART=1
            shift
            ;;
        --no-check)
            RUN_CHECK=0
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

if [[ "$RUN_CHECK" -eq 1 ]]; then
    if ! command -v python3 >/dev/null 2>&1; then
        echo "Missing required command: python3" >&2
        exit 1
    fi
    if ! python3 -c "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1'); from gi.repository import Gtk, Adw; import dbus" >/dev/null 2>&1; then
        cat >&2 <<EOF
Missing GTK4, Libadwaita, or python3-dbus runtime dependencies.
Install them on Debian/Ubuntu with:
  sudo apt install python3-gi python3-dbus gir1.2-gtk-4.0 gir1.2-adw-1 bluez
EOF
        exit 1
    fi
fi

DESTDIR="${DESTDIR:-}"

if [[ "$MODE" == "system" ]]; then
    if [[ -z "$DESTDIR" && "$(id -u)" -ne 0 ]]; then
        echo "Error: --system requires root privileges (run with sudo)." >&2
        exit 1
    fi
    RUNTIME_BINDIR="/usr/local/bin"
    RUNTIME_LIBDIR="/usr/local/lib/$APP_NAME"
    RUNTIME_DATADIR="/usr/share"
    AUTOSTART_DIR="/etc/xdg/autostart"
elif [[ "$MODE" == "prefix" ]]; then
    CUSTOM_PREFIX="${CUSTOM_PREFIX%/}"
    RUNTIME_BINDIR="$CUSTOM_PREFIX/bin"
    RUNTIME_LIBDIR="$CUSTOM_PREFIX/lib/$APP_NAME"
    RUNTIME_DATADIR="$CUSTOM_PREFIX/share"
    AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
else
    RUNTIME_BINDIR="$HOME/.local/bin"
    RUNTIME_LIBDIR="$HOME/.local/lib/$APP_NAME"
    RUNTIME_DATADIR="${XDG_DATA_HOME:-$HOME/.local/share}"
    AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
fi

INSTALL_BINDIR="${DESTDIR}${RUNTIME_BINDIR}"
INSTALL_LIBDIR="${DESTDIR}${RUNTIME_LIBDIR}"
INSTALL_DATADIR="${DESTDIR}${RUNTIME_DATADIR}"
INSTALL_AUTOSTART="${DESTDIR}${AUTOSTART_DIR}"

if [[ ! -f "$ROOT_DIR/assets/icons/hicolor/scalable/apps/accentum-plus.svg" ]]; then
    python3 "$ROOT_DIR/scripts/render_icons.py"
fi

echo "Installing ACCENTUM Plus ($MODE)..."

# Copy clean package sources
rm -rf "$INSTALL_LIBDIR"
install -d -m 755 "$INSTALL_LIBDIR/accentum_plus"
install -m 644 "$ROOT_DIR/accentum_plus/"*.py "$INSTALL_LIBDIR/accentum_plus/"
python3 -m compileall -q "$INSTALL_LIBDIR/accentum_plus"

# Generate executable launcher pointing to RUNTIME_LIBDIR
install -d -m 755 "$INSTALL_BINDIR"
cat > "$INSTALL_BINDIR/$APP_NAME" <<EOF
#!/usr/bin/env python3
import sys

LIBDIR = "${RUNTIME_LIBDIR}"
if LIBDIR not in sys.path:
    sys.path.insert(0, LIBDIR)

from accentum_plus.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
EOF
chmod 755 "$INSTALL_BINDIR/$APP_NAME"

# Install desktop entry
install -d -m 755 "$INSTALL_DATADIR/applications"
sed "s|@EXEC@|${RUNTIME_BINDIR}/${APP_NAME}|g" \
    "$ROOT_DIR/assets/com.local.AccentumPlus.desktop.in" \
    > "$INSTALL_DATADIR/applications/$DESKTOP_ID"
chmod 644 "$INSTALL_DATADIR/applications/$DESKTOP_ID"

# Install hicolor icons
for rel in \
    "scalable/apps/accentum-plus.svg" \
    "scalable/apps/accentum-plus-symbolic.svg" \
    "64x64/apps/accentum-plus.png" \
    "128x128/apps/accentum-plus.png" \
    "256x256/apps/accentum-plus.png"; do
    install -d -m 755 "$INSTALL_DATADIR/icons/hicolor/$(dirname "$rel")"
    install -m 644 "$ROOT_DIR/assets/icons/hicolor/$rel" "$INSTALL_DATADIR/icons/hicolor/$rel"
done

# Optional autostart desktop entry
if [[ "$ENABLE_AUTOSTART" -eq 1 ]]; then
    install -d -m 755 "$INSTALL_AUTOSTART"
    cat > "$INSTALL_AUTOSTART/$DESKTOP_ID" <<EOF
[Desktop Entry]
Type=Application
Name=ACCENTUM Plus
Comment=Start ACCENTUM Plus tray controller in the background
Exec=${RUNTIME_BINDIR}/${APP_NAME} gui --minimized
Icon=accentum-plus
Terminal=false
StartupWMClass=com.local.AccentumPlus
X-GNOME-Autostart-enabled=true
EOF
    chmod 644 "$INSTALL_AUTOSTART/$DESKTOP_ID"
fi

# Refresh desktop & icon caches if available (skip when staging into DESTDIR)
if [[ -z "$DESTDIR" ]]; then
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -f -t "$INSTALL_DATADIR/icons/hicolor" >/dev/null 2>&1 || true
    fi
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$INSTALL_DATADIR/applications" >/dev/null 2>&1 || true
    fi
fi

echo "Installed:"
echo "  Binary:   $INSTALL_BINDIR/$APP_NAME"
echo "  Package:  $INSTALL_LIBDIR"
echo "  Desktop:  $INSTALL_DATADIR/applications/$DESKTOP_ID"
echo "  Icons:    $INSTALL_DATADIR/icons/hicolor"
if [[ "$ENABLE_AUTOSTART" -eq 1 ]]; then
    echo "  Autostart:$INSTALL_AUTOSTART/$DESKTOP_ID"
fi

if [[ "$MODE" == "user" && ":$PATH:" != *":$RUNTIME_BINDIR:"* ]]; then
    echo
    echo "Note: $RUNTIME_BINDIR is not in your PATH. Add it to your shell profile or run $RUNTIME_BINDIR/$APP_NAME"
fi
