"""The user's reaction for the evolution (2026-10-24): scored on a real message,
sent as the reaction to the PREVIOUS turn (app/memory_turns.previous_turn_id,
permission_guard._check_reaction_score, evolution_client.send_reaction), and the
client's roles resolved with the tab's current turn id. Fakes only."""

import asyncio

import app.evolution_client as ec
from app import memory_turns
from app.chat_session_mixins import permission_guard as pg


def run(coro):
    return asyncio.run(coro)


def test_a_new_turn_remembers_the_one_it_replaced():
    tab = "reaction-test-tab"
    assert memory_turns.previous_turn_id(tab) is None
    first = memory_turns.start_turn(tab, "hi")
    second = memory_turns.start_service_turn(tab)
    assert memory_turns.previous_turn_id(tab) == first
    memory_turns.start_turn(tab, "again")
    assert memory_turns.previous_turn_id(tab) == second


class FakeRegistry:
    def open_actions(self):
        return []


class FakeSession:
    def __init__(self):
        self.tab_id, self.workspace_dir, self.action_registry = "1", "w", FakeRegistry()

    def evolution_request_context(self, lines):
        return {"recentDialogue": ["User: write to Anna", "Assistant: I wrote to Anna Petrova."]}


def _mixin_method():
    for value in vars(pg).values():
        if isinstance(value, type) and "_check_reaction_score" in vars(value):
            return vars(value)["_check_reaction_score"]
    raise AssertionError("no _check_reaction_score")


TURN_ROLES = [{"role": "reply.review", "purpose": "reviews the reply"}, {"role": "memory.dispatch", "purpose": "routes memory"}]


def _score(monkeypatch, score, named=("reply.review",)):
    import app.memory_topics as topics
    import app.plugins.voice_api as voice
    sent, seen = [], {}

    async def score_reaction(message, open_actions, tracks, recent_dialogue=""):
        seen["dialogue"] = recent_dialogue
        return {"reaction_score": score}

    async def turn_roles(turn_id):
        seen["roles_of"] = turn_id
        return TURN_ROLES

    async def name_reaction_roles(message, recent_dialogue, reaction_score, roles):
        seen["named_from"] = [r["role"] for r in roles]
        return list(named)

    async def send_reaction(turn_id, value, roles=None):
        sent.append((turn_id, value, roles))
        return []

    monkeypatch.setattr(voice, "score_reaction", score_reaction)
    monkeypatch.setattr(voice, "name_reaction_roles", name_reaction_roles)
    monkeypatch.setattr(ec, "turn_roles", turn_roles)
    monkeypatch.setattr(ec, "send_reaction", send_reaction)
    monkeypatch.setattr(topics, "get_current_topic", lambda *a: None)
    return sent, seen


def _settle():
    async def wait():
        for _ in range(5):
            await asyncio.sleep(0)
    return wait()


def _check(session, message, turn):
    async def go():
        score = await _mixin_method()(session, message, turn)
        await _settle()
        return score
    return run(go())


def test_the_score_goes_to_the_previous_turn_with_the_roles_it_is_about(monkeypatch):
    sent, seen = _score(monkeypatch, -0.6)
    _check(FakeSession(), "this is wrong", "prev-turn")
    assert sent == [("prev-turn", -0.6, ["reply.review"])]
    assert seen["roles_of"] == "prev-turn" and seen["named_from"] == ["reply.review", "memory.dispatch"]


def test_the_scorer_sees_the_dialogue_before_the_message(monkeypatch):
    _sent, seen = _score(monkeypatch, -0.6)
    _check(FakeSession(), "this is wrong", "prev-turn")
    assert seen["dialogue"] == "User: write to Anna\nAssistant: I wrote to Anna Petrova."


def test_a_reaction_about_no_role_names_none(monkeypatch):
    sent, _seen = _score(monkeypatch, 0.8, named=())
    _check(FakeSession(), "thanks!", "prev-turn")
    assert sent == [("prev-turn", 0.8, [])]


