"""Desktop D-Bus notifications and battery threshold hysteresis."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import dbus

from .config import AppConfig


@dataclass(frozen=True)
class NotificationMessage:
    summary: str
    body: str
    icon: str
    urgency: int  # 0=low, 1=normal, 2=critical


def send_dbus_notification(msg: NotificationMessage, app_name: str = "ACCENTUM Plus") -> None:
    bus = dbus.SessionBus()
    proxy = bus.get_object("org.freedesktop.Notifications", "/org/freedesktop/Notifications")
    iface = dbus.Interface(proxy, "org.freedesktop.Notifications")
    iface.Notify(
        app_name,
        dbus.UInt32(0),
        msg.icon,
        msg.summary,
        msg.body,
        dbus.Array([], signature="s"),
        dbus.Dictionary({"urgency": dbus.Byte(msg.urgency)}, signature="sv"),
        dbus.Int32(-1),
    )


class BatteryNotifier:
    """Tracks battery alerts with hysteresis so thresholds fire once per discharge/charge cycle."""

    def __init__(self, sender: Callable[[NotificationMessage], None] = send_dbus_notification) -> None:
        self._sender = sender
        self._low_sent = False
        self._critical_sent = False
        self._full_sent = False

    def reset(self) -> None:
        self._low_sent = False
        self._critical_sent = False
        self._full_sent = False

    def evaluate(
        self,
        battery_percent: Optional[int],
        charging: bool,
        config: AppConfig,
        battery_protection: bool = False,
    ) -> Optional[NotificationMessage]:
        if battery_percent is None or not config.notifications_enabled:
            return None

        low = config.low_battery_threshold
        crit = min(config.critical_battery_threshold, low)
        full_target = 80 if battery_protection else 100

        if charging:
            self._low_sent = False
            self._critical_sent = False
            if config.notify_full_charge and battery_percent >= full_target and not self._full_sent:
                self._full_sent = True
                msg = NotificationMessage(
                    summary=f"ACCENTUM Plus charged ({battery_percent}%)",
                    body="Battery protection target reached." if battery_protection else "Headphones are fully charged.",
                    icon="battery-level-100-charged-symbolic",
                    urgency=1,
                )
                self._sender(msg)
                return msg
            if battery_percent <= full_target - 3:
                self._full_sent = False
            return None

        self._full_sent = False
        if battery_percent >= low + 5:
            self._low_sent = False
        if battery_percent >= crit + 5:
            self._critical_sent = False

        if battery_percent <= crit and not self._critical_sent:
            self._critical_sent = True
            self._low_sent = True
            msg = NotificationMessage(
                summary=f"ACCENTUM Plus battery critical ({battery_percent}%)",
                body="Plug in the headphones soon to avoid shutdown.",
                icon="battery-level-0-symbolic",
                urgency=2,
            )
            self._sender(msg)
            return msg

        if battery_percent <= low and not self._low_sent:
            self._low_sent = True
            msg = NotificationMessage(
                summary=f"ACCENTUM Plus battery low ({battery_percent}%)",
                body=f"Battery dropped to {battery_percent}%.",
                icon="battery-caution-symbolic",
                urgency=1,
            )
            self._sender(msg)
            return msg

        return None

    def notify_connection_change(self, connected: bool, name: str, config: AppConfig) -> None:
        if not config.notifications_enabled or not config.notify_connection:
            return
        if connected:
            self._sender(
                NotificationMessage(
                    summary=f"{name} connected",
                    body="GAIA control link ready.",
                    icon="audio-headphones-symbolic",
                    urgency=0,
                )
            )
        else:
            self._sender(
                NotificationMessage(
                    summary=f"{name} disconnected",
                    body="Bluetooth link closed.",
                    icon="audio-headphones-symbolic",
                    urgency=0,
                )
            )

    def send_test(self, battery_percent: Optional[int]) -> None:
        pct = f"{battery_percent}%" if battery_percent is not None else "unknown"
        self._sender(
            NotificationMessage(
                summary="ACCENTUM Plus battery alert test",
                body=f"Current battery level: {pct}.",
                icon="battery-caution-symbolic",
                urgency=1,
            )
        )
