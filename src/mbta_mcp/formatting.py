"""Human-readable rendering of departures and alerts.

Tools return short plain-text lines rather than raw JSON: models read them reliably,
they cost a fraction of the tokens, and the relative times ("in 4 min") are already
computed so the model never has to do timezone arithmetic.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .models import Alert, Departure, Route

BOSTON = ZoneInfo("America/New_York")


def now_boston() -> datetime:
    return datetime.now(BOSTON)


def clock(t: datetime) -> str:
    """'3:07 PM' in Boston time."""
    return t.astimezone(BOSTON).strftime("%-I:%M %p")


def relative(t: datetime, now: datetime) -> str:
    """'now', 'in 4 min', 'in 1 hr 5 min'."""
    seconds = (t - now).total_seconds()
    if seconds < 30:
        return "now"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"in {minutes} min"
    hours, mins = divmod(minutes, 60)
    return f"in {hours} hr {mins} min" if mins else f"in {hours} hr"


def when(dep: Departure, now: datetime) -> str:
    """The time part of a departure line, preferring the MBTA's own status text.

    Subway predictions often carry a status like 'Boarding' or 'Stopped 2 stops away'
    instead of (or more accurately than) a timestamp; riders see the same text on the
    platform countdown signs, so we surface it verbatim.
    """
    if dep.cancelled:
        return f"CANCELLED (was {clock(dep.time)})" if dep.time else "CANCELLED"
    if dep.time is None:
        return dep.status or "time unknown"
    text = f"{relative(dep.time, now)} ({clock(dep.time)})"
    if dep.status and dep.status.lower() not in ("on time", "scheduled"):
        text = f"{dep.status} · {text}"
    elif dep.status:
        text = f"{text}, {dep.status.lower()}"
    if not dep.realtime:
        text += " [scheduled]"
    return text


def departure_detail(dep: Departure, route: Route | None, now: datetime) -> str:
    """'Braintree: in 4 min (3:27 PM) · Track 2'."""
    dest = dep.headsign or (route.direction_label(dep.direction_id) if route else "")
    track = f" · {dep.platform_name}" if dep.platform_name and _is_track(dep.platform_name) else ""
    return f"{dest}: {when(dep, now)}{track}"


def _is_track(platform_name: str) -> bool:
    # Commuter rail platforms are named "Track 3"; subway platforms are named by
    # direction ("Alewife"), which would just repeat the headsign.
    return platform_name.lower().startswith(("track", "platform", "gate"))


_EFFECT_LABELS = {
    "SHUTTLE": "Shuttle buses",
    "SUSPENSION": "Suspension",
    "DELAY": "Delays",
    "DETOUR": "Detour",
    "STOP_CLOSURE": "Stop closed",
    "STATION_CLOSURE": "Station closed",
    "STOP_MOVED": "Stop moved",
    "STOP_SHOVELING": "Snow",
    "SERVICE_CHANGE": "Service change",
    "TRACK_CHANGE": "Track change",
    "ELEVATOR_CLOSURE": "Elevator out",
    "ESCALATOR_CLOSURE": "Escalator out",
    "ACCESS_ISSUE": "Accessibility issue",
    "PARKING_CLOSURE": "Parking",
    "CANCELLATION": "Cancellation",
    "SCHEDULE_CHANGE": "Schedule change",
}


def effect_label(effect: str) -> str:
    return _EFFECT_LABELS.get(effect, effect.replace("_", " ").title())


def alert_line(alert: Alert, now: datetime, verbose: bool = False) -> str:
    label = effect_label(alert.effect)
    line = f"- [{label}, severity {alert.severity}/10] {alert.header}"
    until = _active_until(alert, now)
    if until:
        line += f" (until {until})"
    if verbose and alert.description:
        desc = " ".join(alert.description.split())
        line += f"\n  {desc[:400]}{'…' if len(desc) > 400 else ''}"
    return line


def _active_until(alert: Alert, now: datetime) -> str | None:
    for start, end in alert.active_period:
        if (start is None or start <= now) and end and end > now:
            if end.astimezone(BOSTON).date() == now.astimezone(BOSTON).date():
                return clock(end)
            return end.astimezone(BOSTON).strftime("%a %b %-d, ") + clock(end)
    return None
