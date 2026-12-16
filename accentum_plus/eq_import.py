"""EQ & Sound Profile import/export and 5-band AutoEq/EasyEffects biquad fitting."""

from __future__ import annotations

import csv
import json
import math
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .profiles import MAX_NAME_LENGTH, SoundProfile, validate_gains
from .protocol import validate_profile_name

_APO_FILTER_RE = re.compile(
    r"^\s*Filter\s+\d+\s*:\s*ON\s+(PK|LSC?|HSC?)\s+Fc\s+([0-9.]+)\s*Hz\s+Gain\s+([+-]?[0-9.]+)\s*dB(?:\s+Q\s+([0-9.]+))?",
    re.IGNORECASE,
)

_SENNHEISER_5BANDS: Tuple[Tuple[float, float, str], ...] = (
    (63.0, 0.707, "LS"),
    (250.0, 0.707, "PK"),
    (1000.0, 0.707, "PK"),
    (4000.0, 0.707, "PK"),
    (8000.0, 0.707, "HS"),
)


@dataclass(frozen=True)
class FitResult:
    gains_db: Tuple[float, ...]
    offset_db: float
    wrms_db: float


@dataclass(frozen=True)
class ImportResult:
    profiles: List[SoundProfile]
    source_format: str
    fitted: bool
    wrms_db: Optional[float] = None
    offset_db: Optional[float] = None


def a_weight(freq_hz: float) -> float:
    f2 = freq_hz * freq_hz
    num = (12194.0**2) * (f2**2)
    den = (f2 + 20.6**2) * math.sqrt((f2 + 107.7**2) * (f2 + 737.9**2)) * (f2 + 12194.0**2)
    ra = num / max(den, 1e-18)
    db = 20.0 * math.log10(max(ra, 1e-12)) + 2.0
    return max(0.15, 10.0 ** (db / 40.0))


def rbj_mag_db(
    freq_hz: float,
    fc_hz: float,
    q: float,
    gain_db: float,
    filter_type: str,
    fs: float = 48000.0,
) -> float:
    if abs(gain_db) < 1e-9 or fc_hz <= 0.0 or freq_hz <= 0.0 or freq_hz >= fs * 0.499:
        return 0.0
    q_safe = max(0.1, float(q))
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * fc_hz / fs
    cw = math.cos(w0)
    sw = math.sin(w0)
    alpha = sw / (2.0 * q_safe)
    kind = filter_type.upper()

    if kind == "PK":
        b0, b1, b2 = 1.0 + alpha * A, -2.0 * cw, 1.0 - alpha * A
        a0, a1, a2 = 1.0 + alpha / A, -2.0 * cw, 1.0 - alpha / A
    elif kind in ("LS", "LSC"):
        s2a = 2.0 * math.sqrt(A) * alpha
        b0 = A * ((A + 1.0) - (A - 1.0) * cw + s2a)
        b1 = 2.0 * A * ((A - 1.0) - (A + 1.0) * cw)
        b2 = A * ((A + 1.0) - (A - 1.0) * cw - s2a)
        a0 = (A + 1.0) + (A - 1.0) * cw + s2a
        a1 = -2.0 * ((A - 1.0) + (A + 1.0) * cw)
        a2 = (A + 1.0) + (A - 1.0) * cw - s2a
    elif kind in ("HS", "HSC"):
        s2a = 2.0 * math.sqrt(A) * alpha
        b0 = A * ((A + 1.0) + (A - 1.0) * cw + s2a)
        b1 = -2.0 * A * ((A - 1.0) + (A + 1.0) * cw)
        b2 = A * ((A + 1.0) + (A - 1.0) * cw - s2a)
        a0 = (A + 1.0) - (A - 1.0) * cw + s2a
        a1 = 2.0 * ((A - 1.0) - (A + 1.0) * cw)
        a2 = (A + 1.0) - (A - 1.0) * cw - s2a
    else:
        raise ValueError(f"Unsupported filter type: {filter_type}")

    w = 2.0 * math.pi * freq_hz / fs
    c1, s1 = math.cos(w), math.sin(w)
    c2, s2 = math.cos(2.0 * w), math.sin(2.0 * w)
    nr = b0 + b1 * c1 + b2 * c2
    ni = -b1 * s1 - b2 * s2
    dr = a0 + a1 * c1 + a2 * c2
    di = -a1 * s1 - a2 * s2
    mag2 = (nr * nr + ni * ni) / max(dr * dr + di * di, 1e-18)
    return 10.0 * math.log10(max(mag2, 1e-18))


