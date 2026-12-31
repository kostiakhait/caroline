"""A failed Codex turn (a rejected key: 401 from api.openai.com) is a status, never her reply: it is written to the
tab's transcript marked as an API error, so a replay of the history (the panel reopened) leaves it out, while her real
replies stay (owner's rule 2026-12-30; live 2026-12-31 on a phone: the raw 401 came back as a bubble on reopening)."""

import time
from pathlib import Path

from app.engines.codex_engine import CodexEngine, CodexOptions
from app.history import _extract_entries_from_jsonl
from claude_agent_sdk.types import AssistantMessage, TextBlock

RAW_401 = ("unexpected status 401 Unauthorized: Missing bearer or basic authentication in header, "
           "url: https://api.openai.com/v1/responses")


def test_a_failed_turn_is_not_replayed_as_her_words(tmp_path: Path):
    engine = CodexEngine(CodexOptions(codex_exe="x", codex_home="h", cwd=".", transcript_dir=str(tmp_path)))
    engine._thread_id = "th"
    engine._turn_started_at = time.monotonic()
    engine._emit(AssistantMessage(content=[TextBlock(text="Hello, I am here.")], model="openai", session_id="th"))
    engine._emit_failed_result(RAW_401, "")

    raw = (tmp_path / "th.jsonl").read_text(encoding="utf-8")
    assert "401" in raw                                   # written down (the log keeps what happened) ...
    texts = " ".join(str(e) for e in _extract_entries_from_jsonl(raw, "test"))
    assert "Hello, I am here." in texts                   # ... her reply comes back ...
    assert "401" not in texts and "api.openai.com" not in texts   # ... the failure does not
