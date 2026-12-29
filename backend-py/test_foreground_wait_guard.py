"""A long wait never runs in the foreground of a turn: the owner's messages reach a turn only between tool calls
(2026-12-28). Run: python -m pytest test_foreground_wait_guard.py -q"""
import asyncio

from app import foreground_wait_guard as g

POLL = ("cd /d/temp/awsmac && for i in $(seq 1 19); do R=$(ssh mac 'tail -3 log'); "
        "if echo \"$R\" | grep -q '^EXIT'; then break; fi; sleep 30; done; echo \"$R\"")


def test_the_live_polling_loop_is_refused():
    assert g.refusal("Bash", {"command": POLL, "timeout": 590000})


def test_a_sleep_loop_is_refused_even_without_a_timeout():
    assert g.refusal("Bash", {"command": POLL})
    assert g.refusal("PowerShell", {"command": "while ($true) { Start-Sleep 20; Get-Content log -Tail 3 }"})


def test_a_long_foreground_timeout_is_refused():
    assert g.refusal("Bash", {"command": "ninja -C out/Release chrome", "timeout": 600000})


def test_the_same_in_the_background_runs():
    assert g.refusal("Bash", {"command": POLL, "timeout": 590000, "run_in_background": True}) is None


def test_ordinary_commands_run():
    assert g.refusal("Bash", {"command": "git status -sb"}) is None
    assert g.refusal("Bash", {"command": "for f in *.py; do wc -l $f; done", "timeout": 60000}) is None
    assert g.refusal("Bash", {"command": "sleep 2; curl -s localhost"}) is None
    assert g.refusal("Read", {"command": POLL}) is None


def test_the_hook_answers_deny_with_the_way():
    out = asyncio.run(g.hook({"tool_name": "Bash", "tool_input": {"command": POLL, "timeout": 590000}}, None, None))
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny" and "run_in_background" in spec["permissionDecisionReason"]
    assert asyncio.run(g.hook({"tool_name": "Bash", "tool_input": {"command": "ls"}}, None, None)) == {}