def test_no_real_reaction_goes_as_zero_and_names_no_role(monkeypatch):
    sent, seen = _score(monkeypatch, 0.1)
    _check(FakeSession(), "ok next", "prev-turn")
    assert sent == [("prev-turn", 0.0, [])]
    assert "roles_of" not in seen


def test_no_previous_turn_nothing_is_sent(monkeypatch):
    sent, _seen = _score(monkeypatch, 0.9)
    _check(FakeSession(), "great", None)
    assert sent == []


def test_resolve_carries_the_tabs_current_turn(monkeypatch):
    posted = []

    async def post(command, **fields):
        posted.append((command, fields))
        return {"results": [{"mode": "plain"}]}

    monkeypatch.setattr(ec, "_evolution_post", post)
    import app.session_context as sc
    monkeypatch.setattr(sc, "get_tab_id", lambda: "resolve-tab")
    turn_id = memory_turns.start_turn("resolve-tab", "hi")
    run(ec._resolve("reply:review", "reply.review", "2"))
    assert posted[0][1]["turnId"] == turn_id


def test_send_reaction_posts_the_turn_and_score(monkeypatch):
    posted = []

    async def post(command, **fields):
        posted.append((command, fields))
        return {"applied": [{"role": "reply.review", "action": "points"}]}

    monkeypatch.setattr(ec, "_evolution_post", post)
    assert run(ec.send_reaction("t1", 0.5, ["reply.review"])) == [{"role": "reply.review", "action": "points"}]
    assert posted == [("evolution:reaction", {"turnId": "t1", "score": 0.5, "roles": ["reply.review"]})]


def test_turn_roles_gives_the_clients_own_roles_their_purpose(monkeypatch):
    async def post(command, **fields):
        assert (command, fields) == ("evolution:turnRoles", {"turnId": "t1"})
        return {"roles": [{"role": "memory.dispatch", "apiPath": "memory:save", "purpose": "routes memory"},
                          {"role": "reply.review", "apiPath": "reply:review", "purpose": None}]}

    monkeypatch.setattr(ec, "_evolution_post", post)
    roles = run(ec.turn_roles("t1"))
    assert roles[0] == {"role": "memory.dispatch", "purpose": "routes memory"}
    assert roles[1]["role"] == "reply.review" and roles[1]["purpose"]


def test_a_round_the_challenger_won_is_recorded_with_the_turn(monkeypatch):
    posted = []

    async def post(command, **fields):
        posted.append((command, fields))
        return {}

    async def resolve(api_path, role, seed_version):
        return {"mode": "tournament", "tournamentId": 7,
                "champion": {"agentName": "c1", "rulesText": "R1"}, "challenger": {"agentName": "c2", "rulesText": "R2"}}

    monkeypatch.setattr(ec, "_evolution_post", post)
    monkeypatch.setattr(ec, "_resolve", resolve)
    monkeypatch.setattr(ec, "resolve_agent_for_clone", lambda role, name, rules, ladder: name)
    monkeypatch.setattr(ec, "_run_pair_sync", lambda a, b, i: ({"status": "ok", "output": "A"}, {"status": "ok", "output": "B"}))
    monkeypatch.setattr(ec.random, "random", lambda: 0.0)   # A is the champion
    monkeypatch.setattr(ec, "_run_sync", lambda agent, i: {"status": "ok", "output": {"winner": "B"}})
    import app.session_context as sc
    monkeypatch.setattr(sc, "get_tab_id", lambda: "outcome-tab")
    import app.evolution_request as er
    monkeypatch.setattr(er, "current_request_context", lambda *a: {})
    turn_id = memory_turns.start_turn("outcome-tab", "hi")
    result = run(ec.run_reply_agent("reply.review", {"x": 1}))
    assert result["output"] == "B"
    assert ("evolution:recordOutcome", {"tournamentId": 7, "winner": "challenger", "turnId": turn_id}) in posted
