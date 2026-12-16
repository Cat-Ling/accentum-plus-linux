"""BlueZ D-Bus discovery and serialized RFCOMM GAIA v3 transport."""

from __future__ import annotations

import os
import queue
import select
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

from .protocol import (
    GAIA_ERROR_NAMES,
    GAIA_RFCOMM_UUID,
    NOTIFICATION_FEATURES,
    PDU_COMMAND,
    PDU_ERROR,
    PDU_NOTIFICATION,
    PDU_RESPONSE,
    QC_GET_SERIAL,
    SENN_CONNECT_PAIRED,
    SENN_GET_ANC_ENABLED,
    SENN_GET_ANC_LEVEL,
    SENN_GET_ANC_MODES,
    SENN_GET_AUTO_ANSWER,
    SENN_GET_BASS_BOOST,
    SENN_GET_BATTERY,
    SENN_GET_BATTERY_PROTECTION,
    SENN_GET_BT_COMPAT,
    SENN_GET_CHARGING,
    SENN_GET_CODEC,
    SENN_GET_COMFORT_CALL,
    SENN_GET_EQ_ALL_GAINS,
    SENN_GET_EQ_CONFIG,
    SENN_GET_FW_VERSION,
    SENN_GET_HW_REV,
    SENN_GET_LOCAL_NAME,
    SENN_GET_MAX_CONNECTIONS,
    SENN_GET_MODEL_ID,
    SENN_GET_ON_HEAD,
    SENN_GET_OWN_INDEX,
    SENN_GET_PAIRED_COUNT,
    SENN_GET_PAIRED_INFO,
    SENN_GET_PERSONALIZATION,
    SENN_GET_PROMPT_MODE,
    SENN_GET_SIDETONE,
    SENN_GET_SMART_PAUSE,
    SENN_GET_SOUND_MODE,
    SENN_GET_TH_LEVEL,
    SENN_GET_TH_MODE,
    SENN_GET_TH_STATUS,
    SENN_GET_TIMER,
    SENN_GET_TOUCH_LOCK,
    SENN_GET_WEAR_STATE,
    SENN_REGISTER_NOTIFICATION,
    SENN_SET_ANC_ENABLED,
    SENN_SET_ANC_LEVEL,
    SENN_SET_ANC_MODES,
    SENN_SET_AUTO_ANSWER,
    SENN_SET_BASS_BOOST,
    SENN_SET_BATTERY_PROTECTION,
    SENN_SET_BT_COMPAT,
    SENN_SET_COMFORT_CALL,
    SENN_SET_EQ_BAND,
    SENN_SET_LOCAL_NAME,
    SENN_SET_ON_HEAD,
    SENN_SET_PROMPT_MODE,
    SENN_SET_SIDETONE,
    SENN_SET_SMART_PAUSE,
    SENN_SET_SOUND_MODE,
    SENN_SET_TH_LEVEL,
    SENN_SET_TH_MODE,
    SENN_SET_TH_STATUS,
    SENN_SET_TIMER,
    SENN_SET_TOUCH_LOCK,
    VENDOR_QUALCOMM,
    VENDOR_SENNHEISER,
    AntiWindMode,
    AudioPromptMode,
    GaiaFrame,
    GaiaFrameParser,
    HeadsetState,
    PairedDevice,
    ProtocolError,
    SoundMode,
    WearState,
    decode_anc_modes,
    decode_battery,
    decode_bool,
    decode_c_string,
    decode_charging,
    decode_eq_all_gains,
    decode_eq_config,
    decode_fw_version,
    decode_paired_entry,
    decode_timer_seconds,
    encode_anc_modes,
    encode_device_name,
    encode_eq_band,
    encode_frame,
    encode_timer_seconds,
)


class GaiaCommandError(RuntimeError):
    """Raised when the headset returns a GAIA v3 error PDU or times out."""

    def __init__(self, cmd_word: int, status: Optional[int], message: str) -> None:
        self.cmd_word = cmd_word
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class BluetoothDeviceInfo:
    path: str
    mac: str
    name: str
    connected: bool
    bluez_battery: Optional[int]


def find_accentum_device(
    bus: dbus.SystemBus, preferred_mac: str = ""
) -> Optional[BluetoothDeviceInfo]:
    """Find a paired Bluetooth device exposing the Sennheiser GAIA v3 UUID."""
    om = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
    objects = om.GetManagedObjects()
    pref = preferred_mac.strip().upper()
    candidates: List[Tuple[int, BluetoothDeviceInfo]] = []

    for path, ifaces in objects.items():
        dev = ifaces.get("org.bluez.Device1")
        if not dev:
            continue
        uuids = [str(u).lower() for u in dev.get("UUIDs", [])]
        if GAIA_RFCOMM_UUID not in uuids:
            continue
        mac = str(dev.get("Address", "")).upper()
        name = str(dev.get("Alias") or dev.get("Name") or mac)
        connected = bool(dev.get("Connected", False))
        bat_iface = ifaces.get("org.bluez.Battery1")
        bluez_bat = int(bat_iface["Percentage"]) if bat_iface and "Percentage" in bat_iface else None

        score = 0
        if pref and mac == pref:
            score += 100
        if connected:
            score += 20
        if "accentum" in name.lower():
            score += 10
        candidates.append((score, BluetoothDeviceInfo(str(path), mac, name, connected, bluez_bat)))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


