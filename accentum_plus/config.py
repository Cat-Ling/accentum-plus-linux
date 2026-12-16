"""Atomic JSON configuration store for ACCENTUM Plus controller."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "accentum-plus"
CONFIG_PATH = CONFIG_DIR / "config.json"


@dataclass
class AppConfig:
    device_mac: str = ""
    notifications_enabled: bool = True
    low_battery_threshold: int = 20
    critical_battery_threshold: int = 10
    notify_full_charge: bool = False
    notify_connection: bool = False

    def normalized(self) -> AppConfig:
        low = max(5, min(50, int(self.low_battery_threshold)))
        crit = max(5, min(30, int(self.critical_battery_threshold)))
        if crit > low:
            crit = low
        return AppConfig(
            device_mac=str(self.device_mac).strip().upper(),
            notifications_enabled=bool(self.notifications_enabled),
            low_battery_threshold=low,
            critical_battery_threshold=crit,
            notify_full_charge=bool(self.notify_full_charge),
            notify_connection=bool(self.notify_connection),
        )


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Failed to read config {path}: {exc}") from exc
    if not isinstance(raw, dict):
        return AppConfig()
    defaults = AppConfig()
    return AppConfig(
        device_mac=str(raw.get("device_mac", defaults.device_mac)),
        notifications_enabled=bool(raw.get("notifications_enabled", defaults.notifications_enabled)),
        low_battery_threshold=int(raw.get("low_battery_threshold", defaults.low_battery_threshold)),
        critical_battery_threshold=int(raw.get("critical_battery_threshold", defaults.critical_battery_threshold)),
        notify_full_charge=bool(raw.get("notify_full_charge", defaults.notify_full_charge)),
        notify_connection=bool(raw.get("notify_connection", defaults.notify_connection)),
    ).normalized()


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> AppConfig:
    norm = cfg.normalized()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(asdict(norm), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)
    return norm