def _log_grid(n: int = 120, f_min: float = 25.0, f_max: float = 16000.0) -> List[float]:
    lo = math.log(f_min)
    hi = math.log(f_max)
    return [math.exp(lo + (hi - lo) * i / (n - 1)) for i in range(n)]


def _interp_log(freqs_in: Sequence[float], vals_in: Sequence[float], grid: Sequence[float]) -> List[float]:
    pairs = sorted(zip(freqs_in, vals_in), key=lambda x: x[0])
    xs = [math.log(max(1.0, p[0])) for p in pairs]
    ys = [float(p[1]) for p in pairs]
    out: List[float] = []
    j = 0
    for f in grid:
        lx = math.log(f)
        if lx <= xs[0]:
            out.append(ys[0])
            continue
        if lx >= xs[-1]:
            out.append(ys[-1])
            continue
        while j + 1 < len(xs) and xs[j + 1] < lx:
            j += 1
        t = (lx - xs[j]) / max(xs[j + 1] - xs[j], 1e-12)
        out.append(ys[j] + t * (ys[j + 1] - ys[j]))
    return out


def fit_curve_to_5band(freqs: Sequence[float], target_db: Sequence[float]) -> FitResult:
    if len(freqs) != len(target_db) or len(freqs) < 2:
        raise ValueError("Target EQ curve needs at least 2 frequency points")
    grid = _log_grid(120, 25.0, 16000.0)
    targets = _interp_log(freqs, target_db, grid)
    weights = [a_weight(f) for f in grid]
    basis = [[rbj_mag_db(f, fc, q, 1.0, kind) for f in grid] for fc, q, kind in _SENNHEISER_5BANDS]

    g = [0.0] * 5
    offset = 0.0
    w_sum = sum(weights)
    for _ in range(120):
        offset = sum(
            w * (t - sum(g[k] * basis[k][i] for k in range(5)))
            for i, (w, t) in enumerate(zip(weights, targets))
        ) / w_sum
        for k in range(5):
            bk = basis[k]
            num = sum(
                w * bk[i] * (t - offset - sum(g[j] * basis[j][i] for j in range(5) if j != k))
                for i, (w, t) in enumerate(zip(weights, targets))
            )
            den = sum(w * bk[i] * bk[i] for i, w in enumerate(weights))
            g[k] = max(-6.0, min(6.0, num / max(den, 1e-12)))

    rounded = validate_gains([round(x, 1) for x in g])
    preds = [
        offset
        + sum(rbj_mag_db(f, fc, q, gk, kind) for (fc, q, kind), gk in zip(_SENNHEISER_5BANDS, rounded))
        for f in grid
    ]
    wrms = math.sqrt(sum(w * (p - t) ** 2 for w, p, t in zip(weights, preds, targets)) / w_sum)
    return FitResult(gains_db=rounded, offset_db=round(offset, 2), wrms_db=round(wrms, 2))


def sanitize_suggested_name(raw: str, max_len: int = MAX_NAME_LENGTH) -> str:
    cleaned_chars: List[str] = []
    for ch in str(raw).replace("_", " ").replace("-", " "):
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Cn", "Zl", "Zp") or cat == "Zs":
            cleaned_chars.append(" ")
        else:
            cleaned_chars.append(ch)
    collapsed = " ".join("".join(cleaned_chars).split())
    trimmed = collapsed[:max_len].strip()
    if not trimmed:
        return "Imported EQ"
    try:
        return validate_profile_name(trimmed, max_len=max_len)
    except ValueError:
        return "Imported EQ"


