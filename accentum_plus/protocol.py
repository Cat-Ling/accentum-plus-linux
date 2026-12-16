"""GAIA v3 RFCOMM protocol framing, command catalog, and codecs for Sennheiser ACCENTUM Plus."""

from __future__ import annotations

import math
import struct
import unicodedata
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Dict, List, Optional, Tuple

GAIA_RFCOMM_UUID = "a2129ff3-081b-4c45-8afe-469d9c4842ec"

VENDOR_QUALCOMM = 0x001D
VENDOR_SENNHEISER = 0x0495

PDU_COMMAND = 0
PDU_NOTIFICATION = 1
PDU_RESPONSE = 2
PDU_ERROR = 3

EQ_DISPLAY_FREQS: Tuple[str, ...] = ("63 Hz", "250 Hz", "1 kHz", "4 kHz", "8 kHz")

EQ_PRESETS: Dict[str, Tuple[float, ...]] = {
    "Flat": (0.0, 0.0, 0.0, 0.0, 0.0),
    "Rock": (2.0, 0.5, -0.5, 1.5, 2.5),
    "Pop": (1.5, 2.5, 1.0, 0.5, 1.5),
    "Hip Hop": (4.0, 2.0, 0.0, 1.0, 2.0),
    "Classical": (-0.5, 0.0, 0.5, 1.5, 2.5),
    "Movie": (3.0, 1.0, 0.5, 2.0, 2.5),
}

AUTO_POWER_OFF_OPTIONS: Tuple[Tuple[int, str], ...] = (
    (0, "Never"),
    (900, "15 min"),
    (1800, "30 min"),
    (3600, "60 min"),
)

# Qualcomm GAIA v3 Core (0x001D)
QC_GET_SERIAL = 0x0003
QC_GET_VARIANT = 0x0004
QC_GET_APP_VERSION = 0x0005

# Sennheiser GAIA v3 (0x0495) — safe read/setting commands only
# (FOTA, FactoryReset, Disconnect/DeletePaired, and ResetMmi are intentionally omitted.)
SENN_GET_SUPPORTED_FEATURES = 0x0001
SENN_REGISTER_NOTIFICATION = 0x0007

SENN_SET_ON_HEAD = 0x0400
SENN_GET_ON_HEAD = 0x0401
SENN_GET_WEAR_STATE = 0x0402
SENN_SET_BT_COMPAT = 0x0405
SENN_GET_BT_COMPAT = 0x0406

SENN_SET_TIMER = 0x0600
SENN_GET_TIMER = 0x0601
SENN_GET_CHARGING = 0x0602
SENN_GET_BATTERY = 0x0603
SENN_SET_BATTERY_PROTECTION = 0x060A
SENN_GET_BATTERY_PROTECTION = 0x060B

SENN_GET_CODEC = 0x0800
SENN_SET_PROMPT_MODE = 0x0801
SENN_GET_PROMPT_MODE = 0x0802
SENN_SET_SOUND_MODE = 0x0803
SENN_GET_SOUND_MODE = 0x0804
SENN_SET_SIDETONE = 0x0805
SENN_GET_SIDETONE = 0x0806
SENN_GET_PROMPT_LANG = 0x0807
SENN_SET_AUTO_ANSWER = 0x080A
SENN_GET_AUTO_ANSWER = 0x080B
SENN_SET_SMART_PAUSE = 0x080C
SENN_GET_SMART_PAUSE = 0x080D
SENN_SET_COMFORT_CALL = 0x0814
SENN_GET_COMFORT_CALL = 0x0815
SENN_GET_LOW_LATENCY = 0x0818
SENN_NOTIF_SAMPLE_RATE = 0x081A

SENN_GET_EQ_CONFIG = 0x1000
SENN_SET_EQ_BAND = 0x1001
SENN_GET_EQ_BAND = 0x1002
SENN_GET_EQ_ALL_GAINS = 0x1003
SENN_SET_BASS_BOOST = 0x1008
SENN_GET_BASS_BOOST = 0x1009

