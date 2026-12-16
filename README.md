# ACCENTUM Plus

Native Linux desktop window, GNOME top-bar tray indicator, and CLI controller for the **Sennheiser ACCENTUM Plus** over BlueZ GAIA v3 RFCOMM.

## Requirements

System packages only (no external pip runtime dependencies):

```bash
sudo apt install python3 python3-gi python3-dbus gir1.2-gtk-4.0 gir1.2-adw-1 bluez
```

For packaging: `dpkg-deb` (Debian `.deb`) and `python3 -m build` (optional wheel build).

## Install

User-local install (`~/.local/bin`, `~/.local/lib/accentum-plus`, desktop entry, icons):

```bash
./install.sh
```

Include login autostart (minimized to tray):

```bash
./install.sh --autostart
```

System-wide install (`/usr/local/bin`, `/usr/share`):

```bash
sudo ./install.sh --system
```

Or install the generated `.deb` package:

```bash
sudo apt install ./dist/accentum-plus_0.1.0_all.deb
```

## Uninstall

User-local uninstall (keeps `~/.config/accentum-plus` settings and saved EQ profiles):

```bash
./uninstall.sh
```

Remove user configuration and saved profiles as well:

```bash
./uninstall.sh --purge
```

System-wide uninstall:

```bash
sudo ./uninstall.sh --system
```

## Build

Runs unit tests, renders icons, and builds `.deb`, `.tar.gz`, `.whl`, and `SHA256SUMS` under `dist/`:

```bash
./build.sh
```

## Usage

Launch desktop UI and tray indicator:

```bash
accentum-plus gui
accentum-plus gui --minimized
```

CLI examples:

```bash
accentum-plus status
accentum-plus battery
accentum-plus anc anc --level 80 --wind auto
accentum-plus eq 1.5 0.5 -0.5 1.0 2.0
accentum-plus profile list
accentum-plus eq-import AutoEq_GraphicEQ.txt --save "AutoEq"
```

Run directly from the source directory without installing via `./accentum-plus`.

## License

Licensed under the GNU General Public License v3.0. See [LICENSE](LICENSE).
