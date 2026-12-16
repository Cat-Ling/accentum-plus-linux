"""Native GNOME StatusNotifierItem + D-Bus menu tray indicator."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import dbus
import dbus.service

from .protocol import HeadsetState, SoundMode

SNI_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

SNI_IFACE = "org.kde.StatusNotifierItem"
MENU_IFACE = "com.canonical.dbusmenu"

ID_HEADER = 1
ID_SEP_1 = 2
ID_MODE_ANC = 10
ID_MODE_ADAPTIVE = 11
ID_MODE_TRANSPARENCY = 12
ID_MODE_OFF = 13
ID_BASS_BOOST = 20
ID_SEP_2 = 21
ID_OPEN_WINDOW = 30
ID_RECONNECT = 31
ID_QUIT = 32


def _disconnected_icon_name() -> str:
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    search_dirs = (
        xdg_data / "icons" / "hicolor" / "scalable" / "apps",
        Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps",
        Path("/usr/local/share/icons/hicolor/scalable/apps"),
        Path("/usr/share/icons/hicolor/scalable/apps"),
    )
    for directory in search_dirs:
        if (directory / "accentum-plus-symbolic.svg").is_file():
            return "accentum-plus-symbolic"
    return "audio-headphones-symbolic"


def choose_battery_icon(state: HeadsetState, connected: bool, critical_threshold: int) -> str:
    if not connected or state.battery_percent is None:
        return _disconnected_icon_name()
    pct = state.battery_percent
    if not state.is_charging and pct <= critical_threshold:
        return "battery-caution-symbolic"
    rounded = max(0, min(100, ((pct + 5) // 10) * 10))
    if state.is_charging:
        return f"battery-level-{rounded}-charging-symbolic"
    return f"battery-level-{rounded}-symbolic"


def build_menu_spec(st: HeadsetState, conn: bool) -> List[Tuple[int, Dict[str, object]]]:
    if conn and st.battery_percent is not None:
        chg = " (Charging)" if st.is_charging else ""
        header = f"{st.local_name} — {st.battery_percent}%{chg}"
    elif conn:
        header = f"{st.local_name} — Connected"
    else:
        header = "ACCENTUM Plus — Disconnected"

    mode = st.noise_control_mode
    return [
        (ID_HEADER, {"label": header, "enabled": False}),
        (ID_SEP_1, {"type": "separator"}),
        (
            ID_MODE_ANC,
            {
                "label": "ANC",
                "toggle-type": "radio",
                "toggle-state": 1 if mode == "anc" else 0,
                "enabled": conn,
            },
        ),
        (
            ID_MODE_ADAPTIVE,
            {
                "label": "Adaptive ANC",
                "toggle-type": "radio",
                "toggle-state": 1 if mode == "adaptive" else 0,
                "enabled": conn,
            },
        ),
        (
            ID_MODE_TRANSPARENCY,
            {
                "label": "Transparency",
                "toggle-type": "radio",
                "toggle-state": 1 if mode == "transparency" else 0,
                "enabled": conn,
            },
        ),
        (
            ID_MODE_OFF,
            {
                "label": "Noise Control Off",
                "toggle-type": "radio",
                "toggle-state": 1 if mode == "off" else 0,
                "enabled": conn,
            },
        ),
        (
            ID_BASS_BOOST,
            {
                "label": "Bass Boost",
                "toggle-type": "checkmark",
                "toggle-state": 1 if st.bass_boost else 0,
                "enabled": conn and st.sound_mode == SoundMode.EQUALIZER,
            },
        ),
        (ID_SEP_2, {"type": "separator"}),
        (ID_OPEN_WINDOW, {"label": "Open Controls", "enabled": True}),
        (ID_RECONNECT, {"label": "Reconnect", "enabled": not conn}),
        (ID_QUIT, {"label": "Quit", "enabled": True}),
    ]


class _DbusMenu(dbus.service.Object):
    def __init__(self, bus: dbus.SessionBus, tray: "TrayIndicator") -> None:
        super().__init__(bus, MENU_PATH)
        self._tray = tray
        self.revision = 1

    @dbus.service.signal(MENU_IFACE, signature="ui")
    def LayoutUpdated(self, revision: int, parent: int) -> None:
        pass

    @dbus.service.signal(MENU_IFACE, signature="a(ia{sv})a(ias)")
    def ItemsPropertiesUpdated(self, updated: list, removed: list) -> None:
        pass

    def _build_children(self) -> List[Tuple[int, Dict[str, object], List[object]]]:
        items = build_menu_spec(self._tray.state, self._tray.connected)
        return [
            (
                dbus.Int32(item_id),
                dbus.Dictionary(props, signature="sv"),
                dbus.Array([], signature="v"),
            )
            for item_id, props in items
        ]

    @dbus.service.method(MENU_IFACE, in_signature="iias", out_signature="u(ia{sv}av)")
    def GetLayout(self, parent_id: int, recursion_depth: int, property_names: List[str]):
        if int(parent_id) != 0:
            return dbus.UInt32(self.revision), (
                dbus.Int32(parent_id),
                dbus.Dictionary({}, signature="sv"),
                dbus.Array([], signature="v"),
            )
        children = self._build_children()
        wrapped = [dbus.Struct(c, signature="ia{sv}av") for c in children]
        root = (
            dbus.Int32(0),
            dbus.Dictionary({"children-display": "submenu"}, signature="sv"),
            dbus.Array(wrapped, signature="v"),
        )
        return dbus.UInt32(self.revision), root

    @dbus.service.method(MENU_IFACE, in_signature="aias", out_signature="a(ia{sv})")
    def GetGroupProperties(self, ids: List[int], property_names: List[str]):
        wanted = {int(i) for i in ids}
        out = []
        for item_id, props, _ in self._build_children():
            if int(item_id) in wanted:
                out.append((item_id, props))
        return out

    @dbus.service.method(MENU_IFACE, in_signature="is", out_signature="v")
    def GetProperty(self, item_id: int, name: str):
        for cid, props, _ in self._build_children():
            if int(cid) == int(item_id) and str(name) in props:
                return props[str(name)]
        return ""

    @dbus.service.method(MENU_IFACE, in_signature="isvu", out_signature="")
    def Event(self, item_id: int, event_id: str, data: object, timestamp: int) -> None:
        if str(event_id) == "clicked":
            self._tray.handle_menu_click(int(item_id))

    @dbus.service.method(MENU_IFACE, in_signature="a(isvu)", out_signature="ai")
    def EventGroup(self, events: list):
        for item_id, event_id, _, _ in events:
            if str(event_id) == "clicked":
                self._tray.handle_menu_click(int(item_id))
        return dbus.Array([], signature="i")

    @dbus.service.method(MENU_IFACE, in_signature="i", out_signature="b")
    def AboutToShow(self, item_id: int) -> bool:
        return False

    @dbus.service.method(MENU_IFACE, in_signature="ai", out_signature="aiai")
    def AboutToShowGroup(self, ids: List[int]):
        return dbus.Array([], signature="i"), dbus.Array([], signature="i")


class _StatusNotifierItem(dbus.service.Object):
    def __init__(self, bus: dbus.SessionBus, tray: "TrayIndicator") -> None:
        super().__init__(bus, SNI_PATH)
        self._tray = tray

    @dbus.service.signal(SNI_IFACE, signature="")
    def NewIcon(self) -> None:
        pass

    @dbus.service.signal(SNI_IFACE, signature="")
    def NewToolTip(self) -> None:
        pass

    @dbus.service.signal(SNI_IFACE, signature="s")
    def NewStatus(self, status: str) -> None:
        pass

    @dbus.service.signal(SNI_IFACE, signature="ss")
    def NewTitle(self, title: str = "", label: str = "") -> None:
        pass

    @dbus.service.signal(SNI_IFACE, signature="ss")
    def XAyatanaNewLabel(self, label: str, guide: str) -> None:
        pass

    @dbus.service.method(SNI_IFACE, in_signature="ii", out_signature="")
    def Activate(self, x: int, y: int) -> None:
        self._tray.on_toggle_window()

    @dbus.service.method(SNI_IFACE, in_signature="ii", out_signature="")
    def SecondaryActivate(self, x: int, y: int) -> None:
        self._tray.on_toggle_window()

    @dbus.service.method(SNI_IFACE, in_signature="ii", out_signature="")
    def ContextMenu(self, x: int, y: int) -> None:
        pass

    @dbus.service.method(SNI_IFACE, in_signature="is", out_signature="")
    def Scroll(self, delta: int, orientation: str) -> None:
        pass

    def _props(self) -> Dict[str, object]:
        st = self._tray.state
        conn = self._tray.connected
        icon = choose_battery_icon(st, conn, self._tray.critical_threshold)
        if conn and st.battery_percent is not None:
            label = f"{st.battery_percent}%"
            parts = [f"{st.battery_percent}%"]
            if st.is_charging:
                parts.append("Charging")
            mode_names = {
                "anc": "ANC",
                "adaptive": "Adaptive ANC",
                "transparency": "Transparency",
                "off": "ANC Off",
            }
            parts.append(mode_names[st.noise_control_mode])
            if st.codec_id != 255:
                parts.append(st.codec_name)
            detail = " · ".join(parts)
        elif conn:
            label = ""
            detail = "Connected"
        else:
            label = ""
            detail = "Disconnected"

        return {
            "Category": "Hardware",
            "Id": "accentum-plus",
            "Title": st.local_name or "ACCENTUM Plus",
            "Status": "Active",
            "IconName": icon,
            "IconThemePath": "",
            "AttentionIconName": "battery-caution-symbolic",
            "OverlayIconName": "",
            "Menu": dbus.ObjectPath(MENU_PATH),
            "ItemIsMenu": False,
            "X-Ayatana-Label": label,
            "X-Ayatana-Label-Guide": "100%",
            "ToolTip": dbus.Struct(
                (icon, dbus.Array([], signature="(iiay)"), st.local_name or "ACCENTUM Plus", detail),
                signature="sa(iiay)ss",
            ),
        }

    @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="ss", out_signature="v")
    def Get(self, interface_name: str, property_name: str):
        if str(interface_name) != SNI_IFACE:
            raise dbus.exceptions.DBusException(f"Unknown interface {interface_name}")
        props = self._props()
        if str(property_name) not in props:
            raise dbus.exceptions.DBusException(f"Unknown property {property_name}")
        return props[str(property_name)]

    @dbus.service.method(dbus.PROPERTIES_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface_name: str):
        if str(interface_name) != SNI_IFACE:
            return dbus.Dictionary({}, signature="sv")
        return dbus.Dictionary(self._props(), signature="sv")


class TrayIndicator:
    """Manages the GNOME StatusNotifierItem tray icon and quick menu."""

    def __init__(
        self,
        on_toggle_window: Callable[[], None],
        on_set_noise_mode: Callable[[str], None],
        on_toggle_bass_boost: Callable[[], None],
        on_reconnect: Callable[[], None],
        on_quit: Callable[[], None],
        critical_threshold: int = 10,
    ) -> None:
        self.on_toggle_window = on_toggle_window
        self._on_set_noise_mode = on_set_noise_mode
        self._on_toggle_bass_boost = on_toggle_bass_boost
        self._on_reconnect = on_reconnect
        self._on_quit = on_quit
        self.critical_threshold = critical_threshold

        self.state = HeadsetState()
        self.connected = False
        self._bus = dbus.SessionBus()
        self._bus_name: Optional[dbus.service.BusName] = None
        self._sni: Optional[_StatusNotifierItem] = None
        self._menu: Optional[_DbusMenu] = None

    def start(self) -> None:
        if self._sni is not None:
            return
        self._menu = _DbusMenu(self._bus, self)
        self._sni = _StatusNotifierItem(self._bus, self)
        try:
            watcher = self._bus.get_object("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher")
            iface = dbus.Interface(watcher, "org.kde.StatusNotifierWatcher")
            iface.RegisterStatusNotifierItem(SNI_PATH)
        except dbus.DBusException:
            # Desktop environment may not run a StatusNotifierWatcher; keep app alive.
            pass

    def update(self, state: HeadsetState, connected: bool, critical_threshold: Optional[int] = None) -> None:
        self.state = state
        self.connected = connected
        if critical_threshold is not None:
            self.critical_threshold = critical_threshold
        if self._sni is None or self._menu is None:
            return
        props = self._sni._props()
        self._sni.NewIcon()
        self._sni.NewToolTip()
        self._sni.XAyatanaNewLabel(str(props["X-Ayatana-Label"]), "100%")
        self._menu.revision += 1
        self._menu.LayoutUpdated(self._menu.revision, 0)

    def handle_menu_click(self, item_id: int) -> None:
        if item_id == ID_MODE_ANC:
            self._on_set_noise_mode("anc")
        elif item_id == ID_MODE_ADAPTIVE:
            self._on_set_noise_mode("adaptive")
        elif item_id == ID_MODE_TRANSPARENCY:
            self._on_set_noise_mode("transparency")
        elif item_id == ID_MODE_OFF:
            self._on_set_noise_mode("off")
        elif item_id == ID_BASS_BOOST:
            self._on_toggle_bass_boost()
        elif item_id == ID_OPEN_WINDOW:
            self.on_toggle_window()
        elif item_id == ID_RECONNECT:
            self._on_reconnect()
        elif item_id == ID_QUIT:
            self._on_quit()
