"""GTK4 + Libadwaita desktop interface for Sennheiser ACCENTUM Plus."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

import dbus.mainloop.glib
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from .config import AppConfig, load_config, save_config
from .eq_import import ImportResult, export_profiles_json, import_eq_file
from .notifications import BatteryNotifier
from .profiles import ProfileStore, SoundProfile, resolve_reset_target
from .protocol import (
    AUTO_POWER_OFF_OPTIONS,
    EQ_DISPLAY_FREQS,
    PERSONALIZATION_LABELS,
    AntiWindMode,
    AudioPromptMode,
    HeadsetState,
    SoundMode,
    WearState,
    encode_device_name,
    validate_profile_name,
)
from .transport import HeadsetManager
from .tray import TrayIndicator

APP_CSS = """
.status-strip {
  padding: 10px 16px;
  border-bottom: 1px solid @borders;
  background-color: @headerbar_bg_color;
}
.battery-pct {
  font-family: monospace;
  font-variant-numeric: tabular-nums;
  font-size: 20px;
  font-weight: 700;
}
.tabular-mono {
  font-family: monospace;
  font-variant-numeric: tabular-nums;
}
.eq-box {
  padding: 12px 10px;
}
.eq-db {
  font-family: monospace;
  font-variant-numeric: tabular-nums;
  font-size: 12px;
}
.eq-freq {
  font-size: 12px;
  opacity: 0.72;
}
.row-actions {
  padding: 8px 12px;
}
"""


def _disable_wheel_scroll(widget: Gtk.Widget) -> None:
    """Prevent scroll-wheel events over sliders from hijacking page scrolling."""
    controllers = widget.observe_controllers()
    to_remove = []
    for idx in range(controllers.get_n_items()):
        ctrl = controllers.get_item(idx)
        if isinstance(ctrl, Gtk.EventControllerScroll):
            to_remove.append(ctrl)
    for ctrl in to_remove:
        widget.remove_controller(ctrl)


class AccentumWindow(Adw.ApplicationWindow):
    def __init__(
        self,
        app: "AccentumApplication",
        manager: HeadsetManager,
        notifier: BatteryNotifier,
        config: AppConfig,
    ) -> None:
        super().__init__(application=app, title="ACCENTUM Plus")
        self.set_default_size(520, 680)
        self.set_size_request(400, 520)
        self.set_hide_on_close(True)

        self._app = app
        self._manager = manager
        self._notifier = notifier
        self._config = config
        self._profile_store = ProfileStore()
        self._profile_choices: List[Optional[SoundProfile]] = []
        self._profile_labels_cache: List[str] = []
        self._last_user_profile_name: Optional[str] = None
        self._session_base_profile_name: Optional[str] = None
        self._reset_target: Optional[SoundProfile] = None
        self._syncing = False
        self._debounce_ids: Dict[str, int] = {}
        self._current_toast: Optional[Adw.Toast] = None
        self._bypass_active = False
        self._bypass_prev_mode: Optional[SoundMode] = None

        self.connect("notify::is-active", lambda *_: None if self.is_active() else self._end_bypass())
        self.connect("hide", lambda *_: self._end_bypass())

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._toast_overlay.set_child(root)

        # Header bar with view switcher and refresh
        header = Adw.HeaderBar()
        self._stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher(stack=self._stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)

        self._refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh state")
        self._refresh_btn.connect("clicked", lambda *_: self._manager.refresh_async())
        header.pack_end(self._refresh_btn)
        root.append(header)

        # Offline / connecting banner
        self._banner = Adw.Banner(title="Headphones disconnected", button_label="Connect")
        self._banner.connect("button-clicked", lambda *_: self._manager.connect_async())
        root.append(self._banner)

        # Persistent compact battery + link strip
        strip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        strip.add_css_class("status-strip")
        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._bat_label = Gtk.Label(label="--%")
        self._bat_label.add_css_class("battery-pct")
        self._meta_label = Gtk.Label(label="Disconnected", xalign=0.0, hexpand=True)
        self._meta_label.add_css_class("dim-label")
        self._meta_label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        top_row.append(self._bat_label)
        top_row.append(self._meta_label)
        strip.append(top_row)

        self._bat_bar = Gtk.LevelBar(min_value=0.0, max_value=100.0, value=0.0)
        self._bat_bar.set_mode(Gtk.LevelBarMode.CONTINUOUS)
        strip.append(self._bat_bar)
        root.append(strip)

        # Main stack pages
        self._hw_groups: List[Gtk.Widget] = []
        self._build_sound_page()
        self._build_controls_page()
        self._build_device_page()

        self._stack.set_vexpand(True)
        root.append(self._stack)

        self.apply_state(self._manager.state, self._manager.connected)

    def _schedule_debounced(self, key: str, delay_ms: int, fn) -> None:
        old = self._debounce_ids.pop(key, None)
        if old is not None:
            GLib.source_remove(old)

        def fire() -> bool:
            self._debounce_ids.pop(key, None)
            fn()
            return False

        self._debounce_ids[key] = GLib.timeout_add(delay_ms, fire)

    def show_toast(self, text: str, timeout: int = 2) -> None:
        if hasattr(self._toast_overlay, "dismiss_all"):
            self._toast_overlay.dismiss_all()
        elif self._current_toast is not None:
            self._current_toast.dismiss()
        toast = Adw.Toast.new(text)
        toast.set_timeout(timeout)
        self._current_toast = toast
        self._toast_overlay.add_toast(toast)

    # --- Page 1: Sound ---

    def _build_sound_page(self) -> None:
        page = Adw.PreferencesPage()

        # Noise Control
        nc_group = Adw.PreferencesGroup(title="Noise Control")
        self._hw_groups.append(nc_group)

        mode_row = Adw.ActionRow(title="Mode")
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        mode_box.add_css_class("linked")
        mode_box.set_valign(Gtk.Align.CENTER)
        self._mode_buttons: Dict[str, Gtk.ToggleButton] = {}
        first_btn: Optional[Gtk.ToggleButton] = None
        for key, label in (
            ("anc", "ANC"),
            ("adaptive", "Adaptive"),
            ("transparency", "Transparency"),
            ("off", "Off"),
        ):
            btn = Gtk.ToggleButton(label=label)
            if first_btn is None:
                first_btn = btn
            else:
                btn.set_group(first_btn)
            btn.connect("toggled", self._on_mode_btn_toggled, key)
            mode_box.append(btn)
            self._mode_buttons[key] = btn
        mode_row.add_suffix(mode_box)
        nc_group.add(mode_row)

        self._level_row = Adw.ActionRow(title="ANC Strength")
        level_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        level_box.set_valign(Gtk.Align.CENTER)
        self._level_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self._level_scale.set_size_request(160, -1)
        self._level_scale.set_draw_value(False)
        self._level_scale.connect("value-changed", self._on_level_changed)
        _disable_wheel_scroll(self._level_scale)
        self._level_val_label = Gtk.Label(label="0%", width_chars=4, xalign=1.0)
        self._level_val_label.add_css_class("tabular-mono")
        level_box.append(self._level_scale)
        level_box.append(self._level_val_label)
        self._level_row.add_suffix(level_box)
        nc_group.add(self._level_row)

        self._wind_row = Adw.ComboRow(
            title="Anti-Wind",
            model=Gtk.StringList.new(["Off", "Max", "Auto"]),
        )
        self._wind_row.connect("notify::selected", self._on_wind_changed)
        nc_group.add(self._wind_row)

        self._th_pause_row = Adw.SwitchRow(
            title="Pause Audio on Transparency",
            subtitle="Automatically pause playback when switching to Transparency",
        )
        self._th_pause_row.connect("notify::active", self._on_th_pause_changed)
        nc_group.add(self._th_pause_row)
        page.add(nc_group)

        # Equalizer
        eq_group = Adw.PreferencesGroup(title="Equalizer")
        self._hw_groups.append(eq_group)

        self._sound_mode_row = Adw.ComboRow(
            title="Sound Mode",
            model=Gtk.StringList.new(["Off", "Equalizer", "Podcast", "Sound Personalization"]),
        )
        self._sound_mode_row.connect("notify::selected", self._on_sound_mode_changed)
        eq_group.add(self._sound_mode_row)

        self._bass_boost_row = Adw.SwitchRow(title="Bass Boost")
        self._bass_boost_row.connect("notify::active", self._on_bass_boost_changed)
        eq_group.add(self._bass_boost_row)

        self._profile_row = Adw.ComboRow(title="Sound Profile")
        self._profile_row.connect("notify::selected", self._on_profile_selected)
        eq_group.add(self._profile_row)

        profile_actions_row = Adw.ActionRow()
        profile_actions_row.set_activatable(False)
        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        actions_box.add_css_class("row-actions")
        self._save_as_btn = Gtk.Button(label="Save As")
        self._save_as_btn.connect("clicked", self._on_save_as_clicked)
        self._update_profile_btn = Gtk.Button(label="Update", sensitive=False)
        self._update_profile_btn.connect("clicked", self._on_update_profile_clicked)
        self._rename_profile_btn = Gtk.Button(label="Rename", sensitive=False)
        self._rename_profile_btn.connect("clicked", self._on_rename_profile_clicked)
        self._delete_profile_btn = Gtk.Button(label="Delete", sensitive=False)
        self._delete_profile_btn.add_css_class("destructive-action")
        self._delete_profile_btn.connect("clicked", self._on_delete_profile_clicked)
        for b in (self._save_as_btn, self._update_profile_btn, self._rename_profile_btn, self._delete_profile_btn):
            actions_box.append(b)
        profile_actions_row.set_child(actions_box)
        eq_group.add(profile_actions_row)

        self._eq_card_row = Adw.ActionRow()
        self._eq_card_row.set_activatable(False)
        sliders_grid = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, homogeneous=True)
        sliders_grid.add_css_class("eq-box")
        self._eq_scales: List[Gtk.Scale] = []
        self._eq_labels: List[Gtk.Label] = []
        for idx, freq in enumerate(EQ_DISPLAY_FREQS):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            val_lbl = Gtk.Label(label="0.0 dB")
            val_lbl.add_css_class("eq-db")
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, -6.0, 6.0, 0.5)
            scale.set_inverted(True)
            scale.set_draw_value(False)
            scale.set_size_request(-1, 140)
            scale.add_mark(0.0, Gtk.PositionType.RIGHT, None)
            scale.connect("value-changed", self._on_eq_band_changed, idx)
            _disable_wheel_scroll(scale)
            freq_lbl = Gtk.Label(label=freq)
            freq_lbl.add_css_class("eq-freq")
            col.append(val_lbl)
            col.append(scale)
            col.append(freq_lbl)
            sliders_grid.append(col)
            self._eq_scales.append(scale)
            self._eq_labels.append(val_lbl)
        self._eq_card_row.set_child(sliders_grid)
        eq_group.add(self._eq_card_row)

        self._eq_footer_row = Adw.ActionRow()
        self._eq_footer_row.set_activatable(False)
        footer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer_box.add_css_class("row-actions")
        self._eq_status_label = Gtk.Label(label="", xalign=0.0, hexpand=True)
        self._eq_status_label.add_css_class("dim-label")
        self._eq_status_label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        self._reset_btn = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER, sensitive=False)
        self._reset_btn.connect("clicked", self._on_reset_clicked)
        self._bypass_btn = Gtk.Button(label="Hold to Bypass", valign=Gtk.Align.CENTER)
        self._bypass_btn.set_size_request(126, -1)
        bypass_gesture = Gtk.GestureDrag.new()
        bypass_gesture.set_button(1)
        bypass_gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def on_bypass_begin(gesture: Gtk.GestureDrag, _x: float, _y: float) -> None:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._start_bypass()

        bypass_gesture.connect("drag-begin", on_bypass_begin)
        bypass_gesture.connect("drag-end", lambda *_: self._end_bypass())
        bypass_gesture.connect("cancel", lambda *_: self._end_bypass())
        self._bypass_btn.add_controller(bypass_gesture)
        footer_box.append(self._eq_status_label)
        footer_box.append(self._reset_btn)
        footer_box.append(self._bypass_btn)
        self._eq_footer_row.set_child(footer_box)
        eq_group.add(self._eq_footer_row)

        page.add(eq_group)

        io_group = Adw.PreferencesGroup(
            title="Import / Export",
            description="ACCENTUM Plus JSON, AutoEq, EqualizerAPO, or EasyEffects",
        )
        io_row = Adw.ActionRow()
        io_row.set_activatable(False)
        io_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        io_box.add_css_class("row-actions")
        import_btn = Gtk.Button(label="Import", hexpand=True)
        import_btn.connect("clicked", self._on_import_clicked)
        self._export_current_btn = Gtk.Button(label="Export Current", hexpand=True, sensitive=False)
        self._export_current_btn.connect("clicked", self._on_export_current_clicked)
        export_all_btn = Gtk.Button(label="Export All", hexpand=True)
        export_all_btn.connect("clicked", self._on_export_all_clicked)
        for b in (import_btn, self._export_current_btn, export_all_btn):
            io_box.append(b)
        io_row.set_child(io_box)
        io_group.add(io_row)
        page.add(io_group)

        self._stack.add_titled_with_icon(page, "sound", "Sound", "audio-volume-high-symbolic")

    # --- Page 2: Controls & Alerts ---

    def _build_controls_page(self) -> None:
        page = Adw.PreferencesPage()

        beh_group = Adw.PreferencesGroup(title="Headphone Controls")
        self._hw_groups.append(beh_group)

        self._on_head_row = Adw.SwitchRow(title="On-Head Detection")
        self._on_head_row.connect("notify::active", lambda r, _: self._set_bool("on_head", r.get_active()))
        beh_group.add(self._on_head_row)

        self._smart_pause_row = Adw.SwitchRow(
            title="Smart Pause",
            subtitle="Pause audio when removing headphones",
        )
        self._smart_pause_row.connect("notify::active", lambda r, _: self._set_bool("smart_pause", r.get_active()))
        beh_group.add(self._smart_pause_row)

        self._touch_row = Adw.SwitchRow(title="Touch Controls")
        self._touch_row.connect("notify::active", lambda r, _: self._set_bool("touch", r.get_active()))
        beh_group.add(self._touch_row)

        self._auto_answer_row = Adw.SwitchRow(title="Auto-Answer Calls")
        self._auto_answer_row.connect("notify::active", lambda r, _: self._set_bool("auto_answer", r.get_active()))
        beh_group.add(self._auto_answer_row)

        self._comfort_call_row = Adw.SwitchRow(
            title="Comfort Call",
            subtitle="Hear your surroundings naturally on voice calls",
        )
        self._comfort_call_row.connect("notify::active", lambda r, _: self._set_bool("comfort_call", r.get_active()))
        beh_group.add(self._comfort_call_row)

        self._sidetone_row = Adw.ComboRow(
            title="Sidetone (Call Transparency)",
            model=Gtk.StringList.new(["Off", "1", "2", "3", "4", "5"]),
        )
        self._sidetone_row.connect("notify::selected", self._on_sidetone_changed)
        beh_group.add(self._sidetone_row)

        self._prompts_row = Adw.ComboRow(
            title="Audio Prompts",
            model=Gtk.StringList.new(["Off", "Tones Only", "Tones & Voice"]),
        )
        self._prompts_row.connect("notify::selected", self._on_prompts_changed)
        beh_group.add(self._prompts_row)
        page.add(beh_group)

        power_group = Adw.PreferencesGroup(title="Power")
        self._hw_groups.append(power_group)

        self._auto_off_row = Adw.ComboRow(
            title="Auto Power-Off",
            model=Gtk.StringList.new([label for _, label in AUTO_POWER_OFF_OPTIONS]),
        )
        self._auto_off_row.connect("notify::selected", self._on_auto_off_changed)
        power_group.add(self._auto_off_row)

        self._bat_prot_row = Adw.SwitchRow(
            title="Battery Protection Mode",
            subtitle="Limit charging to 80% to extend battery lifespan",
        )
        self._bat_prot_row.connect("notify::active", lambda r, _: self._set_bool("bat_prot", r.get_active()))
        power_group.add(self._bat_prot_row)
        page.add(power_group)

        notif_group = Adw.PreferencesGroup(title="Desktop Battery Alerts")
        self._notif_enabled_row = Adw.SwitchRow(title="Low Battery Notifications")
        self._notif_enabled_row.set_active(self._config.notifications_enabled)
        self._notif_enabled_row.connect("notify::active", self._on_config_changed)
        notif_group.add(self._notif_enabled_row)

        self._low_thresh_row = Adw.SpinRow.new_with_range(5, 50, 5)
        self._low_thresh_row.set_title("Low Battery Threshold (%)")
        self._low_thresh_row.set_value(self._config.low_battery_threshold)
        self._low_thresh_row.connect("notify::value", self._on_config_changed)
        notif_group.add(self._low_thresh_row)

        self._crit_thresh_row = Adw.SpinRow.new_with_range(5, 30, 5)
        self._crit_thresh_row.set_title("Critical Battery Threshold (%)")
        self._crit_thresh_row.set_value(self._config.critical_battery_threshold)
        self._crit_thresh_row.connect("notify::value", self._on_config_changed)
        notif_group.add(self._crit_thresh_row)

        self._full_charge_row = Adw.SwitchRow(title="Notify When Charged")
        self._full_charge_row.set_active(self._config.notify_full_charge)
        self._full_charge_row.connect("notify::active", self._on_config_changed)
        notif_group.add(self._full_charge_row)

        self._conn_notif_row = Adw.SwitchRow(title="Notify on Connect / Disconnect")
        self._conn_notif_row.set_active(self._config.notify_connection)
        self._conn_notif_row.connect("notify::active", self._on_config_changed)
        notif_group.add(self._conn_notif_row)

        test_row = Adw.ActionRow(title="Test Desktop Notification")
        test_btn = Gtk.Button(label="Send Test", valign=Gtk.Align.CENTER)
        test_btn.connect("clicked", self._on_test_notif)
        test_row.add_suffix(test_btn)
        notif_group.add(test_row)
        page.add(notif_group)
        self._sync_notification_sensitivity()

        self._stack.add_titled_with_icon(page, "controls", "Controls", "preferences-system-symbolic")

    # --- Page 3: Device ---

    def _build_device_page(self) -> None:
        page = Adw.PreferencesPage()

        link_group = Adw.PreferencesGroup(title="Audio Link")
        self._hw_groups.append(link_group)

        self._hires_row = Adw.SwitchRow(
            title="High-Resolution Audio",
            subtitle="Prefer higher-bitrate Bluetooth codecs over compatibility",
        )
        self._hires_row.connect("notify::active", self._on_hires_changed)
        link_group.add(self._hires_row)

        self._codec_row = Adw.ActionRow(title="Active Codec")
        self._codec_val = Gtk.Label(label="-", valign=Gtk.Align.CENTER)
        self._codec_val.add_css_class("dim-label")
        self._codec_row.add_suffix(self._codec_val)
        link_group.add(self._codec_row)

        self._pers_row = Adw.ActionRow(title="Sound Personalization")
        self._pers_val = Gtk.Label(label="-", valign=Gtk.Align.CENTER)
        self._pers_val.add_css_class("dim-label")
        self._pers_row.add_suffix(self._pers_val)
        link_group.add(self._pers_row)
        page.add(link_group)

        self._paired_group = Adw.PreferencesGroup(title="Paired Devices")
        self._hw_groups.append(self._paired_group)
        self._paired_rows: List[Gtk.Widget] = []
        page.add(self._paired_group)

        info_group = Adw.PreferencesGroup(title="Headphone Info")
        self._hw_groups.append(info_group)

        self._name_row = Adw.EntryRow(title="Bluetooth Name", show_apply_button=True)
        self._name_row.connect("apply", self._on_rename_applied)
        info_group.add(self._name_row)

        self._info_labels: Dict[str, Gtk.Label] = {}
        for key, label in (
            ("model", "Model"),
            ("firmware", "Firmware"),
            ("serial", "Serial Number"),
            ("mac", "Address"),
        ):
            row = Adw.ActionRow(title=label)
            val = Gtk.Label(label="-", valign=Gtk.Align.CENTER, selectable=True)
            val.add_css_class("tabular-mono")
            val.add_css_class("dim-label")
            row.add_suffix(val)
            info_group.add(row)
            self._info_labels[key] = val
        page.add(info_group)

        self._stack.add_titled_with_icon(page, "device", "Device", "audio-headphones-symbolic")

    # --- State application ---

    def apply_state(self, st: HeadsetState, connected: bool) -> None:
        self._syncing = True
        try:
            self._banner.set_revealed(not connected)
            if not connected:
                self._banner.set_title(self._manager.last_error or "Headphones disconnected")
            for grp in self._hw_groups:
                grp.set_sensitive(connected)
            self._export_current_btn.set_sensitive(connected)
            if not connected and self._bypass_active:
                self._bypass_active = False
                self._bypass_prev_mode = None
                self._bypass_btn.set_label("Hold to Bypass")
                self._bypass_btn.remove_css_class("suggested-action")
                self._eq_card_row.set_opacity(1.0)

            if connected and st.battery_percent is not None:
                self._bat_label.set_label(f"{st.battery_percent}%")
                self._bat_bar.set_value(float(st.battery_percent))
            else:
                self._bat_label.set_label("--%")
                self._bat_bar.set_value(0.0)

            meta_parts: List[str] = []
            if not connected:
                meta_parts.append("Connecting..." if self._manager.connecting else "Disconnected")
            else:
                meta_parts.append(st.charging_state.label)
                if st.wear_state != WearState.UNKNOWN:
                    meta_parts.append(st.wear_state.label)
                if st.codec_id != 255:
                    codec_str = st.codec_name
                    if st.sample_rate_hz:
                        codec_str += f" ({st.sample_rate_hz / 1000:.1f} kHz)"
                    meta_parts.append(codec_str)
            self._meta_label.set_label(" · ".join(meta_parts))

            mode = st.noise_control_mode
            if mode in self._mode_buttons:
                self._mode_buttons[mode].set_active(True)

            if mode == "anc":
                self._level_row.set_title("ANC Strength")
                self._level_row.set_subtitle("100% = max ANC, 0% = transparency blend")
                self._level_row.set_sensitive(True)
                self._level_scale.set_value(st.anc_strength)
                self._level_val_label.set_label(f"{st.anc_strength}%")
            elif mode == "adaptive":
                self._level_row.set_title("ANC Strength")
                self._level_row.set_subtitle("Controlled automatically in Adaptive ANC")
                self._level_row.set_sensitive(False)
                self._level_scale.set_value(st.anc_strength)
                self._level_val_label.set_label(f"{st.anc_strength}%")
            elif mode == "transparency":
                self._level_row.set_title("Transparency Level")
                self._level_row.set_subtitle("Full transparency active; switch to ANC to blend")
                self._level_row.set_sensitive(False)
                self._level_scale.set_value(st.transparency_level)
                self._level_val_label.set_label(f"{st.transparency_level}%")
            else:
                self._level_row.set_title("ANC Strength")
                self._level_row.set_subtitle("Noise control is turned off")
                self._level_row.set_sensitive(False)
                self._level_scale.set_value(st.anc_strength)
                self._level_val_label.set_label(f"{st.anc_strength}%")

            self._wind_row.set_selected(int(st.anc_anti_wind))
            if mode in ("anc", "adaptive"):
                self._wind_row.set_sensitive(True)
                self._wind_row.set_subtitle("")
            elif mode == "transparency":
                self._wind_row.set_sensitive(False)
                self._wind_row.set_subtitle("Not active in Transparency mode")
            else:
                self._wind_row.set_sensitive(False)
                self._wind_row.set_subtitle("Requires ANC to be enabled")

            self._th_pause_row.set_active(st.pause_on_transparency)

            display_mode = (
                self._bypass_prev_mode
                if (self._bypass_active and self._bypass_prev_mode is not None)
                else st.sound_mode
            )
            self._sound_mode_row.set_selected(int(display_mode))
            if st.high_res_audio:
                self._sound_mode_row.set_subtitle("Podcast and Sound Personalization require Standard Audio")
            elif st.personalization_state != 2:
                self._sound_mode_row.set_subtitle("Sound Personalization is not calibrated on these headphones")
            else:
                self._sound_mode_row.set_subtitle("")

            in_eq_mode = display_mode == SoundMode.EQUALIZER
            self._bass_boost_row.set_active(st.bass_boost)
            self._bass_boost_row.set_sensitive(in_eq_mode)
            self._bass_boost_row.set_subtitle("" if in_eq_mode else "Available in Equalizer mode")
            self._eq_card_row.set_sensitive(in_eq_mode)
            self._profile_row.set_subtitle(
                "" if in_eq_mode else "Selecting a profile switches to Equalizer mode"
            )
            if display_mode == SoundMode.OFF:
                self._bypass_btn.set_sensitive(False)
                self._bypass_btn.set_tooltip_text("No audio filters active")
            else:
                self._bypass_btn.set_sensitive(True)
                self._bypass_btn.set_tooltip_text(
                    "Hold to temporarily bypass EQ, Bass Boost, and Sound Personalization"
                )
            for idx, scale in enumerate(self._eq_scales):
                gain = st.eq_gains_db[idx] if idx < len(st.eq_gains_db) else 0.0
                scale.set_range(st.eq_min_db, st.eq_max_db)
                scale.set_value(gain)
                self._eq_labels[idx].set_label(f"{gain:+.1f} dB")
            self._sync_profile_row(st, display_mode)

            self._on_head_row.set_active(st.on_head_detection)
            self._smart_pause_row.set_active(st.smart_pause)
            self._smart_pause_row.set_sensitive(st.on_head_detection)
            self._smart_pause_row.set_subtitle(
                "Pause audio when removing headphones"
                if st.on_head_detection
                else "Requires On-Head Detection"
            )
            self._touch_row.set_active(st.touch_controls)
            self._auto_answer_row.set_active(st.auto_answer)
            self._auto_answer_row.set_sensitive(st.on_head_detection)
            self._auto_answer_row.set_subtitle(
                "" if st.on_head_detection else "Requires On-Head Detection"
            )
            self._comfort_call_row.set_active(st.comfort_call)
            self._sidetone_row.set_selected(max(0, min(5, st.sidetone)))
            self._prompts_row.set_selected(int(st.audio_prompt_mode))

            auto_idx = next(
                (i for i, (sec, _) in enumerate(AUTO_POWER_OFF_OPTIONS) if sec == st.auto_power_off_seconds),
                1,
            )
            self._auto_off_row.set_selected(auto_idx)
            self._bat_prot_row.set_active(st.battery_protection)

            self._hires_row.set_active(st.high_res_audio)
            if st.sound_mode in (SoundMode.PODCAST, SoundMode.PERSONALIZATION):
                self._hires_row.set_subtitle("Enabling switches Sound Mode to Equalizer")
            else:
                self._hires_row.set_subtitle("Prefer higher-bitrate Bluetooth codecs over compatibility")
            codec_desc = st.codec_name
            if st.sample_rate_hz:
                codec_desc += f" · {st.sample_rate_hz / 1000:.1f} kHz"
            self._codec_val.set_label(codec_desc)
            self._pers_val.set_label(PERSONALIZATION_LABELS.get(st.personalization_state, str(st.personalization_state)))

            if not self._name_row.has_focus():
                self._name_row.set_text(st.local_name or "ACCENTUM Plus")
            self._info_labels["model"].set_label(st.model_id or "-")
            self._info_labels["firmware"].set_label(st.firmware or "-")
            self._info_labels["serial"].set_label(st.serial or "-")
            self._info_labels["mac"].set_label(st.mac or "-")

            self._rebuild_paired_devices(st, connected)
        finally:
            self._syncing = False

    def _rebuild_paired_devices(self, st: HeadsetState, connected: bool) -> None:
        for row in self._paired_rows:
            self._paired_group.remove(row)
        self._paired_rows.clear()
        if not connected:
            self._paired_group.set_description("")
        else:
            active_count = sum(1 for d in st.paired_devices if d.connected)
            self._paired_group.set_description(f"{active_count} of {st.max_connections} connections active")
        if not st.paired_devices:
            empty = Adw.ActionRow(title="No paired devices reported")
            empty.set_sensitive(False)
            self._paired_group.add(empty)
            self._paired_rows.append(empty)
            return
        for dev in st.paired_devices:
            subtitle = "Connected (This PC)" if dev.is_this_host and dev.connected else (
                "Connected" if dev.connected else "Disconnected"
            )
            row = Adw.ActionRow(title=dev.name, subtitle=subtitle)
            if not dev.connected:
                btn = Gtk.Button(label="Connect", valign=Gtk.Align.CENTER)
                btn.connect("clicked", lambda *_, idx=dev.index: self._manager.run_action(
                    lambda s, _st: s.connect_paired_device(idx)
                ))
                row.add_suffix(btn)
            self._paired_group.add(row)
            self._paired_rows.append(row)

    # --- Handlers ---

    def _on_mode_btn_toggled(self, btn: Gtk.ToggleButton, mode: str) -> None:
        if self._syncing or not btn.get_active():
            return
        self._manager.run_action(lambda s, st: s.set_noise_control_mode(mode, st))

    def _on_level_changed(self, scale: Gtk.Scale) -> None:
        val = int(round(scale.get_value()))
        self._level_val_label.set_label(f"{val}%")
        if self._syncing:
            return
        mode = self._manager.state.noise_control_mode

        def commit() -> None:
            if mode == "transparency":
                self._manager.run_action(lambda s, st: (s.set_transparency_level(val), setattr(st, "transparency_level", val)))
            else:
                raw = 100 - val
                self._manager.run_action(lambda s, st: (s.set_anc_level(raw), setattr(st, "anc_level", raw)))

        self._schedule_debounced("nc_level", 150, commit)

    def _on_wind_changed(self, row: Adw.ComboRow, _) -> None:
        if self._syncing:
            return
        mode = AntiWindMode(row.get_selected())
        self._manager.run_action(lambda s, st: s.set_anti_wind(mode, st))

    def _on_th_pause_changed(self, row: Adw.SwitchRow, _) -> None:
        if self._syncing:
            return
        val = row.get_active()
        self._manager.run_action(lambda s, st: (s.set_transparency_pause(val), setattr(st, "pause_on_transparency", val)))

    def _on_sound_mode_changed(self, row: Adw.ComboRow, _) -> None:
        if self._syncing:
            return
        mode = SoundMode(row.get_selected())
        st = self._manager.state
        if mode == SoundMode.PERSONALIZATION and st.personalization_state != 2:
            self._syncing = True
            try:
                row.set_selected(int(st.sound_mode))
            finally:
                self._syncing = False
            self.show_toast("Sound Personalization is not calibrated on these headphones.")
            return
        if mode in (SoundMode.PODCAST, SoundMode.PERSONALIZATION) and st.high_res_audio:
            self._syncing = True
            try:
                row.set_selected(int(st.sound_mode))
            finally:
                self._syncing = False
            dlg = Adw.AlertDialog(
                heading="Disable High-Resolution Audio?",
                body=f"{mode.label} cannot be used while High-Resolution Audio (96 kHz) is enabled. Switch to Standard Audio and enable {mode.label}?",
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("switch", "Disable High-Res & Switch")
            dlg.set_response_appearance("switch", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("switch")
            dlg.set_close_response("cancel")

            def on_resp(_dlg, response: str) -> None:
                if response == "switch":
                    self._manager.run_action(lambda s, cur: s.set_sound_mode_with_hires_off(mode, cur))

            dlg.connect("response", on_resp)
            dlg.present(self)
            return
        self._manager.run_action(lambda s, cur: (s.set_sound_mode(mode, cur), setattr(cur, "sound_mode", mode)))

    def _on_bass_boost_changed(self, row: Adw.SwitchRow, _) -> None:
        if self._syncing:
            return
        val = row.get_active()
        self._manager.run_action(lambda s, st: (s.set_bass_boost(val), setattr(st, "bass_boost", val)))

    def _start_bypass(self) -> None:
        if not self._manager.connected or self._bypass_active:
            return
        prev = self._manager.state.sound_mode
        if prev == SoundMode.OFF:
            return
        self._bypass_active = True
        self._bypass_prev_mode = prev
        self._bypass_btn.set_label("Bypassing...")
        self._bypass_btn.add_css_class("suggested-action")
        self._eq_card_row.set_opacity(0.45)
        self._manager.run_action(
            lambda s, st: (s.set_sound_mode(SoundMode.OFF, st), setattr(st, "sound_mode", SoundMode.OFF))
        )

    def _end_bypass(self) -> None:
        if not self._bypass_active:
            return
        prev = self._bypass_prev_mode
        self._bypass_active = False
        self._bypass_prev_mode = None
        self._bypass_btn.set_label("Hold to Bypass")
        self._bypass_btn.remove_css_class("suggested-action")
        self._eq_card_row.set_opacity(1.0)
        if prev is not None and self._manager.connected:
            self._manager.run_action(
                lambda s, st: (s.set_sound_mode(prev, st), setattr(st, "sound_mode", prev))
            )

    def _sync_profile_row(self, st: HeadsetState, active_mode: Optional[SoundMode] = None) -> None:
        mode = active_mode if active_mode is not None else st.sound_mode
        profiles = self._profile_store.all_profiles()
        choices: List[Optional[SoundProfile]] = [None, *profiles]
        labels = ["Custom (unsaved)"] + [
            p.name if p.builtin else f"{p.name} (Saved)" for p in profiles
        ]
        if labels != self._profile_labels_cache:
            self._profile_choices = choices
            self._profile_labels_cache = labels
            self._profile_row.set_model(Gtk.StringList.new(labels))
        else:
            self._profile_choices = choices

        matched = (
            self._profile_store.find_matching(st.eq_gains_db, st.bass_boost)
            if mode == SoundMode.EQUALIZER
            else None
        )
        if matched is not None:
            idx = next((i for i, p in enumerate(choices) if p is not None and p.name == matched.name), 0)
            self._profile_row.set_selected(idx)
            self._session_base_profile_name = matched.name
            if not matched.builtin:
                self._last_user_profile_name = matched.name
            else:
                self._last_user_profile_name = None
        else:
            self._profile_row.set_selected(0)

        active_user = (
            matched
            if (matched is not None and not matched.builtin)
            else (self._profile_store.find(self._last_user_profile_name) if self._last_user_profile_name else None)
        )
        if active_user is not None and active_user.builtin:
            active_user = None
        can_manage = active_user is not None
        in_eq_mode = mode == SoundMode.EQUALIZER
        self._save_as_btn.set_sensitive(in_eq_mode)
        self._rename_profile_btn.set_sensitive(can_manage)
        self._delete_profile_btn.set_sensitive(can_manage)
        self._update_profile_btn.set_sensitive(
            in_eq_mode and active_user is not None and not active_user.matches(st.eq_gains_db, st.bass_boost)
        )

        target = (
            resolve_reset_target(
                self._profile_store,
                st.eq_gains_db,
                st.bass_boost,
                self._session_base_profile_name,
            )
            if in_eq_mode
            else None
        )
        self._reset_target = target
        self._reset_btn.set_sensitive(target is not None)
        self._reset_btn.set_tooltip_text(
            f"Reset to {target.name}" if target is not None else "No unsaved EQ changes"
        )
        if mode == SoundMode.OFF:
            self._eq_status_label.set_label("No audio filters active")
        elif not in_eq_mode:
            self._eq_status_label.set_label(f"{mode.label} active")
        elif (
            target is not None
            and self._session_base_profile_name
            and target.name.lower() == self._session_base_profile_name.lower()
        ):
            self._eq_status_label.set_label(f"Modified from {target.name}")
        elif target is not None:
            self._eq_status_label.set_label("Unsaved custom curve")
        else:
            self._eq_status_label.set_label("")

    def _on_reset_clicked(self, _btn: Gtk.Button) -> None:
        st = self._manager.state
        target = resolve_reset_target(
            self._profile_store,
            st.eq_gains_db,
            st.bass_boost,
            self._session_base_profile_name,
        )
        if target is None:
            return
        self._session_base_profile_name = target.name
        self._last_user_profile_name = None if target.builtin else target.name
        gains = list(target.gains_db)
        bass = target.bass_boost
        self._manager.run_action(
            lambda s, cur: s.apply_profile(gains, bass, cur, SoundMode.EQUALIZER),
            on_done=lambda: self.show_toast(f"Reset to '{target.name}'."),
        )

    def _on_profile_selected(self, row: Adw.ComboRow, _) -> None:
        if self._syncing:
            return
        idx = row.get_selected()
        if idx <= 0 or idx >= len(self._profile_choices):
            return
        profile = self._profile_choices[idx]
        if profile is None:
            return
        self._session_base_profile_name = profile.name
        self._last_user_profile_name = None if profile.builtin else profile.name
        gains = list(profile.gains_db)
        bass = profile.bass_boost
        self._manager.run_action(
            lambda s, st: s.apply_profile(gains, bass, st, SoundMode.EQUALIZER),
            on_done=lambda: self.show_toast(f"Applied profile '{profile.name}'."),
        )

    def _prompt_profile_name(
        self,
        title: str,
        action_label: str,
        initial_text: str,
        on_confirm,
        exclude_name: Optional[str] = None,
    ) -> None:
        dlg = Adw.AlertDialog(heading=title)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("save", action_label)
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")
        dlg.set_close_response("cancel")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        entry = Gtk.Entry(text=initial_text, placeholder_text="Profile name")
        entry.set_activates_default(True)
        err_lbl = Gtk.Label(xalign=0.0)
        err_lbl.add_css_class("error")
        err_lbl.set_visible(False)
        box.append(entry)
        box.append(err_lbl)
        dlg.set_extra_child(box)

        def validate_live(*_) -> None:
            raw = entry.get_text()
            try:
                cleaned = validate_profile_name(raw)
                existing = self._profile_store.find(cleaned)
                if existing is not None and existing.builtin:
                    raise ValueError(f"'{cleaned}' is a built-in profile name")
                if exclude_name is not None and existing is not None and existing.name.lower() != exclude_name.lower():
                    raise ValueError(f"Profile '{cleaned}' already exists")
            except ValueError as exc:
                dlg.set_response_enabled("save", False)
                err_lbl.set_label(str(exc))
                err_lbl.set_visible(bool(raw.strip()))
                return
            dlg.set_response_enabled("save", True)
            err_lbl.set_visible(False)

        entry.connect("changed", validate_live)
        validate_live()

        def on_resp(_dlg, response: str) -> None:
            if response != "save":
                return
            try:
                cleaned = validate_profile_name(entry.get_text())
                on_confirm(cleaned)
            except Exception as exc:
                self.show_toast(str(exc))

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _on_save_as_clicked(self, _btn: Gtk.Button) -> None:
        def do_save(name: str) -> None:
            st = self._manager.state
            saved = self._profile_store.save(name, st.eq_gains_db, st.bass_boost)
            self._session_base_profile_name = saved.name
            self._last_user_profile_name = saved.name
            self.apply_state(st, self._manager.connected)
            self.show_toast(f"Saved profile '{saved.name}'.")

        self._prompt_profile_name("Save Sound Profile", "Save", "", do_save)

    def _on_update_profile_clicked(self, _btn: Gtk.Button) -> None:
        target = self._last_user_profile_name
        if not target:
            return
        st = self._manager.state
        try:
            saved = self._profile_store.save(target, st.eq_gains_db, st.bass_boost)
            self._session_base_profile_name = saved.name
            self.apply_state(st, self._manager.connected)
            self.show_toast(f"Updated '{saved.name}'.")
        except Exception as exc:
            self.show_toast(str(exc))

    def _on_rename_profile_clicked(self, _btn: Gtk.Button) -> None:
        target = self._last_user_profile_name
        if not target:
            return

        def do_rename(new_name: str) -> None:
            renamed = self._profile_store.rename(target, new_name)
            self._session_base_profile_name = renamed.name
            self._last_user_profile_name = renamed.name
            self.apply_state(self._manager.state, self._manager.connected)
            self.show_toast(f"Renamed to '{renamed.name}'.")

        self._prompt_profile_name(
            f"Rename '{target}'",
            "Rename",
            target,
            do_rename,
            exclude_name=target,
        )

    def _on_delete_profile_clicked(self, _btn: Gtk.Button) -> None:
        target = self._last_user_profile_name
        if not target:
            return
        try:
            if self._profile_store.delete(target):
                if (
                    self._session_base_profile_name
                    and self._session_base_profile_name.lower() == target.lower()
                ):
                    self._session_base_profile_name = None
                self._last_user_profile_name = None
                self.apply_state(self._manager.state, self._manager.connected)
                self.show_toast(f"Deleted '{target}'.")
        except Exception as exc:
            self.show_toast(str(exc))

    def _on_import_clicked(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title="Import EQ or Sound Profile")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        eq_filter = Gtk.FileFilter()
        eq_filter.set_name("EQ & Profile Files (*.json, *.txt, *.csv)")
        for pat in ("*.json", "*.txt", "*.csv"):
            eq_filter.add_pattern(pat)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("All Files")
        all_filter.add_pattern("*")
        filters.append(eq_filter)
        filters.append(all_filter)
        dialog.set_filters(filters)

        def on_opened(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gfile = dlg.open_finish(res)
            except GLib.Error:
                return
            path_str = gfile.get_path()
            if not path_str:
                self.show_toast("Selected file has no local path.")
                return
            try:
                result = import_eq_file(Path(path_str))
            except Exception as exc:
                self.show_toast(f"Import failed: {exc}")
                return
            self._handle_import_result(result)

        dialog.open(self, None, on_opened)

    def _handle_import_result(self, result: ImportResult) -> None:
        if not result.fitted and len(result.profiles) > 1:
            saved_count = 0
            skipped = 0
            for prof in result.profiles:
                try:
                    self._profile_store.save(prof.name, prof.gains_db, prof.bass_boost)
                    saved_count += 1
                except ValueError:
                    skipped += 1
            self.apply_state(self._manager.state, self._manager.connected)
            msg = f"Imported {saved_count} profile(s)."
            if skipped:
                msg += f" Skipped {skipped} built-in collision(s)."
            self.show_toast(msg)
            return

        prof = result.profiles[0]
        bands_summary = "  ".join(f"{f} {g:+.1f}" for f, g in zip(EQ_DISPLAY_FREQS, prof.gains_db))
        detail = f"{result.source_format}\n{bands_summary} dB"
        if result.fitted and result.wrms_db is not None:
            detail += f"\n5-band fit error: {result.wrms_db:.2f} dB WRMS"

        dlg = Adw.AlertDialog(heading="Import Sound Profile", body=detail)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("save", "Save")
        if self._manager.connected:
            dlg.add_response("apply", "Save & Apply")
            dlg.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("apply")
        else:
            dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("save")
        dlg.set_close_response("cancel")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        entry = Gtk.Entry(text=prof.name, placeholder_text="Profile name")
        entry.set_activates_default(True)
        err_lbl = Gtk.Label(xalign=0.0)
        err_lbl.add_css_class("error")
        err_lbl.set_visible(False)
        box.append(entry)
        box.append(err_lbl)
        dlg.set_extra_child(box)

        def validate_live(*_) -> None:
            raw = entry.get_text()
            try:
                cleaned = validate_profile_name(raw)
                existing = self._profile_store.find(cleaned)
                if existing is not None and existing.builtin:
                    raise ValueError(f"'{cleaned}' is a built-in profile name")
            except ValueError as exc:
                dlg.set_response_enabled("save", False)
                if self._manager.connected:
                    dlg.set_response_enabled("apply", False)
                err_lbl.set_label(str(exc))
                err_lbl.set_visible(bool(raw.strip()))
                return
            dlg.set_response_enabled("save", True)
            if self._manager.connected:
                dlg.set_response_enabled("apply", True)
            err_lbl.set_visible(False)

        entry.connect("changed", validate_live)
        validate_live()

        def on_resp(_dlg, response: str) -> None:
            if response not in ("save", "apply"):
                return
            try:
                cleaned = validate_profile_name(entry.get_text())
                saved = self._profile_store.save(cleaned, prof.gains_db, prof.bass_boost)
            except Exception as exc:
                self.show_toast(str(exc))
                return
            self._last_user_profile_name = saved.name
            self.apply_state(self._manager.state, self._manager.connected)
            if response == "apply" and self._manager.connected:
                self._session_base_profile_name = saved.name
                gains = list(saved.gains_db)
                bass = saved.bass_boost
                self._manager.run_action(
                    lambda s, st: s.apply_profile(gains, bass, st, SoundMode.EQUALIZER),
                    on_done=lambda: self.show_toast(f"Imported and applied '{saved.name}'."),
                )
            else:
                self.show_toast(f"Imported profile '{saved.name}'.")

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _on_export_current_clicked(self, _btn: Gtk.Button) -> None:
        st = self._manager.state
        matched = self._profile_store.find_matching(st.eq_gains_db, st.bass_boost)
        name = matched.name if matched is not None else "ACCENTUM Plus EQ"
        profile = SoundProfile(
            name=name,
            gains_db=tuple(round(float(g), 1) for g in st.eq_gains_db),
            bass_boost=bool(st.bass_boost),
        )
        self._prompt_export_file("Export Current EQ", "accentum-plus-eq.json", [profile])

    def _on_export_all_clicked(self, _btn: Gtk.Button) -> None:
        users = self._profile_store.user_profiles()
        if not users:
            self.show_toast("No saved user profiles to export.")
            return
        self._prompt_export_file("Export Sound Profiles", "accentum-plus-profiles.json", users)

    def _prompt_export_file(
        self, title: str, initial_name: str, profiles: List[SoundProfile]
    ) -> None:
        dialog = Gtk.FileDialog(title=title, initial_name=initial_name)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        json_filter = Gtk.FileFilter()
        json_filter.set_name("ACCENTUM Plus JSON (*.json)")
        json_filter.add_pattern("*.json")
        filters.append(json_filter)
        dialog.set_filters(filters)

        def on_saved(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gfile = dlg.save_finish(res)
            except GLib.Error:
                return
            path_str = gfile.get_path()
            if not path_str:
                return
            try:
                export_profiles_json(Path(path_str), profiles)
                self.show_toast(f"Exported {len(profiles)} profile(s).")
            except Exception as exc:
                self.show_toast(f"Export failed: {exc}")

        dialog.save(self, None, on_saved)

    def _on_eq_band_changed(self, scale: Gtk.Scale, band: int) -> None:
        gain = round(scale.get_value() * 2.0) / 2.0
        self._eq_labels[band].set_label(f"{gain:+.1f} dB")
        if self._syncing:
            return
        self._schedule_debounced(
            f"eq_{band}",
            150,
            lambda: self._manager.run_action(lambda s, st: s.set_eq_band(band, gain, st)),
        )

    def _set_bool(self, setting: str, val: bool) -> None:
        if self._syncing:
            return
        mapping = {
            "on_head": lambda s, st: (s.set_on_head_detection(val), setattr(st, "on_head_detection", val)),
            "smart_pause": lambda s, st: (s.set_smart_pause(val), setattr(st, "smart_pause", val)),
            "touch": lambda s, st: (s.set_touch_controls(val), setattr(st, "touch_controls", val)),
            "auto_answer": lambda s, st: (s.set_auto_answer(val), setattr(st, "auto_answer", val)),
            "comfort_call": lambda s, st: (s.set_comfort_call(val), setattr(st, "comfort_call", val)),
            "bat_prot": lambda s, st: (s.set_battery_protection(val), setattr(st, "battery_protection", val)),
            "hires": lambda s, st: (s.set_high_res_audio(val), setattr(st, "high_res_audio", val)),
        }
        self._manager.run_action(mapping[setting])

    def _on_sidetone_changed(self, row: Adw.ComboRow, _) -> None:
        if self._syncing:
            return
        val = row.get_selected()
        self._manager.run_action(lambda s, st: (s.set_sidetone(val), setattr(st, "sidetone", val)))

    def _on_prompts_changed(self, row: Adw.ComboRow, _) -> None:
        if self._syncing:
            return
        mode = AudioPromptMode(row.get_selected())
        self._manager.run_action(lambda s, st: (s.set_prompt_mode(mode), setattr(st, "audio_prompt_mode", mode)))

    def _on_auto_off_changed(self, row: Adw.ComboRow, _) -> None:
        if self._syncing:
            return
        sec = AUTO_POWER_OFF_OPTIONS[row.get_selected()][0]
        self._manager.run_action(lambda s, st: (s.set_auto_power_off(sec), setattr(st, "auto_power_off_seconds", sec)))

    def _on_rename_applied(self, row: Adw.EntryRow) -> None:
        raw = row.get_text()
        try:
            encode_device_name(raw)
        except ValueError as exc:
            self.show_toast(str(exc))
            return
        cleaned = raw.strip()
        self._manager.run_action(
            lambda s, st: (s.rename_device(cleaned), setattr(st, "local_name", cleaned)),
            on_done=lambda: self.show_toast("Bluetooth name updated."),
        )

    def _on_hires_changed(self, row: Adw.SwitchRow, _) -> None:
        if self._syncing:
            return
        want = row.get_active()
        st = self._manager.state
        if want and st.sound_mode in (SoundMode.PODCAST, SoundMode.PERSONALIZATION):
            self._syncing = True
            try:
                row.set_active(False)
            finally:
                self._syncing = False
            dlg = Adw.AlertDialog(
                heading="Switch to Equalizer for High-Resolution Audio?",
                body=f"High-Resolution Audio (96 kHz) cannot be used with {st.sound_mode.label}. Switch Sound Mode to Equalizer and enable High-Res Audio?",
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("switch", "Switch & Enable")
            dlg.set_response_appearance("switch", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("switch")
            dlg.set_close_response("cancel")

            def on_resp(_dlg, response: str) -> None:
                if response == "switch":
                    self._manager.run_action(lambda s, cur: s.set_high_res_with_eq_fallback(cur))

            dlg.connect("response", on_resp)
            dlg.present(self)
            return
        self._set_bool("hires", want)

    def _on_config_changed(self, *_) -> None:
        if self._syncing:
            return
        low = int(self._low_thresh_row.get_value())
        crit = int(self._crit_thresh_row.get_value())
        if crit > low:
            crit = low
            self._syncing = True
            try:
                self._crit_thresh_row.set_value(crit)
            finally:
                self._syncing = False
        new_cfg = AppConfig(
            device_mac=self._config.device_mac,
            notifications_enabled=self._notif_enabled_row.get_active(),
            low_battery_threshold=low,
            critical_battery_threshold=crit,
            notify_full_charge=self._full_charge_row.get_active(),
            notify_connection=self._conn_notif_row.get_active(),
        )
        self._config = save_config(new_cfg)
        self._sync_notification_sensitivity()
        self._app.update_config(self._config)

    def _sync_notification_sensitivity(self) -> None:
        enabled = self._notif_enabled_row.get_active()
        for row in (
            self._low_thresh_row,
            self._crit_thresh_row,
            self._full_charge_row,
            self._conn_notif_row,
        ):
            row.set_sensitive(enabled)

    def _on_test_notif(self, _btn: Gtk.Button) -> None:
        try:
            self._notifier.send_test(self._manager.state.battery_percent)
        except Exception as exc:
            self.show_toast(f"Notification failed: {exc}")


class AccentumApplication(Adw.Application):
    def __init__(self, start_minimized: bool = False) -> None:
        super().__init__(
            application_id="com.local.AccentumPlus",
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self._start_minimized = start_minimized
        self._config = load_config()
        self._notifier = BatteryNotifier()
        self._manager: Optional[HeadsetManager] = None
        self._tray: Optional[TrayIndicator] = None
        self._window: Optional[AccentumWindow] = None
        self._was_connected = False

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)

        provider = Gtk.CssProvider()
        provider.load_from_string(APP_CSS)
        display = self.get_active_window().get_display() if self.get_active_window() else None
        if display is None:
            from gi.repository import Gdk

            display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            local_icons = Path(__file__).resolve().parent.parent / "assets" / "icons"
            if local_icons.is_dir():
                Gtk.IconTheme.get_for_display(display).add_search_path(str(local_icons))

        Gtk.Window.set_default_icon_name("accentum-plus")

        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit_app())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

        self.hold()

        self._manager = HeadsetManager(preferred_mac=self._config.device_mac)
        self._manager.add_state_listener(self._on_state_updated)
        self._manager.add_error_listener(self._on_error)

        self._tray = TrayIndicator(
            on_toggle_window=self.toggle_window,
            on_set_noise_mode=lambda m: self._manager.run_action(lambda s, st: s.set_noise_control_mode(m, st)),
            on_toggle_bass_boost=lambda: self._manager.run_action(
                lambda s, st: (
                    s.set_bass_boost(not st.bass_boost),
                    setattr(st, "bass_boost", not st.bass_boost),
                )
            ),
            on_reconnect=lambda: self._manager.connect_async(),
            on_quit=self.quit_app,
            critical_threshold=self._config.critical_battery_threshold,
        )
        self._tray.start()
        self._manager.start()

    def do_activate(self) -> None:
        if self._window is None:
            assert self._manager is not None
            self._window = AccentumWindow(self, self._manager, self._notifier, self._config)
        if self._start_minimized:
            self._start_minimized = False
            return
        self._window.present()

    def toggle_window(self) -> None:
        if self._window is None:
            assert self._manager is not None
            self._window = AccentumWindow(self, self._manager, self._notifier, self._config)
        if self._window.is_visible():
            self._window.hide()
        else:
            self._window.present()

    def update_config(self, cfg: AppConfig) -> None:
        self._config = cfg
        if self._manager is not None:
            self._notifier.evaluate(
                self._manager.state.battery_percent,
                self._manager.state.is_charging,
                self._config,
                battery_protection=self._manager.state.battery_protection,
            )
        if self._tray is not None and self._manager is not None:
            self._tray.update(
                self._manager.state,
                self._manager.connected,
                critical_threshold=self._config.critical_battery_threshold,
            )

    def _on_state_updated(self, state: HeadsetState, connected: bool) -> None:
        if connected != self._was_connected:
            self._was_connected = connected
            self._notifier.notify_connection_change(connected, state.local_name, self._config)
            if not connected:
                self._notifier.reset()

        if connected:
            try:
                self._notifier.evaluate(
                    state.battery_percent,
                    state.is_charging,
                    self._config,
                    battery_protection=state.battery_protection,
                )
            except Exception as exc:
                self._on_error(f"Notification failed: {exc}")

        if self._tray is not None:
            self._tray.update(state, connected, critical_threshold=self._config.critical_battery_threshold)
        if self._window is not None:
            self._window.apply_state(state, connected)

    def _on_error(self, message: str) -> None:
        if self._window is not None and self._window.is_visible():
            self._window.show_toast(message, timeout=4)
        else:
            print(message, file=sys.stderr)

    def quit_app(self) -> None:
        if self._manager is not None:
            self._manager.stop()
        self.release()
        self.quit()


def run_gui(start_minimized: bool = False) -> int:
    app = AccentumApplication(start_minimized=start_minimized)
    return app.run(None)
