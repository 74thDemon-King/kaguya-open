"""Local delivery settings for secretary initiatives (Milestone 9).

"Delivery" means only that ``kaguya secretary brief`` records an initiative as
shown, so it is not repeated while its evidence is unchanged. Nothing is sent
anywhere and nothing pops up: there are no system notifications yet.

Safe defaults (docs/SECRETARY.md):

- ``delivery``: ``off``. The brief is then a read-only view and records
  nothing; the owner turns delivery on with a confirmed command;
- ``quiet_hours``: ``22:00-07:00``. During quiet hours only urgent
  initiatives are delivered; the rest wait until the quiet hours end;
- ``minimum_urgency``: ``low``. Initiatives below it are not delivered;
- ``reminder_interval_hours``: ``24``. A shown initiative whose evidence has
  not changed is delivered again, as a reminder, only after this long;
- ``snooze_hours``: ``24``. The default length of a snooze with no time given.

Every change needs explicit confirmation and is audited with the old and new
value. Settings are never created or changed by anything else.
"""

from __future__ import annotations

import re
from datetime import datetime, time
from typing import Any, Dict, Optional, Tuple

from .audit import EventType, Outcome
from .errors import ConfirmationRequired, KaguyaError
from .store import locked

URGENCY = ("low", "normal", "high", "urgent")
DEFAULTS: Dict[str, Any] = {"delivery": False, "quiet_hours": "22:00-07:00",
                            "minimum_urgency": "low", "reminder_interval_hours": 24,
                            "snooze_hours": 24}
MAX_HOURS = 24 * 30
_HOURS = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")


class SettingsError(KaguyaError):
    """An invalid setting name or value."""


class DataDirectoryMissing(KaguyaError):
    """Kaguya never creates the data directory except through ``kaguya init``."""


def require_data_dir(store) -> None:
    if not store.data_dir.exists():
        raise DataDirectoryMissing(f"{store.data_dir} does not exist; nothing was written. "
                                   "Create it explicitly with: kaguya init")


def parse(name: str, value: str) -> Any:
    """Validate one setting from its text form. Raises SettingsError."""
    v = str(value).strip().lower()
    if name == "delivery":
        if v in ("on", "true", "yes", "enabled"):
            return True
        if v in ("off", "false", "no", "disabled"):
            return False
        raise SettingsError("delivery must be on or off")
    if name == "quiet_hours":
        if v in ("off", "none"):
            return "off"
        m = _HOURS.match(v)
        if not m or m.group(1, 2) == m.group(3, 4):
            raise SettingsError("quiet_hours must be HH:MM-HH:MM (24-hour, start and end "
                                "different) or off")
        return v
    if name == "minimum_urgency":
        if v not in URGENCY:
            raise SettingsError("minimum_urgency must be one of " + ", ".join(URGENCY))
        return v
    if name in ("reminder_interval_hours", "snooze_hours"):
        try:
            n = int(v)
        except ValueError:
            raise SettingsError(f"{name} must be a whole number of hours")
        if not 1 <= n <= MAX_HOURS:
            raise SettingsError(f"{name} must be between 1 and {MAX_HOURS}")
        return n
    raise SettingsError(f"unknown setting {name!r}; settings: " + ", ".join(DEFAULTS))


def show(value: Any) -> str:
    if value is True:
        return "on"
    if value is False:
        return "off"
    return str(value)


def load(store) -> Dict[str, Any]:
    """Current settings: the stored values over the safe defaults (invalid ones ignored)."""
    out = dict(DEFAULTS)
    for name, value in store.settings()["delivery"].items():
        if name in DEFAULTS:
            try:
                out[name] = parse(name, show(value))
            except SettingsError:
                pass  # a hand-edited bad value falls back to the safe default
    return out


def last_delivered(store) -> Optional[str]:
    return store.settings()["state"].get("last_delivered_at")


def in_quiet_hours(settings: Dict[str, Any], now: datetime) -> Tuple[bool, Optional[str]]:
    """(inside, end time). Uses the clock time of ``now`` in its own time zone."""
    qh = settings.get("quiet_hours", "off")
    if qh == "off":
        return False, None
    start_s, end_s = qh.split("-")
    start, end = time.fromisoformat(start_s), time.fromisoformat(end_s)
    t = now.time().replace(second=0, microsecond=0, tzinfo=None)
    inside = (start <= t < end) if start < end else (t >= start or t < end)
    return inside, end_s


class Settings:
    """The owner's confirmed changes to delivery settings."""

    def __init__(self, policy):
        self.policy = policy
        self.store = policy.store

    def current(self) -> Dict[str, Any]:
        return load(self.store)

    def change(self, name: str, value: str, confirmed: bool = False) -> Tuple[Any, Any]:
        """Change one setting. Returns (old, new). Needs confirmation; always audited."""
        require_data_dir(self.store)
        return self._change(name, value, confirmed)

    @locked
    def _change(self, name: str, value: str, confirmed: bool) -> Tuple[Any, Any]:
        try:
            new = parse(name, value)
        except SettingsError as exc:
            self.store.audit.append(EventType.SETTINGS_REFUSED, "system", Outcome.REFUSED,
                                    {"setting": name, "reason": str(exc)})
            raise
        if not confirmed:
            self.store.audit.append(EventType.SETTINGS_REFUSED, "system", Outcome.REFUSED,
                                    {"setting": name, "reason": "not confirmed"})
            raise ConfirmationRequired(f"changing {name} needs your confirmation "
                                       "(answer yes, or pass --yes)")
        old = load(self.store)[name]
        doc = self.store.settings()
        doc["delivery"][name] = new
        self.store.save_settings(doc["delivery"], doc["state"])
        self.store.audit.append(EventType.SETTINGS_CHANGED, "system", Outcome.SUCCESS,
                                {"setting": name, "from": old, "to": new})
        return old, new