SENN_GET_HW_REV = 0x1200
SENN_GET_FW_VERSION = 0x1201
SENN_GET_MODEL_ID = 0x1206

SENN_GET_PAIRED_COUNT = 0x1400
SENN_GET_PAIRED_INFO = 0x1401
SENN_CONNECT_PAIRED = 0x1402
SENN_GET_PAIRED_STATUS = 0x1404
SENN_GET_OWN_INDEX = 0x1407
SENN_GET_MAX_CONNECTIONS = 0x1409

SENN_SET_TOUCH_LOCK = 0x1606
SENN_GET_TOUCH_LOCK = 0x1607

SENN_SET_TH_MODE = 0x1800
SENN_GET_TH_MODE = 0x1801
SENN_SET_TH_LEVEL = 0x1802
SENN_GET_TH_LEVEL = 0x1803
SENN_SET_TH_STATUS = 0x1804
SENN_GET_TH_STATUS = 0x1805

SENN_SET_ANC_MODES = 0x1A00
SENN_GET_ANC_MODES = 0x1A01
SENN_SET_ANC_LEVEL = 0x1A02
SENN_GET_ANC_LEVEL = 0x1A03
SENN_SET_ANC_ENABLED = 0x1A04
SENN_GET_ANC_ENABLED = 0x1A05

SENN_GET_PERSONALIZATION = 0x2001

SENN_SET_LOCAL_NAME = 0x2801
SENN_GET_LOCAL_NAME = 0x2802

NOTIFICATION_FEATURES: Tuple[int, ...] = (0x02, 0x03, 0x04, 0x08, 0x0A, 0x0B, 0x0C, 0x0D)


class WearState(IntEnum):
    UNKNOWN = 0
    IN_CASE = 1
    NOT_WORN = 2
    WORN = 3

    @property
    def label(self) -> str:
        return {
            WearState.UNKNOWN: "Unknown",
            WearState.IN_CASE: "In Case",
            WearState.NOT_WORN: "Not Worn",
            WearState.WORN: "Worn",
        }[self]


class AntiWindMode(IntEnum):
    OFF = 0
    MAX = 1
    AUTO = 2

    @property
    def label(self) -> str:
        return {
            AntiWindMode.OFF: "Off",
            AntiWindMode.MAX: "Max",
            AntiWindMode.AUTO: "Auto",
        }[self]


class SoundMode(IntEnum):
    OFF = 0
    EQUALIZER = 1
    PODCAST = 2
    PERSONALIZATION = 3

    @property
    def label(self) -> str:
        return {
            SoundMode.OFF: "Off",
            SoundMode.EQUALIZER: "Equalizer",
            SoundMode.PODCAST: "Podcast",
            SoundMode.PERSONALIZATION: "Sound Personalization",
        }[self]


class AudioPromptMode(IntEnum):
    OFF = 0
    TONES_ONLY = 1
    TONES_AND_VOICE = 2

    @property
    def label(self) -> str:
        return {
            AudioPromptMode.OFF: "Off",
            AudioPromptMode.TONES_ONLY: "Tones Only",
            AudioPromptMode.TONES_AND_VOICE: "Tones & Voice",
        }[self]


class ChargingState(IntEnum):
    UNPLUGGED = 0
    CHARGING = 1
    FULL = 2

    @property
    def label(self) -> str:
        return {
            ChargingState.UNPLUGGED: "Discharging",
            ChargingState.CHARGING: "Charging",
            ChargingState.FULL: "Charged",
        }[self]


CODEC_NAMES: Dict[int, str] = {
    0: "SBC",
    1: "AAC",
    2: "aptX",
    3: "aptX LL",
    4: "MP3",
    5: "aptX HD",
    6: "FastStream",
    7: "LHDC",
    8: "aptX Adaptive",
    9: "aptX Lossless",
    10: "LC3",
    255: "None",
}

PERSONALIZATION_LABELS: Dict[int, str] = {
    0: "Not set up",
    1: "Calibrating",
    2: "Calibrated",
    3: "Unavailable",
}