def _parse_easyeffects_json(data: dict, fallback_name: str) -> Optional[ImportResult]:
    out = data.get("output")
    if not isinstance(out, dict):
        return None
    eq_block = None
    for k, v in out.items():
        if str(k).startswith("equalizer") and isinstance(v, dict):
            eq_block = v
            break
    if eq_block is None:
        return None

    filters: List[Tuple[str, float, float, float]] = []
    for k, v in eq_block.items():
        if not str(k).startswith("band") or not isinstance(v, dict):
            continue
        if v.get("mute", False):
            continue
        freq = float(v.get("frequency", 0.0))
        gain = float(v.get("gain", 0.0))
        q = float(v.get("q", 1.0))
        raw_type = str(v.get("type", "Bell")).lower()
        if "low" in raw_type:
            kind = "LS"
        elif "high" in raw_type:
            kind = "HS"
        else:
            kind = "PK"
        if freq > 0.0:
            filters.append((kind, freq, q, gain))

    if not filters:
        raise ValueError("EasyEffects preset has no active EQ bands")

    grid = _log_grid(120, 25.0, 16000.0)
    curve = [sum(rbj_mag_db(f, fc, q, g, kind) for kind, fc, q, g in filters) for f in grid]
    fit = fit_curve_to_5band(grid, curve)
    return ImportResult(
        profiles=[SoundProfile(name=fallback_name, gains_db=fit.gains_db, bass_boost=False)],
        source_format="EasyEffects JSON",
        fitted=True,
        wrms_db=fit.wrms_db,
        offset_db=fit.offset_db,
    )


