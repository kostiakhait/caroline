"""The owner's settings: every timing of Caroline's behaviour the owner may want otherwise, with its default, changed
in the dialogue (owner's order, 2026-12-02: "не захардкожено каких-то параметров типа периодичности отчетов, а дефолты
могут быть переопределены пользователем в диалоге").

One registry (SETTINGS): a key, its default, what it is, and how a value is read. The code reads a setting with get()
at the moment it uses it, so a change takes effect without a restart. The model reads and changes them with the tools
settings_list / settings_set / settings_reset (app/plugins/owner_settings_plugin.py). Stored in owner_settings.json
(mirrored to Notes like the other settings); a few live in an older store of their own and are reached through it.

Not here, on purpose: timeouts, retries, watchdogs, the voice narration's timing -- the mechanics of keeping
Caroline working, which no owner asks about. The reports themselves are reminders, whose schedule the owner changes in
the dialogue already (update_reminder)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from app.logging_setup import log_event


def _minutes_list(value: Any) -> list[int]:
    items = value if isinstance(value, list) else [v for v in str(value).replace(";", ",").split(",")]
    out = sorted({int(float(str(v).strip())) for v in items if str(v).strip()}, reverse=True)
    if not out or any(m < 0 or m > 7 * 24 * 60 for m in out):
        raise ValueError("a list of minutes, each 0 to 10080, e.g. 60, 15")
    return out


def _hhmm(value: Any) -> str:
    hours, minutes = (int(p) for p in str(value).strip().split(":"))
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError("a time HH:MM, 00:00 to 23:59")
    return f"{hours:02d}:{minutes:02d}"


def _choice(*options: str) -> Callable[[Any], str]:
    def parse(value: Any) -> str:
        text = str(value).strip().lower()
        if text not in options:
            raise ValueError("one of: " + ", ".join(options))
        return text
    return parse


def _yes_no(value: Any) -> bool:
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1", "да"):
        return True
    if text in ("false", "no", "off", "0", "нет"):
        return False
    raise ValueError("yes or no")


def _opt_hhmm(value: Any) -> str:
    return "" if not str(value).strip() else _hhmm(value)


def _addresses(value: Any) -> list[str]:
    items = value if isinstance(value, list) else str(value).replace(";", ",").split(",")
    return sorted({str(v).strip().lower() for v in items if "@" in str(v)})


def _number(low: float, high: float) -> Callable[[Any], float]:
    def parse(value: Any) -> float:
        number = float(str(value).strip().replace(",", "."))
        if not low <= number <= high:
            raise ValueError(f"a number from {low:g} to {high:g}")
        return int(number) if number == int(number) else number
    return parse


def _schedule(value: Any) -> list[list[int]]:
    """[[every N minutes, how many times], ...] -- also "5x12, 15x24"."""
    if isinstance(value, str):
        value = [[int(a), int(b)] for a, b in (part.strip().lower().split("x") for part in value.split(",") if part.strip())]
    out = [[int(every), int(times)] for every, times in value]
    if not out or any(every < 1 or times < 1 for every, times in out):
        raise ValueError('phases "every N minutes x how many times", e.g. 5x12, 15x24')
    return out


@dataclass(frozen=True)
class Setting:
    key: str
    default: Any                       # a value, or a callable giving it (a constant other code still owns)
    unit: str
    what: str
    parse: Callable[[Any], Any]
    store: tuple[Callable[[str], Any], Callable[[str, Any], None]] | None = None   # (read, write) of an older store

    def default_value(self) -> Any:
        return self.default() if callable(self.default) else self.default


def _notification(name: str) -> tuple[Callable[[str], Any], Callable[[str, Any], None]]:
    from app import notification_policy as np

    setters = {"digest_minutes": np.set_digest_minutes, "question_reminder_minutes": np.set_question_reminder_minutes}
    return (lambda ws: np.load(ws)[name], lambda ws, v: setters[name](ws, int(v)))


def _batch_default() -> float:
    from app import notification_policy
    return notification_policy.BATCH_WINDOW_S


def _research_default() -> float:
    from app import web_research
    return web_research.RESEARCH_TIME_LIMIT_S


def _int(low: int, high: int) -> Callable[[Any], int]:
    def parse(value: Any) -> int:
        if isinstance(value, bool) or int(value) != float(value) or not low <= int(value) <= high:
            raise ValueError(f"a whole number from {low} to {high}")
        return int(value)
    return parse


SETTINGS: dict[str, Setting] = {s.key: s for s in (
    # The global hotkeys of a host that registers them (RoCat). Modifiers: Alt=1, Ctrl=2, Shift=4, Win=8; keys are Windows VK codes.
    Setting("hotkeys.modifiers", 3, "flags", "modifiers of the hotkey that shows or hides her panel (Alt=1, Ctrl=2, Shift=4, Win=8); default Ctrl+Alt", _int(1, 15)),
    Setting("hotkeys.virtual_key", 0x43, "VK code", "key of the hotkey that shows or hides her panel (a Windows virtual-key code); default C", _int(1, 254)),
    Setting("hotkeys.voice_modifiers", 6, "flags", "modifiers of the voice-recording hotkey; default Ctrl+Shift", _int(1, 15)),
    Setting("hotkeys.voice_virtual_key", 0x43, "VK code", "key of the voice-recording hotkey; default C", _int(1, 254)),
    Setting("calendar.reminder_minutes_before", [60, 15], "minutes",
            "when to remind of a calendar event that has no reminders of its own, in minutes before it starts",
            _minutes_list),
    Setting("calendar.digest_time", "08:00", "HH:MM", "the time of the morning digest of the day's events", _hhmm),
    Setting("calendar.check_every_minutes", 5, "minutes", "how often the connected calendars are read", _number(1, 120)),
    Setting("calendar.changes_ahead_days", 30, "days",
            "how far ahead added, moved and cancelled events are told", _number(1, 365)),
    Setting("mail.check_every_minutes", 5, "minutes",
            "how often the mailboxes are checked for new important letters (told at once)", _number(1, 240)),
    Setting("mail.reply_watch", [[5, 12], [15, 24]], "phases",
            "after she sends a letter, how she checks for the answer: every N minutes, so many times, phase after phase "
            "(default: every 5 minutes for an hour, then every 15 minutes for six hours)", _schedule),
    # RoCat's mail page (the page has no settings screen: the owner changes these in the dialogue)
    Setting("mail.notify", "all", "all|off", "whether the RoCat tray tells about each new letter (all) or not (off)", _choice("all", "off")),
    Setting("mail.quiet_from", "", "HH:MM", "start of the quiet hours of mail notifications (empty: none)", _opt_hhmm),
    Setting("mail.quiet_to", "", "HH:MM", "end of the quiet hours of mail notifications (empty: none)", _opt_hhmm),
    Setting("mail.muted_mailboxes", [], "addresses", "mailboxes whose new letters are not told by the RoCat tray", _addresses),
    Setting("mail.mark_read_on_open", True, "yes/no", "a letter opened in the RoCat mail page is marked read", _yes_no),
    Setting("mail.compact_list", False, "yes/no", "the RoCat mail page's list shows one line per letter, without the first words", _yes_no),
    Setting("mail.reading_below", False, "yes/no", "the RoCat mail page shows the open letter under the list, not beside it", _yes_no),
    Setting("mail.signature_in_replies", True, "yes/no", "the signature is put into replies too, not only into new letters", _yes_no),
    Setting("mail.undo_send_seconds", 8, "seconds", "how long a sent letter can still be taken back in the RoCat mail page", _number(0, 60)),
    Setting("mail.picture_senders", [], "addresses", "senders whose letters show pictures from the network without asking", _addresses),
    Setting("sms.check_every_minutes", 3, "minutes", "how often the texts on the owner's phone are read", _number(1, 240)),
    Setting("facebook.check_every_seconds", 90, "seconds", "how often Facebook is checked for news", _number(30, 24 * 3600)),
    Setting("linkedin.check_every_seconds", 120, "seconds", "how often LinkedIn is checked for news", _number(30, 24 * 3600)),
    Setting("conversations.follow_days", 14, "days",
            "for how long after she wrote to someone in the owner's name that person's answers are told to him", _number(1, 365)),
    Setting("notifications.digest_minutes", 30, "minutes",
            "how often messages collected for the digest are told in one message", _number(1, 24 * 60),
            store=_notification("digest_minutes")),
    Setting("notifications.question_reminder_minutes", 120, "minutes",
            "how often she reminds of a question of hers the owner has not answered", _number(1, 7 * 24 * 60),
            store=_notification("question_reminder_minutes")),
    Setting("notifications.group_seconds", _batch_default, "seconds",
            "messages of one chat that arrive within this time are told together", _number(0, 3600)),
    Setting("questions.remind_for_days", 7, "days",
            "for how long an unanswered question of hers is still reminded of", _number(1, 90)),
    Setting("greeting.after_absence_minutes", 60, "minutes",
            "she greets the owner when Caroline starts after he has been away at least this long", _number(0, 7 * 24 * 60)),
    Setting("narration.progress_every_seconds", 60, "seconds",
            "during a long task, how often she says what she is doing", _number(10, 3600)),
    Setting("web_research.time_limit_seconds", _research_default, "seconds", "the time one web research may take", _number(10, 1800)),
)}


def _path(workspace_dir: str) -> Path:
    return Path(workspace_dir) / "owner_settings.json"


def _load(workspace_dir: str) -> dict[str, Any]:
    try:
        data = json.loads(_path(workspace_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(workspace_dir: str, data: dict[str, Any]) -> None:
    path = _path(workspace_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    try:
        from app import settings_mirror
        settings_mirror.schedule_push(workspace_dir)
    except Exception:  # noqa: BLE001 -- the setting is kept locally all the same
        pass


def get(workspace_dir: str, key: str) -> Any:
    """The setting's value now: the owner's, else the default."""
    setting = SETTINGS[key]
    if setting.store is not None:
        try:
            return setting.store[0](workspace_dir)
        except Exception:  # noqa: BLE001
            return setting.default_value()
    stored = _load(workspace_dir).get(key)
    if stored is None:
        return setting.default_value()
    try:
        return setting.parse(stored)
    except (ValueError, TypeError):
        return setting.default_value()


def is_set(workspace_dir: str, key: str) -> bool:
    return SETTINGS[key].store is None and key in _load(workspace_dir)


def set_value(workspace_dir: str, key: str, value: Any) -> Any:
    """Stores the owner's value (checked); returns it as stored. KeyError: no such setting; ValueError: a bad value."""
    setting = SETTINGS[key]
    parsed = setting.parse(value)
    if setting.store is not None:
        setting.store[1](workspace_dir, parsed)
    else:
        data = _load(workspace_dir)
        data[key] = parsed
        _save(workspace_dir, data)
    log_event("engine", "owner_setting_set", key=key, value=parsed)
    return parsed


def reset(workspace_dir: str, key: str) -> Any:
    setting = SETTINGS[key]
    if setting.store is not None:
        setting.store[1](workspace_dir, setting.default_value())
    else:
        data = _load(workspace_dir)
        data.pop(key, None)
        _save(workspace_dir, data)
    log_event("engine", "owner_setting_reset", key=key)
    return setting.default_value()


def describe(workspace_dir: str) -> list[dict[str, Any]]:
    return [{"key": s.key, "value": get(workspace_dir, s.key), "default": s.default_value(), "unit": s.unit, "what": s.what}
            for s in SETTINGS.values()]
