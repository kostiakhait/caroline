"""Every messenger answers search/join/leave/read_post the same way; what it does not allow is said in words."""

import asyncio

import pytest

from app import messenger_finding, signal_history, slack_discord_finding as sd, web_service_finding as wf, whatsapp_discovery
from app.plugins import messenger_discovery as md
from app.web_service_channel import ServiceError


class Boom(Exception):
    pass


def _caps(**kw):
    return md.Capabilities(label="Demo", accounts=lambda: ["self"], errors=(Boom,), **kw)


def _tools(caps, name="demo"):
    md.REGISTRY.pop(name, None)
    return {t.name: t.handler for t in md.make_tools(name, caps)}


def run(handler, **args):
    return asyncio.run(handler(args, None))


def test_what_a_service_does_not_allow_is_said_not_left_empty():
    tools = _tools(_caps(refusals={"join": "invites only"}))
    for name, args in (("demo_search", {"query": "x", "scope": "public"}), ("demo_join", {"target": "t"}),
                       ("demo_leave", {"target": "t"}), ("demo_read_post", {"target": "t"})):
        result = run(tools[name], **args)
        assert result["is_error"] and "Demo does not allow this" in result["text"], name
    assert "invites only" in run(tools["demo_join"], target="t")["text"]


def test_a_search_names_where_it_looked_and_a_miss_in_my_chats_points_further():
    async def mine(account, query, limit):
        return []

    tools = _tools(_caps(find_my_chats=mine))
    text = run(tools["demo_search"], query="x")["text"]
    assert "found nothing" in text and "chats this account already has" in text and '"public"' in text


def test_the_services_own_errors_come_back_as_errors():
    async def search(account, query, limit):
        raise Boom("readable")

    result = run(_tools(_caps(search_public=search))["demo_search"], query="x", scope="public")
    assert result == {"text": "readable", "is_error": True}


def test_fan_out_asks_every_connected_account_and_tags_the_rows():
    async def found(account, query, limit):
        return [{"name": query}]

    _tools(_caps(search_public=found), "one")
    _tools(_caps(), "two")
    answers = asyncio.run(md.fan_out("q", "public", services=["one", "two"]))
    by = {a["service"]: a for a in answers}
    assert by["one"]["ok"] and by["one"]["rows"] == [{"name": "q"}]
    assert not by["two"]["ok"] and "does not allow" in by["two"]["text"]


def test_slack_and_discord_links():
    assert sd.parse_slack_link("https://w.slack.com/archives/C0123ABC/p1700000000123456") == ("C0123ABC", "1700000000.123456", None)
    assert sd.parse_slack_link("hello") is None
    assert sd.parse_discord_link("https://discord.com/channels/111/222/333") == (222, 333)
    assert sd.parse_discord_link("https://discord.com/channels/111/222") == (222, None)


def test_whatsapp_and_messenger_links():
    assert whatsapp_discovery.parse_link("https://chat.whatsapp.com/AbCdEfGhIjKlMnOpQr") == ("invite", "AbCdEfGhIjKlMnOpQr")
    assert whatsapp_discovery.parse_link("https://whatsapp.com/channel/0029VaAbCdEf") == ("channel", "0029VaAbCdEf")
    assert whatsapp_discovery.parse_link("a name") is None
    assert messenger_finding.thread_id_of("https://www.messenger.com/t/1234567") == "1234567"
    assert messenger_finding.thread_id_of("12345678") == "12345678" and messenger_finding.thread_id_of("a name") is None


def test_facebook_and_linkedin_addresses_and_outgoing_links():
    assert wf.check_url("facebook", "facebook.com/groups/abc") == "https://facebook.com/groups/abc"
    with pytest.raises(ServiceError):
        wf.check_url("facebook", "https://example.com/x")
    with pytest.raises(ServiceError):
        wf.check_url("linkedin", "a company")
    links = ["https://l.facebook.com/l.php?u=https%3A%2F%2Ft.me%2Fsome_channel&h=1", "https://www.facebook.com/x", "https://example.org/a"]
    assert wf.external_links("facebook", links) == ["https://t.me/some_channel", "https://example.org/a"]


def test_signal_keeps_what_it_receives_and_searches_it(tmp_path, monkeypatch):
    monkeypatch.setattr(signal_history, "WORKSPACE_DIR", str(tmp_path))
    signal_history.record("self", "grp1", "Hiking", "Ann", "Meet at the station at nine")
    signal_history.record("self", "+100", "", "Bob", "Lunch tomorrow?")
    assert [h["from"] for h in signal_history.search("self", "station")] == ["Ann"]
    assert [h["text"] for h in signal_history.read("self", "Hiking")] == ["Meet at the station at nine"]
    assert signal_history.search("self", "nothing like this") == []


def test_every_messenger_plugin_has_the_four_tools():
    from app.plugins import (discord_plugin, facebook_plugin, linkedin_plugin, messenger_plugin, ratatosk_plugin, signal_plugin,
                             slack_plugin, telegram_plugin, whatsapp_plugin)

    for service, module in (("whatsapp", whatsapp_plugin), ("messenger", messenger_plugin), ("facebook", facebook_plugin),
                            ("linkedin", linkedin_plugin), ("slack", slack_plugin), ("discord", discord_plugin),
                            ("signal", signal_plugin), ("ratatosk", ratatosk_plugin), ("telegram", telegram_plugin)):
        names = {t.name for t in module.PLUGIN.tools}
        assert {f"{service}_search", f"{service}_join", f"{service}_leave", f"{service}_read_post"} <= names, service
    assert {"telegram", "whatsapp", "messenger", "facebook", "linkedin", "slack", "discord", "signal", "ratatosk"} <= set(md.REGISTRY)
