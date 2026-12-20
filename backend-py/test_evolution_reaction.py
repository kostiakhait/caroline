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


DEGREES = {"reply.review": 0.8, "memory.dispatch": 0.0}


def _score(monkeypatch, score, degrees=DEGREES, roles=TURN_ROLES):
    import app.memory_topics as topics
    import app.plugins.voice_api as voice
    sent, seen = [], {}

    async def score_reaction(message, open_actions, tracks, recent_dialogue=""):
        seen["dialogue"] = recent_dialogue
        return {"reaction_score": score}

    async def turn_roles(turn_id):
        seen["roles_of"] = turn_id
        return roles

    async def reaction_degrees(message, recent_dialogue, reaction_score, given_roles):
        seen["degrees_for"] = [r["role"] for r in given_roles]
        return None if degrees is None else dict(degrees)

    async def send_reaction(turn_id, value, given_degrees=None):
        sent.append((turn_id, value, given_degrees))
        return []

    monkeypatch.setattr(voice, "score_reaction", score_reaction)
    monkeypatch.setattr(voice, "reaction_degrees", reaction_degrees)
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


def test_the_score_goes_to_the_previous_turn_with_every_roles_degree(monkeypatch):
    sent, seen = _score(monkeypatch, -0.6)
    _check(FakeSession(), "this is wrong", "prev-turn")
    assert sent == [("prev-turn", -0.6, DEGREES)]
    assert seen["roles_of"] == "prev-turn" and seen["degrees_for"] == ["reply.review", "memory.dispatch"]


def test_the_scorer_sees_the_dialogue_before_the_message(monkeypatch):
    _sent, seen = _score(monkeypatch, -0.6)
    _check(FakeSession(), "this is wrong", "prev-turn")
    assert seen["dialogue"] == "User: write to Anna\nAssistant: I wrote to Anna Petrova."


def test_when_the_degrees_fail_none_are_sent_and_every_role_gets_one(monkeypatch):
    sent, _seen = _score(monkeypatch, 0.8, degrees=None)
    _check(FakeSession(), "thanks!", "prev-turn")
    assert sent == [("prev-turn", 0.8, None)]


def test_when_the_turns_roles_fail_no_degrees_are_asked(monkeypatch):
    sent, seen = _score(monkeypatch, -0.7, roles=None)
    _check(FakeSession(), "no!", "prev-turn")
    assert sent == [("prev-turn", -0.7, None)] and "degrees_for" not in seen


def test_no_real_reaction_goes_as_zero_without_degrees(monkeypatch):
    sent, seen = _score(monkeypatch, 0.1)
    _check(FakeSession(), "ok next", "prev-turn")
    assert sent == [("prev-turn", 0.0, None)]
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
    assert run(ec.send_reaction("t1", 0.5, {"reply.review": 0.6})) == [{"role": "reply.review", "action": "points"}]
    assert posted == [("evolution:reaction", {"turnId": "t1", "score": 0.5, "degrees": {"reply.review": 0.6}})]
    run(ec.send_reaction("t2", -0.5))
    assert posted[1] == ("evolution:reaction", {"turnId": "t2", "score": -0.5})   # no degrees: every role gets 1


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
    monkeypatch.setattr(ec, "_run_pair_sync", lambda a, b, i: (
        {"status": "ok", "output": "A", "usage": {"cost": 0.002, "ms": 900}},
        {"status": "ok", "output": "B", "usage": {"cost": 0.0, "ms": 400}}))   # no cost known: left out
    monkeypatch.setattr(ec.random, "random", lambda: 0.0)   # A is the champion
    monkeypatch.setattr(ec, "_run_sync", lambda agent, i: {"status": "ok", "output": {"winner": "B"}})
    import app.session_context as sc
    monkeypatch.setattr(sc, "get_tab_id", lambda: "outcome-tab")
    import app.evolution_request as er
    monkeypatch.setattr(er, "current_request_context", lambda *a: {})
    turn_id = memory_turns.start_turn("outcome-tab", "hi")
    result = run(ec.run_reply_agent("reply.review", {"x": 1}))
    assert result["output"] == "B"
    assert ("evolution:recordOutcome", {"tournamentId": 7, "winner": "challenger", "turnId": turn_id,
                                         "championCost": 0.002, "championMs": 900.0, "challengerMs": 400.0}) in posted


def _degrees_input():
    return {"message": "no, wrong person", "recent_dialogue": "", "reaction_score": -0.7, "roles": TURN_ROLES}


def test_the_degrees_agent_must_give_every_listed_role_once_from_0_to_1():
    from app.microagents import reaction_score as rs
    ok = {"degrees": [{"role": "reply.review", "degree": 0.9}, {"role": "memory.dispatch", "degree": 0}]}
    assert rs.verify_degrees(_degrees_input(), ok) is None
    assert rs.verify_degrees(_degrees_input(), {"degrees": [{"role": "reply.review", "degree": 0.9}]})   # one missing
    assert rs.verify_degrees(_degrees_input(), {"degrees": ok["degrees"] + [{"role": "other", "degree": 1}]})
    assert rs.verify_degrees(_degrees_input(), {"degrees": [{"role": "reply.review", "degree": 1.5},
                                                            {"role": "memory.dispatch", "degree": 0}]})
    prompt = rs.prompt_degrees(_degrees_input(), None)
    assert "reply.review: reviews the reply" in prompt and "displeased" in prompt