def _parse_native_json(data: object, fallback_name: str) -> Optional[ImportResult]:
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("profiles"), list):
        profiles: List[SoundProfile] = []
        for item in data["profiles"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid profile entry in JSON")
            name = validate_profile_name(str(item.get("name", "")), max_len=MAX_NAME_LENGTH)
            gains = validate_gains(item.get("gains_db", []))
            bass = bool(item.get("bass_boost", False))
            profiles.append(SoundProfile(name=name, gains_db=gains, bass_boost=bass, builtin=False))
        if not profiles:
            raise ValueError("JSON file contains no profiles")
        return ImportResult(profiles=profiles, source_format="ACCENTUM Plus JSON", fitted=False)

    if isinstance(data.get("gains_db"), list):
        name = validate_profile_name(str(data.get("name", fallback_name)), max_len=MAX_NAME_LENGTH)
        gains = validate_gains(data["gains_db"])
        bass = bool(data.get("bass_boost", False))
        return ImportResult(
            profiles=[SoundProfile(name=name, gains_db=gains, bass_boost=bass, builtin=False)],
            source_format="ACCENTUM Plus JSON",
            fitted=False,
        )
    return None


def _parse_graphic_eq(text: str, fallback_name: str) -> Optional[ImportResult]:
    for line in text.splitlines():
        s = line.strip()
        if s.lower().startswith("graphiceq:"):
            body = s.split(":", 1)[1]
            freqs: List[float] = []
            gains: List[float] = []
            for part in body.split(";"):
                tokens = part.strip().split()
                if len(tokens) == 2:
                    freqs.append(float(tokens[0]))
                    gains.append(float(tokens[1]))
            if len(freqs) < 2:
                raise ValueError("GraphicEQ line contains fewer than 2 points")
            fit = fit_curve_to_5band(freqs, gains)
            return ImportResult(
                profiles=[SoundProfile(name=fallback_name, gains_db=fit.gains_db, bass_boost=False)],
                source_format="AutoEq GraphicEQ",
                fitted=True,
                wrms_db=fit.wrms_db,
                offset_db=fit.offset_db,
            )
    return None


def _parse_apo_parametric(text: str, fallback_name: str) -> Optional[ImportResult]:
    filters: List[Tuple[str, float, float, float]] = []
    for line in text.splitlines():
        m = _APO_FILTER_RE.match(line)
        if not m:
            continue
        kind_raw, fc_s, gain_s, q_s = m.groups()
        kind = kind_raw.upper()[:2]
        fc = float(fc_s)
        gain = float(gain_s)
        q = float(q_s) if q_s else (0.707 if kind in ("LS", "HS") else 1.41)
        filters.append((kind, fc, q, gain))
    if not filters:
        return None
    grid = _log_grid(120, 25.0, 16000.0)
    curve = [sum(rbj_mag_db(f, fc, q, g, kind) for kind, fc, q, g in filters) for f in grid]
    fit = fit_curve_to_5band(grid, curve)
    return ImportResult(
        profiles=[SoundProfile(name=fallback_name, gains_db=fit.gains_db, bass_boost=False)],
        source_format="EqualizerAPO / AutoEq Parametric",
        fitted=True,
        wrms_db=fit.wrms_db,
        offset_db=fit.offset_db,
    )


def _parse_autoeq_csv(text: str, fallback_name: str) -> Optional[ImportResult]:
    lines = text.splitlines()
    if not lines:
        return None
    reader = csv.DictReader(lines)
    if not reader.fieldnames or "frequency" not in reader.fieldnames or "equalization" not in reader.fieldnames:
        return None
    freqs: List[float] = []
    targets: List[float] = []
    for row in reader:
        f = float(row["frequency"])
        t = float(row["equalization"])
        if 20.0 <= f <= 20000.0:
            freqs.append(f)
            targets.append(t)
    if len(freqs) < 2:
        raise ValueError("AutoEq CSV has insufficient frequency points")
    fit = fit_curve_to_5band(freqs, targets)
    return ImportResult(
        profiles=[SoundProfile(name=fallback_name, gains_db=fit.gains_db, bass_boost=False)],
        source_format="AutoEq CSV",
        fitted=True,
        wrms_db=fit.wrms_db,
        offset_db=fit.offset_db,
    )


def import_eq_file(path: Path) -> ImportResult:
    """Parse native JSON, EasyEffects JSON, AutoEq GraphicEQ/ParametricEQ/CSV into 5-band SoundProfiles."""
    text = path.read_text(encoding="utf-8")
    fallback_name = sanitize_suggested_name(path.stem)

    if path.suffix.lower() == ".json" or text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON file: {exc}") from exc
        if (native := _parse_native_json(data, fallback_name)) is not None:
            return native
        if isinstance(data, dict) and (ee := _parse_easyeffects_json(data, fallback_name)) is not None:
            return ee
        raise ValueError("Unsupported JSON format (expected ACCENTUM Plus or EasyEffects EQ JSON)")

    if (gfx := _parse_graphic_eq(text, fallback_name)) is not None:
        return gfx
    if (apo := _parse_apo_parametric(text, fallback_name)) is not None:
        return apo
    if (csv_res := _parse_autoeq_csv(text, fallback_name)) is not None:
        return csv_res

    raise ValueError(
        "Unrecognized EQ format. Supported: ACCENTUM Plus JSON, EasyEffects JSON, AutoEq GraphicEQ/ParametricEQ/CSV."
    )


def export_profiles_json(path: Path, profiles: Sequence[SoundProfile]) -> None:
    if not profiles:
        raise ValueError("No profiles to export")
    validated = []
    for p in profiles:
        name = validate_profile_name(p.name, max_len=MAX_NAME_LENGTH)
        gains = validate_gains(p.gains_db)
        validated.append(
            {
                "name": name,
                "gains_db": list(gains),
                "bass_boost": bool(p.bass_boost),
            }
        )
    payload: Dict[str, object] = {
        "format": "accentum-plus-profiles",
        "version": 1,
        "profiles": validated,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