GAIA_ERROR_NAMES: Dict[int, str] = {
    0x00: "Success",
    0x01: "Feature not supported",
    0x02: "Command not supported",
    0x03: "Not authenticated",
    0x04: "Insufficient resources",
    0x05: "Authenticating",
    0x06: "Invalid parameter",
    0x07: "Incorrect state",
    0x08: "In progress",
    0x80: "Rejected by current device state (0x80)",
    0x83: "Not allowed in current mode or parameter rejected (0x83)",
}


class ProtocolError(ValueError):
    """Raised when a GAIA v3 frame or payload cannot be decoded."""


@dataclass(frozen=True)
class GaiaFrame:
    vendor: int
    feature: int
    pdu_type: int
    command_id: int
    cmd_word: int
    payload: bytes

    @property
    def base_cmd(self) -> int:
        return self.cmd_word & ~0x0180


@dataclass(frozen=True)
class PairedDevice:
    index: int
    priority: int
    connected: bool
    name: str
    is_this_host: bool = False


@dataclass
class HeadsetState:
    mac: str = ""
    local_name: str = "ACCENTUM Plus"
    model_id: str = ""
    serial: str = ""
    firmware: str = ""
    hardware_rev: str = ""

    battery_percent: Optional[int] = None
    charging_state: ChargingState = ChargingState.UNPLUGGED
    battery_protection: bool = False
    auto_power_off_seconds: int = 900

    anc_enabled: bool = True
    anc_level: int = 0
    anc_anti_wind: AntiWindMode = AntiWindMode.OFF
    anc_comfort: int = 0
    anc_adaptive: bool = False
    anc_mode_pairs: Tuple[Tuple[int, int], ...] = ((1, 0), (2, 0), (3, 0))

    transparent_hearing: bool = False
    transparency_level: int = 100
    pause_on_transparency: bool = True

    sound_mode: SoundMode = SoundMode.OFF
    bass_boost: bool = False
    eq_bands: int = 5
    eq_min_db: float = -6.0
    eq_max_db: float = 6.0
    eq_gains_db: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0, 0.0])

    on_head_detection: bool = True
    wear_state: WearState = WearState.UNKNOWN
    smart_pause: bool = True
    touch_controls: bool = True
    auto_answer: bool = False
    comfort_call: bool = True
    sidetone: int = 0
    audio_prompt_mode: AudioPromptMode = AudioPromptMode.TONES_AND_VOICE

    high_res_audio: bool = False
    codec_id: int = 255
    sample_rate_hz: Optional[int] = None
    personalization_state: int = 0

    own_device_index: Optional[int] = None
    max_connections: int = 2
    paired_devices: List[PairedDevice] = field(default_factory=list)

    @property
    def is_charging(self) -> bool:
        return self.charging_state == ChargingState.CHARGING

    @property
    def codec_name(self) -> str:
        return CODEC_NAMES.get(self.codec_id, f"Codec {self.codec_id}")

    @property
    def anc_strength(self) -> int:
        # 0x1A02/0x1A03 is transparency blend (0 = max ANC, 100 = min ANC).
        return 100 - max(0, min(100, self.anc_level))

    @property
    def noise_control_mode(self) -> str:
        if not self.anc_enabled:
            return "off"
        if self.transparent_hearing:
            return "transparency"
        if self.anc_adaptive:
            return "adaptive"
        return "anc"


def encode_frame(vendor: int, cmd_word: int, payload: bytes = b"", flags: int = 0) -> bytes:
    if len(payload) > 255:
        raise ValueError(f"GAIA v3 payload too large: {len(payload)} bytes")
    if flags not in (0, 1):
        raise ValueError(f"Unsupported GAIA v3 flags: {flags}")
    frame = struct.pack(">BBBBHH", 0xFF, 0x03, flags, len(payload), vendor, cmd_word) + payload
    if flags & 1:
        csum = 0
        for b in frame:
            csum ^= b
        frame += bytes((csum,))
    return frame


