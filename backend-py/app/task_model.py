"""The model is chosen once for a task and held to its end (the owner, 2027-01-01: «чтобы микроагент держал модель пока решается
задача»). Every change of model in a session writes its whole context to the cache again at the new model's price: half of
what Caroline spent over three days went into such switches.

hold_of(tab) answers what the ladder (chat_session_mixins/ladder.py) asks at every turn: which task this session works on
and so which model it stands on. Nothing said inside the task changes it -- not a check, a note, a report, a clarification.
It may be raised once, to the strongest model allowed, when the executor plainly fails.

The dialogue of a tab is held too: it talks, hands tasks out and accepts them on one model. It goes up when it is to accept
work made on a stronger one, and never comes down by itself."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app import claude_ladder, product_role, pseudo_tab, tab_profile, task_cards
from app import workspace_dir as _ws
from app.logging_setup import log_event


# The first words of every note app/task_executors.py gives to the dialogue about a task (a result to accept, a question).
NOTE_HEADER = "[Your tasks]"
_ID = re.compile(r"\btk-[0-9a-f]{10}\b")


def enabled(tab_id: str | None) -> bool:
    """Tasks are the secretary's way of work. Not in the Ferret constructor: there a turn goes only on the person's word and
    spends their money, and a game is made in one session."""
    return not tab_profile.is_constructor(pseudo_tab.real_tab_id_from_pseudo(tab_id or "1")) and product_role.self_resume_applies(tab_id)


class CardHold:
    """The model of a task, kept in its card."""

    def __init__(self, card_id: str) -> None:
        self.key = card_id

    def _card(self) -> dict[str, Any]:
        return task_cards.load(self.key) or {}

    def level(self) -> str:
        return self._card().get("level") or "strong"

    def rest(self, cold: bool) -> None:
        """A task's model stands to its end, however long it rests."""

    def model(self, mode: str) -> str | None:
        card = self._card()
        return card.get("model") if card.get("modelMode") == mode else None

    def raised(self, mode: str) -> bool:
        card = self._card()
        return bool(card.get("raised")) and card.get("modelMode") == mode

    def keep(self, mode: str, model: str, raised: str = "") -> None:
        fields: dict[str, Any] = {"model": model, "modelMode": mode}
        if raised:
            fields["raised"] = {"at": task_cards.now_iso(), "why": raised[:300]}
        elif self._card().get("modelMode") != mode:
            fields["raised"] = None          # another ladder: the task moved to another mode
        task_cards.change(self.key, **fields)


class DialogueHold:
    """The model of a tab's dialogue, kept per tab, so a restart of its session goes on with the same one."""

    def __init__(self, tab_id: str) -> None:
        self.key = f"dialogue-{tab_id}"
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tab_id)
        self._path = Path(_ws.WORKSPACE_DIR) / task_cards.ROOT / f"_dialogue-{safe}.json"

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def level(self) -> str:
        return "strong"

    def rest(self, cold: bool) -> None:
        """Raised for an acceptance, it goes back when that costs nothing: the cache has gone cold, so the next turn writes
        the context anew on any model."""
        if cold and self._load().get("up"):
            self.forget()

    def forget(self) -> None:
        self._path.unlink(missing_ok=True)

    def model(self, mode: str) -> str | None:
        data = self._load()
        return data.get("model") if data.get("mode") == mode else None

    def raised(self, mode: str) -> bool:
        data = self._load()
        return bool(data.get("raised")) and data.get("mode") == mode

    def keep(self, mode: str, model: str, raised: str = "") -> None:
        data = self._load()
        same = data.get("mode") == mode
        keep_raised = data.get("raised") if same else None
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps({"mode": mode, "model": model, "raised": raised[:300] or keep_raised,
                                          "up": bool(same and data.get("model"))}, ensure_ascii=False) + "\n",
                              encoding="utf-8")


def card_of_tab(tab_id: str | None) -> dict[str, Any] | None:
    """The task the session of this (background) tab works on: a temporary executor's own, or the one its agent has now."""
    if not tab_id or not pseudo_tab.is_pseudo_tab_id(tab_id):
        return None
    activity = pseudo_tab.activity_id_from_pseudo(tab_id)
    if task_cards.is_task_activity(activity):
        return task_cards.load(activity)
    from app import akinakes_agents

    if akinakes_agents.is_agent_activity(activity):
        rec = akinakes_agents.load(activity)
        return task_cards.load(rec.get("task") or "") if rec else None
    return None


def hold_of(tab_id: str, headless: bool = False) -> "CardHold | DialogueHold | None":
    """None: this session's model is not held (a reminder's one turn, a messenger channel, the constructor)."""
    if not enabled(tab_id):
        return None
    if pseudo_tab.is_pseudo_tab_id(tab_id):
        card = card_of_tab(tab_id)
        return CardHold(card["id"]) if card else None
    return None if headless else DialogueHold(tab_id)


def is_note(text: str) -> bool:
    return NOTE_HEADER in (text or "")


def floor_of_note(text: str, mode: str, rungs: tuple[str, ...]) -> int:
    """Work is accepted on a model no weaker than the one it was made on: the rung of a note's task, 0 for any other turn."""
    found = _ID.search(text) if is_note(text) else None
    card = task_cards.load(found.group(0)) if found else None
    if card is None or card["state"] != task_cards.ACCEPTANCE:
        return 0
    made_on = claude_ladder.rung_index(card.get("model"), rungs) if card.get("modelMode") == mode else None
    return made_on if made_on is not None else task_cards.rung_of(card.get("level") or "strong", len(rungs))


def rungs_for_turn(hold: "CardHold | DialogueHold", mode: str, rungs: tuple[str, ...], floor: int) -> tuple[str, ...]:
    """The ladder of this turn: the held model alone, or with the strongest above it while the one raise is not spent. The
    first turn of the task settles the model."""
    held = claude_ladder.rung_index(hold.model(mode), rungs)
    top = len(rungs) - 1
    place = min(max(task_cards.rung_of(hold.level(), len(rungs)) if held is None else held, floor), top)
    if held != place:
        hold.keep(mode, rungs[place])
        log_event("engine", "task_model_held", key=hold.key, mode=mode, model=rungs[place], was=rungs[held] if held is not None else None)
    if place == top or hold.raised(mode):
        return (rungs[place],)
    return (rungs[place], rungs[top])
