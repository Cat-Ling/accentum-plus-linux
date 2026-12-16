"""Local Sound Profile store (built-in presets + user-created profiles)."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .config import CONFIG_DIR
from .protocol import validate_profile_name

PROFILES_PATH = CONFIG_DIR / "profiles.json"
MAX_NAME_LENGTH = 40
_FILE_VERSION = 1


@dataclass(frozen=True)
class SoundProfile:
    name: str
    gains_db: Tuple[float, ...]
    bass_boost: bool = False
    builtin: bool = False

    def matches(self, gains_db: Sequence[float], bass_boost: bool) -> bool:
        if len(gains_db) != len(self.gains_db) or bool(bass_boost) != self.bass_boost:
            return False
        return all(round(a, 1) == round(b, 1) for a, b in zip(self.gains_db, gains_db))


BUILTIN_PROFILES: Tuple[SoundProfile, ...] = (
    SoundProfile("Neutral", (0.0, 0.0, 0.0, 0.0, 0.0), bass_boost=False, builtin=True),
    SoundProfile("Rock", (2.0, 0.5, -0.5, 1.5, 2.5), bass_boost=False, builtin=True),
    SoundProfile("Pop", (1.5, 2.5, 1.0, 0.5, 1.5), bass_boost=False, builtin=True),
    SoundProfile("Dance", (3.5, 1.5, -0.5, 1.5, 3.0), bass_boost=False, builtin=True),
    SoundProfile("Hip Hop", (4.0, 2.0, 0.0, 1.0, 2.0), bass_boost=False, builtin=True),
    SoundProfile("Classical", (-0.5, 0.0, 0.5, 1.5, 2.5), bass_boost=False, builtin=True),
    SoundProfile("Movie", (3.0, 1.0, 0.5, 2.0, 2.5), bass_boost=False, builtin=True),
)


def validate_gains(
    gains_db: Sequence[float],
    band_count: int = 5,
    min_db: float = -6.0,
    max_db: float = 6.0,
) -> Tuple[float, ...]:
    if len(gains_db) != band_count:
        raise ValueError(f"Expected {band_count} EQ bands, got {len(gains_db)}")
    cleaned: List[float] = []
    for idx, g in enumerate(gains_db):
        if isinstance(g, bool) or not isinstance(g, (int, float)) or not math.isfinite(g):
            raise ValueError(f"Band {idx} gain must be a finite number")
        if g < min_db - 1e-6 or g > max_db + 1e-6:
            raise ValueError(f"Band {idx} gain {g} dB out of range [{min_db}, {max_db}]")
        cleaned.append(round(float(g), 1))
    return tuple(cleaned)


class ProfileStore:
    """Persists user-created EQ + Bass Boost profiles atomically with strict validation."""

    def __init__(self, path: Path = PROFILES_PATH) -> None:
        self._path = path
        self._user_profiles: List[SoundProfile] = []
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        if not self._path.exists():
            self._user_profiles = []
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("profiles"), list):
                raise ValueError("Invalid profiles file structure")
            loaded: List[SoundProfile] = []
            seen_lower = {p.name.lower() for p in BUILTIN_PROFILES}
            for item in raw["profiles"]:
                if not isinstance(item, dict):
                    continue
                name = validate_profile_name(str(item.get("name", "")), max_len=MAX_NAME_LENGTH)
                if name.lower() in seen_lower:
                    continue
                gains = validate_gains(item.get("gains_db", []))
                bass = bool(item.get("bass_boost", False))
                seen_lower.add(name.lower())
                loaded.append(SoundProfile(name=name, gains_db=gains, bass_boost=bass, builtin=False))
            self._user_profiles = loaded
        except Exception:
            backup = self._path.with_suffix(".json.corrupt")
            try:
                os.replace(self._path, backup)
            except OSError:
                pass
            self._user_profiles = []

    def _write(self, profiles: List[SoundProfile]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload: Dict[str, object] = {
            "version": _FILE_VERSION,
            "profiles": [
                {
                    "name": p.name,
                    "gains_db": list(p.gains_db),
                    "bass_boost": p.bass_boost,
                }
                for p in profiles
            ],
        }
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._path)

    def all_profiles(self) -> List[SoundProfile]:
        return [*BUILTIN_PROFILES, *self._user_profiles]

    def user_profiles(self) -> List[SoundProfile]:
        return list(self._user_profiles)

    def find(self, name: str) -> Optional[SoundProfile]:
        key = name.strip().lower()
        if not key:
            return None
        for p in self.all_profiles():
            if p.name.lower() == key:
                return p
        return None

    def find_matching(self, gains_db: Sequence[float], bass_boost: bool) -> Optional[SoundProfile]:
        for p in self._user_profiles:
            if p.matches(gains_db, bass_boost):
                return p
        for p in BUILTIN_PROFILES:
            if p.matches(gains_db, bass_boost):
                return p
        return None

    def save(
        self,
        name: str,
        gains_db: Sequence[float],
        bass_boost: bool = False,
    ) -> SoundProfile:
        cleaned_name = validate_profile_name(name, max_len=MAX_NAME_LENGTH)
        if any(p.name.lower() == cleaned_name.lower() for p in BUILTIN_PROFILES):
            raise ValueError(f"'{cleaned_name}' is a built-in profile and cannot be overwritten")
        cleaned_gains = validate_gains(gains_db)
        profile = SoundProfile(
            name=cleaned_name,
            gains_db=cleaned_gains,
            bass_boost=bool(bass_boost),
            builtin=False,
        )
        updated: List[SoundProfile] = []
        replaced = False
        for existing in self._user_profiles:
            if existing.name.lower() == cleaned_name.lower():
                updated.append(profile)
                replaced = True
            else:
                updated.append(existing)
        if not replaced:
            updated.append(profile)
        self._write(updated)
        self._user_profiles = updated
        return profile

    def rename(self, old_name: str, new_name: str) -> SoundProfile:
        old_key = validate_profile_name(old_name, max_len=MAX_NAME_LENGTH).lower()
        if any(p.name.lower() == old_key for p in BUILTIN_PROFILES):
            raise ValueError("Built-in profiles cannot be renamed")
        cleaned_new = validate_profile_name(new_name, max_len=MAX_NAME_LENGTH)
        new_key = cleaned_new.lower()
        if any(p.name.lower() == new_key for p in BUILTIN_PROFILES):
            raise ValueError(f"'{cleaned_new}' is a built-in profile name")

        target_idx = None
        for idx, p in enumerate(self._user_profiles):
            if p.name.lower() == old_key:
                target_idx = idx
            elif p.name.lower() == new_key:
                raise ValueError(f"Profile '{cleaned_new}' already exists")
        if target_idx is None:
            raise ValueError(f"User profile '{old_name}' not found")

        old = self._user_profiles[target_idx]
        renamed = SoundProfile(
            name=cleaned_new,
            gains_db=old.gains_db,
            bass_boost=old.bass_boost,
            builtin=False,
        )
        updated = list(self._user_profiles)
        updated[target_idx] = renamed
        self._write(updated)
        self._user_profiles = updated
        return renamed

    def delete(self, name: str) -> bool:
        key = name.strip().lower()
        if not key:
            return False
        if any(p.name.lower() == key for p in BUILTIN_PROFILES):
            raise ValueError("Built-in profiles cannot be deleted")
        updated = [p for p in self._user_profiles if p.name.lower() != key]
        if len(updated) == len(self._user_profiles):
            return False
        self._write(updated)
        self._user_profiles = updated
        return True


def resolve_reset_target(
    store: ProfileStore,
    gains_db: Sequence[float],
    bass_boost: bool,
    session_base_name: Optional[str],
) -> Optional[SoundProfile]:
    """Return the profile Reset should revert to, or None if already matching a profile."""
    if store.find_matching(gains_db, bass_boost) is not None:
        return None
    if session_base_name:
        base = store.find(session_base_name)
        if base is not None:
            return base
    return store.find("Neutral") or BUILTIN_PROFILES[0]