def make_cmd_word(feature: int, pdu_type: int, command_id: int) -> int:
    return ((feature & 0x7F) << 9) | ((pdu_type & 0x03) << 7) | (command_id & 0x7F)


class GaiaFrameParser:
    """Incremental byte-stream parser for GAIA v3 RFCOMM frames."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> List[GaiaFrame]:
        self._buf.extend(data)
        frames: List[GaiaFrame] = []
        while self._buf:
            if self._buf[0] != 0xFF:
                idx = self._buf.find(0xFF)
                if idx == -1:
                    self._buf.clear()
                    break
                del self._buf[:idx]
            if len(self._buf) < 8:
                break
            ver = self._buf[1]
            flags = self._buf[2]
            plen = self._buf[3]
            if ver != 0x03 or flags not in (0x00, 0x01):
                # Resynchronize on next 0xFF byte instead of stalling the stream.
                del self._buf[0]
                continue
            total_len = 8 + plen + (1 if (flags & 1) else 0)
            if len(self._buf) < total_len:
                break
            raw = bytes(self._buf[:total_len])
            del self._buf[:total_len]
            if flags & 1:
                csum = 0
                for b in raw[:-1]:
                    csum ^= b
                if csum != raw[-1]:
                    continue
            vendor, cmd_word = struct.unpack(">HH", raw[4:8])
            frames.append(
                GaiaFrame(
                    vendor=vendor,
                    feature=(cmd_word >> 9) & 0x7F,
                    pdu_type=(cmd_word >> 7) & 0x03,
                    command_id=cmd_word & 0x7F,
                    cmd_word=cmd_word,
                    payload=raw[8 : 8 + plen],
                )
            )
        return frames


def decode_bool(payload: bytes, label: str) -> bool:
    if len(payload) != 1 or payload[0] > 1:
        raise ProtocolError(f"{label}: expected 1 byte (0 or 1), got {payload.hex()}")
    return payload[0] == 1


def decode_battery(payload: bytes) -> int:
    if not payload or payload[0] > 100:
        raise ProtocolError(f"Battery: expected 0..100, got {payload.hex()}")
    return payload[0]


def decode_charging(payload: bytes) -> ChargingState:
    if len(payload) not in (1, 2) or any(b > 2 for b in payload):
        raise ProtocolError(f"Charging state: unexpected payload {payload.hex()}")
    return ChargingState(payload[0])


def decode_timer_seconds(payload: bytes, timer_id: int = 0) -> int:
    if len(payload) != 3 or payload[0] != timer_id:
        raise ProtocolError(f"Timer: unexpected payload {payload.hex()}")
    return (payload[1] << 8) | payload[2]


def encode_timer_seconds(seconds: int, timer_id: int = 0) -> bytes:
    if not (0 <= seconds <= 65535):
        raise ValueError(f"Auto power-off seconds out of range: {seconds}")
    return struct.pack(">BH", timer_id, seconds)


def decode_anc_modes(payload: bytes) -> Tuple[AntiWindMode, int, bool, Tuple[Tuple[int, int], ...]]:
    if len(payload) < 2 or len(payload) % 2 != 0:
        raise ProtocolError(f"ANC modes: expected even length >= 2, got {payload.hex()}")
    anti_wind = AntiWindMode.OFF
    comfort = 0
    adaptive = False
    pairs: List[Tuple[int, int]] = []
    for i in range(0, len(payload), 2):
        mid, val = payload[i], payload[i + 1]
        pairs.append((mid, val))
        if mid == 1:
            anti_wind = AntiWindMode(min(val, 2))
        elif mid == 2:
            comfort = val
        elif mid == 3:
            adaptive = val == 1
    return anti_wind, comfort, adaptive, tuple(pairs)


def encode_anc_modes(pairs: Tuple[Tuple[int, int], ...], updates: Dict[int, int]) -> bytes:
    limits = {1: 2, 2: 1, 3: 1}
    merged: List[Tuple[int, int]] = []
    seen = set()
    for mid, val in pairs:
        if mid not in limits:
            raise ValueError(f"Unsupported ANC mode ID: {mid}")
        if mid in seen:
            raise ValueError(f"Duplicate ANC mode ID: {mid}")
        seen.add(mid)
        new_val = updates.get(mid, val)
        if not isinstance(new_val, int) or isinstance(new_val, bool) or not (0 <= new_val <= limits[mid]):
            raise ValueError(f"Invalid value {new_val} for ANC mode {mid}")
        merged.append((mid, new_val))
    for mid, val in updates.items():
        if mid not in limits:
            raise ValueError(f"Unsupported ANC mode ID: {mid}")
        if not isinstance(val, int) or isinstance(val, bool) or not (0 <= val <= limits[mid]):
            raise ValueError(f"Invalid value {val} for ANC mode {mid}")
        if mid not in seen:
            seen.add(mid)
            merged.append((mid, val))
    out = bytearray()
    for mid, val in merged:
        out.extend((mid, val))
    return bytes(out)


def decode_eq_config(payload: bytes) -> Tuple[int, float, float]:
    if len(payload) < 3 or payload[0] == 0 or payload[0] > 16:
        raise ProtocolError(f"EQ config: unexpected payload {payload.hex()}")
    min_i8 = struct.unpack(">b", payload[1:2])[0]
    max_i8 = struct.unpack(">b", payload[2:3])[0]
    if min_i8 >= max_i8:
        raise ProtocolError(f"EQ config: invalid gain range {min_i8}..{max_i8}")
    return payload[0], min_i8 / 10.0, max_i8 / 10.0


def decode_eq_all_gains(payload: bytes, band_count: int) -> List[float]:
    if len(payload) != band_count:
        raise ProtocolError(f"EQ gains: expected {band_count} bytes, got {payload.hex()}")
    return [struct.unpack(">b", payload[i : i + 1])[0] / 10.0 for i in range(band_count)]


def encode_eq_band(
    band: int,
    gain_db: float,
    min_db: float = -6.0,
    max_db: float = 6.0,
    band_count: int = 5,
) -> bytes:
    if not isinstance(band, int) or isinstance(band, bool) or not (0 <= band < band_count):
        raise ValueError(f"EQ band index out of range: {band} (expected 0..{band_count - 1})")
    if isinstance(gain_db, bool) or not isinstance(gain_db, (int, float)) or not math.isfinite(gain_db):
        raise ValueError(f"EQ gain must be a finite number, got {gain_db!r}")
    if gain_db < min_db - 1e-6 or gain_db > max_db + 1e-6:
        raise ValueError(f"EQ gain {gain_db} dB out of allowed range [{min_db}, {max_db}]")
    tenths = int(round(gain_db * 10))
    if not (-128 <= tenths <= 127):
        raise ValueError(f"EQ gain {gain_db} dB overflows signed int8 tenths")
    return struct.pack(">Bb", band, tenths)


def validate_printable_text(name: str, label: str = "Name") -> str:
    if not isinstance(name, str):
        raise ValueError(f"{label} must be text")
    cleaned = name.strip()
    if not cleaned:
        raise ValueError(f"{label} cannot be empty")
    for ch in cleaned:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Cn", "Zl", "Zp"):
            raise ValueError(f"{label} contains disallowed control or invisible characters")
        if cat == "Zs" and ch != " ":
            raise ValueError(f"{label} contains non-ASCII whitespace")
    return cleaned


def validate_profile_name(name: str, max_len: int = 40) -> str:
    cleaned = validate_printable_text(name, label="Profile name")
    if len(cleaned) > max_len:
        raise ValueError(f"Profile name exceeds {max_len} characters")
    return cleaned


def decode_c_string(payload: bytes) -> str:
    return payload.rstrip(b"\x00").decode("utf-8", errors="replace").strip()


def encode_device_name(name: str, max_bytes: int = 30) -> bytes:
    cleaned = validate_printable_text(name, label="Device name")
    raw = cleaned.encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError(f"Device name exceeds {max_bytes} UTF-8 bytes")
    return raw


def decode_fw_version(payload: bytes) -> str:
    if len(payload) != 6:
        return payload.hex()
    major, minor, patch = struct.unpack(">HHH", payload)
    return f"{major}.{minor}.{patch}"


def decode_paired_entry(payload: bytes, own_index: Optional[int] = None) -> PairedDevice:
    if len(payload) < 3:
        raise ProtocolError(f"Paired device entry too short: {payload.hex()}")
    idx, prio, status = payload[0], payload[1], payload[2]
    name = decode_c_string(payload[3:]) or f"Device {idx}"
    return PairedDevice(
        index=idx,
        priority=prio,
        connected=status != 0,
        name=name,
        is_this_host=(own_index is not None and idx == own_index),
    )


def apply_notification(state: HeadsetState, frame: GaiaFrame) -> bool:
    """Apply an unsolicited GAIA v3 notification frame onto HeadsetState."""
    if frame.vendor != VENDOR_SENNHEISER or frame.pdu_type != PDU_NOTIFICATION:
        return False
    base = frame.base_cmd
    p = frame.payload
    try:
        if base == SENN_GET_BATTERY:
            state.battery_percent = decode_battery(p)
            return True
        if base == SENN_GET_CHARGING:
            state.charging_state = decode_charging(p)
            return True
        if base == SENN_GET_WEAR_STATE and len(p) == 1 and p[0] <= 3:
            state.wear_state = WearState(p[0])
            return True
        if base == SENN_GET_CODEC and len(p) == 1:
            state.codec_id = p[0]
            return True
        if base == SENN_NOTIF_SAMPLE_RATE and len(p) == 4:
            state.sample_rate_hz = struct.unpack(">I", p)[0]
            return True
        if base == SENN_GET_SOUND_MODE and len(p) == 2 and p[0] == 0 and p[1] <= 3:
            state.sound_mode = SoundMode(p[1])
            return True
        if base == SENN_GET_EQ_BAND:
            if len(p) == state.eq_bands:
                state.eq_gains_db = decode_eq_all_gains(p, state.eq_bands)
                return True
            if len(p) == 2:
                band = p[0]
                gain = struct.unpack(">b", p[1:2])[0] / 10.0
                if 0 <= band < len(state.eq_gains_db):
                    state.eq_gains_db[band] = gain
                    return True
        if base == SENN_GET_PERSONALIZATION and len(p) == 1 and p[0] <= 3:
            state.personalization_state = p[0]
            return True
        if base == SENN_GET_BASS_BOOST:
            state.bass_boost = decode_bool(p, "Bass Boost")
            return True
        if base == SENN_GET_TOUCH_LOCK:
            state.touch_controls = not decode_bool(p, "Touch Lock")
            return True
        if base == SENN_GET_TH_STATUS:
            state.transparent_hearing = decode_bool(p, "Transparent Hearing")
            return True
        if base == SENN_GET_TH_LEVEL and len(p) == 1 and p[0] <= 100:
            state.transparency_level = p[0]
            return True
        if base == SENN_GET_ANC_ENABLED:
            state.anc_enabled = decode_bool(p, "ANC Enabled")
            return True
        if base == SENN_GET_ANC_LEVEL and len(p) == 1 and p[0] <= 100:
            state.anc_level = p[0]
            return True
        if base == SENN_GET_ANC_MODES:
            aw, comf, adap, pairs = decode_anc_modes(p)
            state.anc_anti_wind = aw
            state.anc_comfort = comf
            state.anc_adaptive = adap
            state.anc_mode_pairs = pairs
            return True
        if base == SENN_GET_PAIRED_STATUS and len(p) == 2:
            idx, conn = p[0], p[1] != 0
            for i, dev in enumerate(state.paired_devices):
                if dev.index == idx:
                    state.paired_devices[i] = PairedDevice(
                        index=dev.index,
                        priority=dev.priority,
                        connected=conn,
                        name=dev.name,
                        is_this_host=dev.is_this_host,
                    )
                    return True
    except ProtocolError:
        return False
    return False