@dataclass
class _PendingRequest:
    vendor: int
    base_cmd: int
    payload: bytes
    timeout: float
    event: threading.Event
    response: Optional[bytes] = None
    error: Optional[BaseException] = None


class RfcommSession:
    """Thread-safe serialized GAIA v3 session over an open BlueZ RFCOMM socket."""

    def __init__(
        self,
        sock: socket.socket,
        mac: str = "",
        on_notification: Optional[Callable[[GaiaFrame], None]] = None,
        on_disconnect: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        self._sock = sock
        self._sock.setblocking(False)
        self.mac = mac
        self._on_notification = on_notification
        self._on_disconnect = on_disconnect
        self._parser = GaiaFrameParser()
        self._wake_r, self._wake_w = socket.socketpair()
        self._wake_r.setblocking(False)
        self._wake_w.setblocking(False)
        self._req_queue: "queue.Queue[_PendingRequest]" = queue.Queue()
        self._closed = threading.Event()
        self._close_reason: Optional[str] = None
        self._io_thread = threading.Thread(target=self._io_loop, name="gaia-rfcomm", daemon=True)
        self._io_thread.start()

    @property
    def is_open(self) -> bool:
        return not self._closed.is_set()

    def _signal_wake(self) -> None:
        try:
            self._wake_w.send(b"\x01")
        except OSError:
            pass

    def _drain_wake(self) -> None:
        try:
            while self._wake_r.recv(64):
                pass
        except BlockingIOError:
            pass
        except OSError:
            pass

    def _io_loop(self) -> None:
        active: Optional[_PendingRequest] = None
        active_deadline = 0.0
        disconnect_reason: Optional[str] = None

        try:
            while not self._closed.is_set():
                if active is None:
                    try:
                        active = self._req_queue.get_nowait()
                        pkt = encode_frame(active.vendor, active.base_cmd, active.payload)
                        self._sock.sendall(pkt)
                        active_deadline = time.monotonic() + active.timeout
                    except queue.Empty:
                        pass
                    except OSError as exc:
                        active.error = ConnectionError(f"RFCOMM write failed: {exc}")
                        active.event.set()
                        active = None
                        disconnect_reason = str(exc)
                        break

                wait_time = 0.25
                if active is not None:
                    remaining = active_deadline - time.monotonic()
                    if remaining <= 0:
                        active.error = GaiaCommandError(
                            active.base_cmd,
                            None,
                            f"GAIA command 0x{active.base_cmd:04X} timed out",
                        )
                        active.event.set()
                        active = None
                        continue
                    wait_time = min(wait_time, remaining)

                readable, _, _ = select.select([self._sock, self._wake_r], [], [], wait_time)
                if self._wake_r in readable:
                    self._drain_wake()
                if self._sock in readable:
                    try:
                        chunk = self._sock.recv(4096)
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        disconnect_reason = str(exc)
                        break
                    if not chunk:
                        disconnect_reason = "Remote closed RFCOMM channel"
                        break
                    for frame in self._parser.feed(chunk):
                        if frame.pdu_type == PDU_NOTIFICATION:
                            if self._on_notification is not None:
                                self._on_notification(frame)
                            continue
                        if (
                            active is not None
                            and frame.vendor == active.vendor
                            and frame.base_cmd == active.base_cmd
                            and frame.pdu_type in (PDU_RESPONSE, PDU_ERROR)
                        ):
                            if frame.pdu_type == PDU_ERROR:
                                code = frame.payload[0] if frame.payload else None
                                desc = GAIA_ERROR_NAMES.get(code, f"Error 0x{code:02X}") if code is not None else "Unknown error"
                                active.error = GaiaCommandError(
                                    active.base_cmd,
                                    code,
                                    f"0x{active.base_cmd:04X} failed: {desc}",
                                )
                            else:
                                active.response = frame.payload
                            active.event.set()
                            active = None
        finally:
            self._closed.set()
            if active is not None and not active.event.is_set():
                active.error = ConnectionError(disconnect_reason or "RFCOMM session closed")
                active.event.set()
            while True:
                try:
                    pending = self._req_queue.get_nowait()
                    pending.error = ConnectionError(disconnect_reason or "RFCOMM session closed")
                    pending.event.set()
                except queue.Empty:
                    break
            for fd_obj in (self._sock, self._wake_r, self._wake_w):
                try:
                    fd_obj.close()
                except OSError:
                    pass
            if self._on_disconnect is not None and disconnect_reason is not None:
                self._on_disconnect(disconnect_reason)

    def close(self) -> None:
        if not self._closed.is_set():
            self._closed.set()
            self._signal_wake()
        if self._io_thread.is_alive() and threading.current_thread() is not self._io_thread:
            self._io_thread.join(timeout=1.5)

    def request(self, vendor: int, cmd_word: int, payload: bytes = b"", timeout: float = 3.0) -> bytes:
        if self._closed.is_set():
            raise ConnectionError("Not connected to headphones")
        req = _PendingRequest(
            vendor=vendor,
            base_cmd=cmd_word & ~0x0180,
            payload=payload,
            timeout=timeout,
            event=threading.Event(),
        )
        self._req_queue.put(req)
        self._signal_wake()
        if not req.event.wait(timeout + 1.0):
            raise GaiaCommandError(cmd_word, None, f"GAIA command 0x{cmd_word:04X} wait expired")
        if req.error is not None:
            raise req.error
        return req.response or b""

    def _senn(self, cmd_word: int, payload: bytes = b"", timeout: float = 3.0) -> bytes:
        return self.request(VENDOR_SENNHEISER, cmd_word, payload, timeout=timeout)

    def _try_senn(self, cmd_word: int, payload: bytes = b"", timeout: float = 2.0) -> Optional[bytes]:
        try:
            return self._senn(cmd_word, payload, timeout=timeout)
        except (GaiaCommandError, ProtocolError):
            return None

    def register_notifications(self) -> None:
        for feat in NOTIFICATION_FEATURES:
            try:
                self._senn(SENN_REGISTER_NOTIFICATION, bytes((feat,)), timeout=1.5)
            except GaiaCommandError:
                pass

    def read_battery_and_charging(self) -> Tuple[int, ChargingState]:
        bat = decode_battery(self._senn(SENN_GET_BATTERY))
        chg = decode_charging(self._senn(SENN_GET_CHARGING))
        return bat, chg

    def read_all(self, mac: str = "") -> HeadsetState:
        state = HeadsetState(mac=mac or self.mac)

        try:
            state.serial = decode_c_string(self.request(VENDOR_QUALCOMM, QC_GET_SERIAL, timeout=2.0))
        except (GaiaCommandError, ProtocolError):
            pass

        if (p := self._try_senn(SENN_GET_MODEL_ID)) is not None:
            state.model_id = decode_c_string(p)
        if (p := self._try_senn(SENN_GET_LOCAL_NAME)) is not None:
            state.local_name = decode_c_string(p) or state.local_name
        if (p := self._try_senn(SENN_GET_FW_VERSION)) is not None:
            state.firmware = decode_fw_version(p)
        if (p := self._try_senn(SENN_GET_HW_REV)) is not None:
            state.hardware_rev = p.hex()

        if (p := self._try_senn(SENN_GET_BATTERY)) is not None:
            state.battery_percent = decode_battery(p)
        if (p := self._try_senn(SENN_GET_CHARGING)) is not None:
            state.charging_state = decode_charging(p)
        if (p := self._try_senn(SENN_GET_BATTERY_PROTECTION)) is not None:
            state.battery_protection = decode_bool(p, "Battery Protection")
        if (p := self._try_senn(SENN_GET_TIMER, b"\x00")) is not None:
            state.auto_power_off_seconds = decode_timer_seconds(p, 0)

        if (p := self._try_senn(SENN_GET_ON_HEAD)) is not None:
            state.on_head_detection = decode_bool(p, "On-Head Detection")
        if (p := self._try_senn(SENN_GET_WEAR_STATE)) is not None and len(p) == 1 and p[0] <= 3:
            state.wear_state = WearState(p[0])
        if (p := self._try_senn(SENN_GET_BT_COMPAT)) is not None:
            state.high_res_audio = not decode_bool(p, "BT Compatibility Mode")

        if (p := self._try_senn(SENN_GET_CODEC)) is not None and len(p) == 1:
            state.codec_id = p[0]
        if (p := self._try_senn(SENN_GET_PROMPT_MODE)) is not None and len(p) == 1 and p[0] <= 2:
            state.audio_prompt_mode = AudioPromptMode(p[0])
        if (p := self._try_senn(SENN_GET_SOUND_MODE)) is not None and len(p) == 2 and p[0] == 0 and p[1] <= 3:
            state.sound_mode = SoundMode(p[1])
        if (p := self._try_senn(SENN_GET_SIDETONE)) is not None and len(p) == 1 and p[0] <= 5:
            state.sidetone = p[0]
        if (p := self._try_senn(SENN_GET_AUTO_ANSWER)) is not None:
            state.auto_answer = decode_bool(p, "Auto Answer")
        if (p := self._try_senn(SENN_GET_SMART_PAUSE)) is not None:
            state.smart_pause = decode_bool(p, "Smart Pause")
        if (p := self._try_senn(SENN_GET_COMFORT_CALL)) is not None:
            state.comfort_call = decode_bool(p, "Comfort Call")

        if (p := self._try_senn(SENN_GET_EQ_CONFIG)) is not None:
            bands, min_db, max_db = decode_eq_config(p)
            state.eq_bands = bands
            state.eq_min_db = min_db
            state.eq_max_db = max_db
        if (p := self._try_senn(SENN_GET_EQ_ALL_GAINS, b"\x00")) is not None:
            state.eq_gains_db = decode_eq_all_gains(p, state.eq_bands)
        if (p := self._try_senn(SENN_GET_BASS_BOOST)) is not None:
            state.bass_boost = decode_bool(p, "Bass Boost")

        if (p := self._try_senn(SENN_GET_TOUCH_LOCK)) is not None:
            state.touch_controls = not decode_bool(p, "Touch Lock")

        if (p := self._try_senn(SENN_GET_TH_MODE)) is not None:
            state.pause_on_transparency = decode_bool(p, "Transparent Hearing Mode")
        if (p := self._try_senn(SENN_GET_TH_LEVEL)) is not None and len(p) == 1 and p[0] <= 100:
            state.transparency_level = p[0]
        if (p := self._try_senn(SENN_GET_TH_STATUS)) is not None:
            state.transparent_hearing = decode_bool(p, "Transparent Hearing Status")

        if (p := self._try_senn(SENN_GET_ANC_ENABLED)) is not None:
            state.anc_enabled = decode_bool(p, "ANC Enabled")
        if (p := self._try_senn(SENN_GET_ANC_LEVEL)) is not None and len(p) == 1 and p[0] <= 100:
            state.anc_level = p[0]
        if (p := self._try_senn(SENN_GET_ANC_MODES)) is not None:
            aw, comf, adap, pairs = decode_anc_modes(p)
            state.anc_anti_wind = aw
            state.anc_comfort = comf
            state.anc_adaptive = adap
            state.anc_mode_pairs = pairs

        if (p := self._try_senn(SENN_GET_PERSONALIZATION)) is not None and len(p) == 1:
            state.personalization_state = p[0]

        if (p := self._try_senn(SENN_GET_OWN_INDEX)) is not None and len(p) == 1:
            state.own_device_index = p[0]
        if (p := self._try_senn(SENN_GET_MAX_CONNECTIONS)) is not None and len(p) == 1:
            state.max_connections = p[0]
        if (p := self._try_senn(SENN_GET_PAIRED_COUNT)) is not None and len(p) == 2:
            count = min(int.from_bytes(p, "big"), 16)
            devices: List[PairedDevice] = []
            for idx in range(count):
                entry = self._try_senn(SENN_GET_PAIRED_INFO, bytes((idx,)))
                if entry is not None:
                    devices.append(decode_paired_entry(entry, state.own_device_index))
            state.paired_devices = devices

        return state

    # --- Write helpers ---

    def set_noise_control_mode(self, mode: str, state: HeadsetState) -> None:
        if mode == "off":
            self._senn(SENN_SET_ANC_ENABLED, b"\x00")
            state.anc_enabled = False
            return

        if not state.anc_enabled:
            self._senn(SENN_SET_ANC_ENABLED, b"\x01")
            state.anc_enabled = True

        if mode == "transparency":
            self._senn(SENN_SET_TH_STATUS, b"\x01")
            state.transparent_hearing = True
            return

        if state.transparent_hearing:
            self._senn(SENN_SET_TH_STATUS, b"\x00")
            state.transparent_hearing = False

        want_adaptive = mode == "adaptive"
        payload = encode_anc_modes(state.anc_mode_pairs, {3: 1 if want_adaptive else 0})
        self._senn(SENN_SET_ANC_MODES, payload)
        state.anc_adaptive = want_adaptive
        _, _, _, state.anc_mode_pairs = decode_anc_modes(payload)

    def set_anc_level(self, level: int) -> None:
        if isinstance(level, bool) or not isinstance(level, int) or not (0 <= level <= 100):
            raise ValueError(f"ANC level must be 0..100, got {level!r}")
        self._senn(SENN_SET_ANC_LEVEL, bytes((level,)))

    def set_transparency_level(self, level: int) -> None:
        if isinstance(level, bool) or not isinstance(level, int) or not (0 <= level <= 100):
            raise ValueError(f"Transparency level must be 0..100, got {level!r}")
        self._senn(SENN_SET_TH_LEVEL, bytes((level,)))

    def set_anti_wind(self, mode: AntiWindMode, state: HeadsetState) -> None:
        payload = encode_anc_modes(state.anc_mode_pairs, {1: int(mode)})
        self._senn(SENN_SET_ANC_MODES, payload)
        state.anc_anti_wind = mode
        _, _, _, state.anc_mode_pairs = decode_anc_modes(payload)

    def set_transparency_pause(self, enabled: bool) -> None:
        self._senn(SENN_SET_TH_MODE, bytes((1 if enabled else 0,)))

    def set_sound_mode(self, mode: SoundMode, state: Optional[HeadsetState] = None) -> None:
        if not isinstance(mode, SoundMode):
            mode = SoundMode(mode)
        if mode == SoundMode.PERSONALIZATION and state is not None and state.personalization_state != 2:
            raise ValueError("Sound Personalization is not calibrated on these headphones")
        try:
            self._senn(SENN_SET_SOUND_MODE, bytes((0, int(mode))))
        except GaiaCommandError as exc:
            if exc.status == 0x83:
                if state is not None and state.high_res_audio and mode in (SoundMode.PODCAST, SoundMode.PERSONALIZATION):
                    raise GaiaCommandError(
                        SENN_SET_SOUND_MODE,
                        0x83,
                        f"{mode.label} is not allowed while High-Resolution Audio is enabled (error 0x83). Disable High-Res Audio on the Device tab first.",
                    ) from exc
                raise GaiaCommandError(
                    SENN_SET_SOUND_MODE,
                    0x83,
                    f"Headphones rejected Sound Mode '{mode.label}' (error 0x83). Check that High-Resolution Audio or an active call isn't blocking it.",
                ) from exc
            raise

    def set_sound_mode_with_hires_off(self, mode: SoundMode, state: HeadsetState) -> None:
        if state.high_res_audio:
            self.set_high_res_audio(False)
            state.high_res_audio = False
            time.sleep(0.25)
        self.set_sound_mode(mode, state)
        state.sound_mode = mode

    def set_high_res_with_eq_fallback(self, state: HeadsetState) -> None:
        if state.sound_mode in (SoundMode.PODCAST, SoundMode.PERSONALIZATION):
            self.set_sound_mode(SoundMode.EQUALIZER, state)
            state.sound_mode = SoundMode.EQUALIZER
            time.sleep(0.25)
        self.set_high_res_audio(True)
        state.high_res_audio = True

    def set_bass_boost(self, enabled: bool) -> None:
        self._senn(SENN_SET_BASS_BOOST, bytes((1 if enabled else 0,)))

    def set_eq_band(self, band: int, gain_db: float, state: HeadsetState) -> None:
        payload = encode_eq_band(band, gain_db, state.eq_min_db, state.eq_max_db, band_count=state.eq_bands)
        if state.sound_mode != SoundMode.EQUALIZER:
            self.set_sound_mode(SoundMode.EQUALIZER, state)
            state.sound_mode = SoundMode.EQUALIZER
        self._senn(SENN_SET_EQ_BAND, payload)
        state.eq_gains_db[band] = round(float(gain_db), 1)

    def set_eq_all(self, gains_db: List[float], state: HeadsetState) -> None:
        if len(gains_db) != state.eq_bands:
            raise ValueError(f"Expected {state.eq_bands} EQ bands, got {len(gains_db)}")
        # Validate and encode every band before sending any bytes to the headset.
        payloads = [
            encode_eq_band(idx, gain, state.eq_min_db, state.eq_max_db, band_count=state.eq_bands)
            for idx, gain in enumerate(gains_db)
        ]
        if state.sound_mode != SoundMode.EQUALIZER:
            self.set_sound_mode(SoundMode.EQUALIZER, state)
            state.sound_mode = SoundMode.EQUALIZER
        for idx, payload in enumerate(payloads):
            self._senn(SENN_SET_EQ_BAND, payload)
            state.eq_gains_db[idx] = round(float(gains_db[idx]), 1)

    def apply_profile(
        self,
        gains_db: List[float],
        bass_boost: bool,
        state: HeadsetState,
        sound_mode: SoundMode = SoundMode.EQUALIZER,
    ) -> None:
        if len(gains_db) != state.eq_bands:
            raise ValueError(f"Expected {state.eq_bands} EQ bands, got {len(gains_db)}")
        payloads = [
            encode_eq_band(idx, gain, state.eq_min_db, state.eq_max_db, band_count=state.eq_bands)
            for idx, gain in enumerate(gains_db)
        ]
        if state.sound_mode != sound_mode:
            self.set_sound_mode(sound_mode, state)
            state.sound_mode = sound_mode
        if sound_mode == SoundMode.EQUALIZER:
            for idx, payload in enumerate(payloads):
                self._senn(SENN_SET_EQ_BAND, payload)
                state.eq_gains_db[idx] = round(float(gains_db[idx]), 1)
        if state.bass_boost != bool(bass_boost):
            self.set_bass_boost(bool(bass_boost))
            state.bass_boost = bool(bass_boost)

    def set_on_head_detection(self, enabled: bool) -> None:
        self._senn(SENN_SET_ON_HEAD, bytes((1 if enabled else 0,)))

    def set_smart_pause(self, enabled: bool) -> None:
        self._senn(SENN_SET_SMART_PAUSE, bytes((1 if enabled else 0,)))

    def set_touch_controls(self, enabled: bool) -> None:
        # 0x1606 is Touch Lock (1 = locked, 0 = unlocked/enabled)
        self._senn(SENN_SET_TOUCH_LOCK, bytes((0 if enabled else 1,)))

    def set_auto_answer(self, enabled: bool) -> None:
        self._senn(SENN_SET_AUTO_ANSWER, bytes((1 if enabled else 0,)))

    def set_comfort_call(self, enabled: bool) -> None:
        self._senn(SENN_SET_COMFORT_CALL, bytes((1 if enabled else 0,)))

    def set_sidetone(self, level: int) -> None:
        if isinstance(level, bool) or not isinstance(level, int) or not (0 <= level <= 5):
            raise ValueError(f"Sidetone level must be 0..5, got {level!r}")
        self._senn(SENN_SET_SIDETONE, bytes((level,)))

    def set_prompt_mode(self, mode: AudioPromptMode) -> None:
        if not isinstance(mode, AudioPromptMode):
            mode = AudioPromptMode(mode)
        self._senn(SENN_SET_PROMPT_MODE, bytes((int(mode),)))

    def set_auto_power_off(self, seconds: int) -> None:
        if isinstance(seconds, bool) or seconds not in (0, 900, 1800, 3600):
            raise ValueError(f"Auto power-off must be 0, 900, 1800, or 3600 seconds, got {seconds!r}")
        self._senn(SENN_SET_TIMER, encode_timer_seconds(seconds, 0))

    def set_battery_protection(self, enabled: bool) -> None:
        self._senn(SENN_SET_BATTERY_PROTECTION, bytes((1 if enabled else 0,)))

    def set_high_res_audio(self, enabled: bool) -> None:
        # 0 = Better Audio (High-Res), 1 = Better Compatibility
        self._senn(SENN_SET_BT_COMPAT, bytes((0 if enabled else 1,)))

    def connect_paired_device(self, index: int) -> None:
        if isinstance(index, bool) or not isinstance(index, int) or not (0 <= index < 64):
            raise ValueError(f"Paired device index out of range: {index!r}")
        self._senn(SENN_CONNECT_PAIRED, bytes((index,)), timeout=5.0)

    def rename_device(self, name: str) -> None:
        self._senn(SENN_SET_LOCAL_NAME, encode_device_name(name))


class _BluezProfile(dbus.service.Object):
    def __init__(
        self,
        bus: dbus.SystemBus,
        path: str,
        on_fd: Callable[[int], None],
        on_release: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(bus, path)
        self._on_fd = on_fd
        self._on_release = on_release

    @dbus.service.method("org.bluez.Profile1", in_signature="", out_signature="")
    def Release(self) -> None:
        if self._on_release is not None:
            self._on_release()

    @dbus.service.method("org.bluez.Profile1", in_signature="oha{sv}", out_signature="")
    def NewConnection(self, path: str, fd: dbus.types.UnixFd, properties: Dict[str, object]) -> None:
        self._on_fd(fd.take())

    @dbus.service.method("org.bluez.Profile1", in_signature="o", out_signature="")
    def RequestDisconnection(self, path: str) -> None:
        pass


class _SyncConnection:
    """Context manager for synchronous CLI usage over BlueZ Profile1 + RfcommSession."""

    def __init__(self, preferred_mac: str = "") -> None:
        self.preferred_mac = preferred_mac
        self._bus: Optional[dbus.SystemBus] = None
        self._pm: Optional[dbus.Interface] = None
        self._profile_path = f"/com/local/accentum_plus/cli_{os.getpid()}"
        self._profile: Optional[_BluezProfile] = None
        self.session: Optional[RfcommSession] = None
        self.device: Optional[BluetoothDeviceInfo] = None

    def __enter__(self) -> RfcommSession:
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self._bus = dbus.SystemBus()
        dev = find_accentum_device(self._bus, self.preferred_mac)
        if dev is None:
            raise ConnectionError("No paired ACCENTUM Plus found in BlueZ. Pair the headphones first.")
        if not dev.connected:
            raise ConnectionError(f"{dev.name} ({dev.mac}) is not connected in Bluetooth.")
        self.device = dev

        loop = GLib.MainLoop()
        got_fd: List[Optional[int]] = [None]
        err_msg: List[Optional[str]] = [None]

        def on_fd(raw_fd: int) -> None:
            got_fd[0] = raw_fd
            loop.quit()

        def on_err(exc: BaseException) -> None:
            err_msg[0] = str(exc)
            loop.quit()

        self._profile = _BluezProfile(self._bus, self._profile_path, on_fd)
        self._pm = dbus.Interface(self._bus.get_object("org.bluez", "/org/bluez"), "org.bluez.ProfileManager1")
        self._pm.RegisterProfile(self._profile_path, GAIA_RFCOMM_UUID, {"Name": "AccentumPlusCLI", "Role": "client"})

        dev_iface = dbus.Interface(self._bus.get_object("org.bluez", dev.path), "org.bluez.Device1")
        dev_iface.ConnectProfile(GAIA_RFCOMM_UUID, reply_handler=lambda: None, error_handler=on_err)
        GLib.timeout_add(6000, loop.quit)
        loop.run()

        if got_fd[0] is None:
            raise ConnectionError(err_msg[0] or "Timed out waiting for GAIA RFCOMM channel")

        sock = socket.fromfd(got_fd[0], socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        os.close(got_fd[0])
        self.session = RfcommSession(sock, mac=dev.mac)
        return self.session

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.session is not None:
            self.session.close()
        if self._pm is not None:
            try:
                self._pm.UnregisterProfile(self._profile_path)
            except dbus.DBusException:
                pass


def connect_sync(preferred_mac: str = "") -> _SyncConnection:
    return _SyncConnection(preferred_mac=preferred_mac)


class HeadsetManager:
    """Long-lived BlueZ + GAIA v3 connection manager bound to the GLib main loop."""

    def __init__(self, preferred_mac: str = "") -> None:
        self._preferred_mac = preferred_mac
        self._bus = dbus.SystemBus()
        self._pm = dbus.Interface(self._bus.get_object("org.bluez", "/org/bluez"), "org.bluez.ProfileManager1")
        self._profile_path = f"/com/local/accentum_plus/app_{os.getpid()}"
        self._profile = _BluezProfile(self._bus, self._profile_path, self._handle_new_fd)
        self._profile_registered = False

        self.device: Optional[BluetoothDeviceInfo] = None
        self.session: Optional[RfcommSession] = None
        self.state = HeadsetState()
        self.connected = False
        self.connecting = False
        self.last_error: Optional[str] = None

        self._poll_source: Optional[int] = None
        self._reconnect_source: Optional[int] = None
        self._signal_matches: List[object] = []

        self._state_listeners: List[Callable[[HeadsetState, bool], None]] = []
        self._error_listeners: List[Callable[[str], None]] = []
        self._action_queue: "queue.Queue[Optional[Tuple[Callable[[RfcommSession, HeadsetState], None], Optional[Callable[[], None]]]]]" = queue.Queue()
        self._action_thread: Optional[threading.Thread] = None

    def add_state_listener(self, cb: Callable[[HeadsetState, bool], None]) -> None:
        self._state_listeners.append(cb)

    def add_error_listener(self, cb: Callable[[str], None]) -> None:
        self._error_listeners.append(cb)

    def _emit_state(self) -> None:
        for cb in self._state_listeners:
            cb(self.state, self.connected)

    def _emit_error(self, message: str) -> None:
        self.last_error = message
        for cb in self._error_listeners:
            cb(message)

    def start(self) -> None:
        self._ensure_action_worker()
        if not self._profile_registered:
            self._pm.RegisterProfile(
                self._profile_path,
                GAIA_RFCOMM_UUID,
                {"Name": "AccentumPlusController", "Role": "client"},
            )
            self._profile_registered = True

        self._signal_matches.append(
            self._bus.add_signal_receiver(
                self._on_bluez_props_changed,
                signal_name="PropertiesChanged",
                dbus_interface="org.freedesktop.DBus.Properties",
                bus_name="org.bluez",
                path_keyword="path",
            )
        )
        self.connect_async()

    def stop(self) -> None:
        if self._poll_source is not None:
            GLib.source_remove(self._poll_source)
            self._poll_source = None
        if self._reconnect_source is not None:
            GLib.source_remove(self._reconnect_source)
            self._reconnect_source = None
        for match in self._signal_matches:
            try:
                match.remove()
            except Exception:
                pass
        self._signal_matches.clear()
        self._close_session(notify=False)
        if self._action_thread is not None and self._action_thread.is_alive():
            self._action_queue.put(None)
            self._action_thread.join(timeout=1.5)
        self._action_thread = None
        if self._profile_registered:
            try:
                self._pm.UnregisterProfile(self._profile_path)
            except dbus.DBusException:
                pass
            self._profile_registered = False

    def set_preferred_mac(self, mac: str) -> None:
        self._preferred_mac = mac.strip().upper()

    def connect_async(self) -> None:
        if self.connected or self.connecting:
            return
        dev = find_accentum_device(self._bus, self._preferred_mac)
        self.device = dev
        if dev is None:
            self.last_error = "No paired ACCENTUM Plus found in BlueZ."
            self._emit_state()
            return
        if not dev.connected:
            self.last_error = f"{dev.name} is offline."
            self._emit_state()
            return

        self.connecting = True
        self.last_error = None
        self._emit_state()
        dev_iface = dbus.Interface(self._bus.get_object("org.bluez", dev.path), "org.bluez.Device1")
        dev_iface.ConnectProfile(
            GAIA_RFCOMM_UUID,
            reply_handler=lambda: None,
            error_handler=self._on_connect_profile_error,
        )

    def _on_connect_profile_error(self, exc: BaseException) -> None:
        self.connecting = False
        msg = str(exc)
        if "AlreadyExists" in msg or "InProgress" in msg:
            return
        self._emit_error(f"Could not open GAIA channel: {msg}")
        self._emit_state()
        self._schedule_reconnect(5000)

    def _handle_new_fd(self, raw_fd: int) -> None:
        self._close_session(notify=False)
        sock = socket.fromfd(raw_fd, socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        os.close(raw_fd)

        mac = self.device.mac if self.device else ""
        self.session = RfcommSession(
            sock,
            mac=mac,
            on_notification=self._on_rfcomm_notification,
            on_disconnect=self._on_rfcomm_disconnect,
        )

        def worker() -> None:
            sess = self.session
            if sess is None or not sess.is_open:
                return
            try:
                sess.register_notifications()
                new_state = sess.read_all(mac=mac)
            except Exception as exc:
                GLib.idle_add(self._finish_connect_error, str(exc))
                return
            GLib.idle_add(self._finish_connect_ok, new_state)

        threading.Thread(target=worker, name="gaia-init", daemon=True).start()

    def _finish_connect_ok(self, new_state: HeadsetState) -> bool:
        self.connecting = False
        self.connected = True
        self.last_error = None
        self.state = new_state
        if self._poll_source is not None:
            GLib.source_remove(self._poll_source)
        self._poll_source = GLib.timeout_add_seconds(60, self._poll_heartbeat)
        self._emit_state()
        return False

    def _finish_connect_error(self, msg: str) -> bool:
        self.connecting = False
        self._close_session(notify=False)
        self._emit_error(msg)
        self._emit_state()
        self._schedule_reconnect(5000)
        return False

    def _on_rfcomm_notification(self, frame: GaiaFrame) -> None:
        def apply_on_main() -> bool:
            from .protocol import apply_notification

            if apply_notification(self.state, frame):
                self._emit_state()
            return False

        GLib.idle_add(apply_on_main)

    def _on_rfcomm_disconnect(self, reason: Optional[str]) -> None:
        def handle_on_main() -> bool:
            was_connected = self.connected
            self._close_session(notify=False)
            if was_connected:
                self._emit_state()
                if self.device and self.device.connected:
                    self._schedule_reconnect(3000)
            return False

        GLib.idle_add(handle_on_main)

    def _close_session(self, notify: bool) -> None:
        if self._poll_source is not None:
            GLib.source_remove(self._poll_source)
            self._poll_source = None
        if self.session is not None:
            self.session.close()
            self.session = None
        self.connected = False
        self.connecting = False
        if notify:
            self._emit_state()

    def _schedule_reconnect(self, delay_ms: int) -> None:
        if self._reconnect_source is not None:
            return

        def retry() -> bool:
            self._reconnect_source = None
            if not self.connected and not self.connecting:
                self.connect_async()
            return False

        self._reconnect_source = GLib.timeout_add(delay_ms, retry)

    def _on_bluez_props_changed(
        self,
        interface: str,
        changed: Dict[str, object],
        invalidated: List[str],
        path: str = "",
    ) -> None:
        if interface == "org.bluez.Device1" and "Connected" in changed:
            is_conn = bool(changed["Connected"])
            if self.device and path == self.device.path:
                self.device = BluetoothDeviceInfo(
                    path=self.device.path,
                    mac=self.device.mac,
                    name=self.device.name,
                    connected=is_conn,
                    bluez_battery=self.device.bluez_battery,
                )
                if is_conn:
                    self._schedule_reconnect(1200)
                else:
                    self._close_session(notify=True)
            elif is_conn and not self.connected:
                self._schedule_reconnect(1200)
        elif interface == "org.bluez.Battery1" and "Percentage" in changed:
            if self.device and path == self.device.path and self.connected:
                pct = int(changed["Percentage"])
                if self.state.battery_percent != pct:
                    self.state.battery_percent = pct
                    self._emit_state()

    def _poll_heartbeat(self) -> bool:
        if not self.connected or self.session is None or not self.session.is_open:
            self._poll_source = None
            return False

        sess = self.session

        def worker() -> None:
            try:
                bat, chg = sess.read_battery_and_charging()
            except Exception:
                return

            def update() -> bool:
                if self.connected and (
                    self.state.battery_percent != bat or self.state.charging_state != chg
                ):
                    self.state.battery_percent = bat
                    self.state.charging_state = chg
                    self._emit_state()
                return False

            GLib.idle_add(update)

        threading.Thread(target=worker, name="gaia-poll", daemon=True).start()
        return True

    def refresh_async(self) -> None:
        if not self.connected or self.session is None:
            self.connect_async()
            return
        sess = self.session
        mac = self.device.mac if self.device else ""

        def worker() -> None:
            try:
                new_state = sess.read_all(mac=mac)
            except Exception as exc:
                GLib.idle_add(self._emit_error, f"Refresh failed: {exc}")
                return

            def update() -> bool:
                self.state = new_state
                self._emit_state()
                return False

            GLib.idle_add(update)

        threading.Thread(target=worker, name="gaia-refresh", daemon=True).start()

    def _ensure_action_worker(self) -> None:
        if self._action_thread is not None and self._action_thread.is_alive():
            return
        self._action_thread = threading.Thread(
            target=self._action_loop, name="gaia-actions", daemon=True
        )
        self._action_thread.start()

    def _action_loop(self) -> None:
        while True:
            item = self._action_queue.get()
            if item is None:
                break
            action, on_done = item
            sess = self.session
            state_ref = self.state
            if not self.connected or sess is None or not sess.is_open:
                GLib.idle_add(self._emit_error, "Headphones are not connected.")
                continue
            try:
                action(sess, state_ref)
            except Exception as exc:
                GLib.idle_add(self._emit_error, str(exc))
                GLib.idle_add(self._emit_state)
                continue

            def finish(cb=on_done) -> bool:
                self._emit_state()
                if cb is not None:
                    cb()
                return False

            GLib.idle_add(finish)

    def run_action(
        self,
        action: Callable[[RfcommSession, HeadsetState], None],
        on_done: Optional[Callable[[], None]] = None,
    ) -> None:
        if not self.connected or self.session is None:
            self._emit_error("Headphones are not connected.")
            return
        self._ensure_action_worker()
        self._action_queue.put((action, on_done))
