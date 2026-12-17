"""The agents panel's control ops (main.py handle_control_request: agents_get, agent_delete, agent_correct,
stop_everything, resume_everything) over app/standing_agents.py.
Run: python -m pytest test_standing_agents_control.py -q -p no:cacheprovider (needs fastapi: Caroline's runtime python)"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app import main, pseudo_tab, standing_agents
from app import workspace_dir as ws


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "WORKSPACE_DIR", str(tmp_path))
    pseudo_tab.set_activity_blocked(standing_agents.blocked)
    yield tmp_path
    pseudo_tab.set_activity_blocked(None)


def control(op, **extra):
    response = asyncio.run(main.handle_control_request({"op": op, "requestId": "r", **extra}))
    assert response["ok"], response
    return json.loads(response["stdout"])

