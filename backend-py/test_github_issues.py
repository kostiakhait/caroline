"""Regressions for the GitHub issues fixed 2026-10-24 (kostiakhait/caroline #3-#9,
#12 -- the backend-py parts). Fakes and temporary directories only."""

import asyncio
import json
from datetime import datetime, timedelta

import pytest



def run(coro):
    return asyncio.run(coro)


# ---- #5: a malformed reminder date never blocks the valid ones -----------

# ---- #6: a failed Office read-back keeps the server copy and says so -----

import base64 as _b64

import app.plugins.office_editor as oe


def _office(monkeypatch, read_answer):
    calls = []

    async def call(command, payload):
        calls.append(command)
        if command == "file:read":
            if isinstance(read_answer, Exception):
                raise read_answer
            return read_answer
        return {}

    monkeypatch.setattr(oe, "reforce_call", call)
    return calls


def test_an_error_answer_keeps_the_remote_copy_and_the_local_file(tmp_path, monkeypatch):
    local = tmp_path / "doc.docx"
    local.write_bytes(b"original")
    calls = _office(monkeypatch, oe.ReforceError("Temporary read failure"))
    error = run(oe.finish_office_edit_session("remote/doc.docx", str(local)))
    assert error and "Temporary read failure" in error
    assert "file:delete" not in calls
    assert local.read_bytes() == b"original"


def test_no_content_is_a_failure_not_an_empty_file(tmp_path, monkeypatch):
    local = tmp_path / "doc.docx"
    local.write_bytes(b"original")
    calls = _office(monkeypatch, {".status": "ok"})
    assert run(oe.finish_office_edit_session("remote/doc.docx", str(local)))
    assert "file:delete" not in calls and local.read_bytes() == b"original"


def test_a_good_read_back_writes_then_deletes(tmp_path, monkeypatch):
    local = tmp_path / "doc.docx"
    local.write_bytes(b"original")
    calls = _office(monkeypatch, {"content": _b64.b64encode(b"edited").decode()})
    assert run(oe.finish_office_edit_session("remote/doc.docx", str(local))) is None
    assert local.read_bytes() == b"edited" and calls[-1] == "file:delete"
