#!/usr/bin/env bash
set -euo pipefail

APP_NAME="accentum-plus"
DESKTOP_ID="com.local.AccentumPlus.desktop"

MODE="user"
CUSTOM_PREFIX=""
PURGE=0

usage() {
    cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Uninstall ACCENTUM Plus.

Options:
  --user          Uninstall from \$HOME/.local (default)
  --system        Uninstall from /usr/local and /usr/share (requires root)
  --prefix DIR    Uninstall from DIR (lib, bin, share)
  --purge         Also delete user config and saved EQ profiles (~/.config/accentum-plus)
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
        --purge)
            PURGE=1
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

if [[ "$MODE" == "system" ]]; then
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "Error: --system requires root privileges (run with sudo)." >&2
        exit 1
    fi
    BINDIR="/usr/local/bin"
    LIBDIR="/usr/local/lib/$APP_NAME"
    DATADIR="/usr/share"
    AUTOSTART_FILE="/etc/xdg/autostart/$DESKTOP_ID"
elif [[ "$MODE" == "prefix" ]]; then
    CUSTOM_PREFIX="${CUSTOM_PREFIX%/}"
    BINDIR="$CUSTOM_PREFIX/bin"
    LIBDIR="$CUSTOM_PREFIX/lib/$APP_NAME"
    DATADIR="$CUSTOM_PREFIX/share"
    AUTOSTART_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$DESKTOP_ID"
else
    BINDIR="$HOME/.local/bin"
    LIBDIR="$HOME/.local/lib/$APP_NAME"
    DATADIR="${XDG_DATA_HOME:-$HOME/.local/share}"
    AUTOSTART_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$DESKTOP_ID"
fi

removed=()

remove_file() {
    local target="$1"
    if [[ -e "$target" || -L "$target" ]]; then
        rm -f "$target"
        removed+=("$target")
    fi
}

remove_dir() {
    local target="$1"
    if [[ -d "$target" ]]; then
        rm -rf "$target"
        removed+=("$target")
    fi
}

remove_file "$BINDIR/$APP_NAME"
remove_dir "$LIBDIR"
remove_file "$DATADIR/applications/$DESKTOP_ID"
remove_file "$AUTOSTART_FILE"

for rel in \
    "scalable/apps/accentum-plus.svg" \
    "scalable/apps/accentum-plus-symbolic.svg" \
    "64x64/apps/accentum-plus.png" \
    "128x128/apps/accentum-plus.png" \
    "256x256/apps/accentum-plus.png"; do
    remove_file "$DATADIR/icons/hicolor/$rel"
done

if command -v gtk-update-icon-cache >/dev/null 2>&1 && [[ -d "$DATADIR/icons/hicolor" ]]; then
    gtk-update-icon-cache -f -t "$DATADIR/icons/hicolor" >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1 && [[ -d "$DATADIR/applications" ]]; then
    update-desktop-database "$DATADIR/applications" >/dev/null 2>&1 || true
fi

CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/accentum-plus"
if [[ "$PURGE" -eq 1 ]]; then
    remove_dir "$CONFIG_DIR"
fi

if [[ "${#removed[@]}" -eq 0 ]]; then
    echo "No installed ACCENTUM Plus files found for --$MODE."
else
    echo "Removed:"
    for item in "${removed[@]}"; do
        echo "  $item"
    done
fi

if [[ "$PURGE" -eq 0 && -d "$CONFIG_DIR" ]]; then
    echo "Kept user config and EQ profiles at $CONFIG_DIR (pass --purge to remove)."
fi
