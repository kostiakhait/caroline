"""One backend, tabs of different kinds (RoCat decision 15): a tab with the constructor profile gets the constructor's role, plugins, policies and
advisor; every other tab of the same process stays the secretary; the environment variables of the server deployment still describe the whole
process. Run: python -m pytest test_tab_profile.py -q"""
import asyncio

import pytest

from app import (action_ledger, library_advisor, memory_topics, policies, product_role, session_context, skills, tab_profile, tool_groups,
                 working_memory)
from app.plugins import loader

VARS = ("CAROLINE_FERRET_EDITOR", "CAROLINE_ONLY_PLUGINS", "CAROLINE_EXCLUDED_PLUGINS", "CAROLINE_EXCLUDED_TOOLS", "CAROLINE_NO_NATIVE_TOOLS",
        "CAROLINE_SKILL_DIRS", "CAROLINE_PRODUCT_ROLE_FILE", "CAROLINE_CONSTRUCTOR_ROLE_FILE", "CAROLINE_CONSTRUCTOR_SKILL_DIRS")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for v in VARS:
        monkeypatch.delenv(v, raising=False)
    tab_profile._by_tab.clear()
    yield
    tab_profile._by_tab.clear()


def in_tab(tab, fn):
    """Runs fn the way a turn of that tab runs it: with the tab's id in the context."""
    token = session_context.set_tab_id(tab)
    try:
        return fn()
    finally:
        session_context._current_tab_id.reset(token)


def test_no_profile_changes_nothing():
    assert not tab_profile.is_constructor("a") and tab_profile.for_tab("a") is None
    assert product_role.turn_ceiling_applies("a") and product_role.fast_lane_applies("a") and product_role.self_resume_applies("a")
    assert not library_advisor.enabled("a") and tab_profile.state_dir("/w", "a") == "/w"
    assert loader.excluded_plugin_names("a") == set() and loader.only_plugin_names("a") is None and loader.excluded_tool_names("a") == set()
    names = {p.name for p in loader.discover_plugins("a")}
    assert "ferret-editor" not in names and "skills" in names


def test_process_variable_still_makes_every_tab_the_constructor(monkeypatch):
    monkeypatch.setenv("CAROLINE_FERRET_EDITOR", "1")
    monkeypatch.setenv("CAROLINE_EXCLUDED_TOOLS", "import_skill,list_skills")
    monkeypatch.setenv("CAROLINE_NO_NATIVE_TOOLS", "1")
    for tab in ("a", "b", None):
        assert tab_profile.is_constructor(tab) and library_advisor.enabled(tab)
        assert not product_role.turn_ceiling_applies(tab) and not product_role.fast_lane_applies(tab) and not product_role.self_resume_applies(tab)
        assert tab_profile.no_native_tools(tab) and loader.excluded_tool_names(tab) == {"import_skill", "list_skills"}
    assert tab_profile.state_dir("/w", "a") == "/w"       # the data of the deployment stays where it has always been
    assert "ferret-editor" in {p.name for p in loader.discover_plugins("a")}


def test_only_the_tab_with_the_profile_is_the_constructor():
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile())
    assert tab_profile.is_constructor("builder") and not tab_profile.is_constructor("secretary")
    assert not product_role.turn_ceiling_applies("builder") and product_role.turn_ceiling_applies("secretary")
    assert not product_role.fast_lane_applies("builder") and product_role.fast_lane_applies("secretary")
    assert not product_role.self_resume_applies("builder") and product_role.self_resume_applies("secretary")
    assert library_advisor.enabled("builder") and not library_advisor.enabled("secretary")
    assert tab_profile.no_native_tools("builder") and not tab_profile.no_native_tools("secretary")
    assert in_tab("builder", tab_profile.is_constructor) and not in_tab("secretary", tab_profile.is_constructor)
    tab_profile.register_tab_profile("builder", None)
    assert not tab_profile.is_constructor("builder")


def test_plugins_of_a_builder_tab_and_a_secretary_tab():
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile())
    builder = {p.name for p in loader.discover_plugins("builder")}
    secretary = {p.name for p in loader.discover_plugins("secretary")}
    assert "ferret-editor" in builder and "ferret-editor" not in secretary
    assert not ({"email", "telegram", "messenger", "calendar", "scheduler", "contacts"} & (builder | secretary))     # not in this Caroline at all
    assert builder - {"ferret-editor"} == secretary - tab_profile.CONSTRUCTOR_EXCLUDED_PLUGINS       # nothing else of hers is cut
    tools = {t.name for p in loader.discover_plugins("builder") for t in p.tools}
    assert "project_write" in tools and "use_skill" in tools and "import_skill" not in tools and "list_skills" not in tools
    other = {t.name for p in loader.discover_plugins("secretary") for t in p.tools}
    assert "project_write" not in other and "import_skill" in other
    # the loader without a tab id reads the tab of the running turn
    assert "ferret-editor" in {p.name for p in in_tab("builder", loader.discover_plugins)}
    assert "ferret-editor" not in {p.name for p in in_tab("secretary", loader.discover_plugins)}


def test_profile_adds_to_the_process_variables_and_can_name_its_own_set(monkeypatch):
    monkeypatch.setenv("CAROLINE_EXCLUDED_PLUGINS", "shell")
    tab_profile.register_tab_profile("b", tab_profile.constructor_profile(only_plugins=frozenset({"skills", "ferret-editor", "web_research"})))
    assert {p.name for p in loader.discover_plugins("b")} == {"skills", "ferret-editor", "web_research"}
    assert {p.name for p in loader.discover_plugins("s")}.isdisjoint({"shell"})
    assert loader.excluded_plugin_names("b") >= {"shell", "email"}


def test_tool_catalog_is_kept_per_kind_of_tab():
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile())
    loader.build_mcp_servers("builder")
    loader.build_mcp_servers("secretary")
    assert tool_groups._server_of_by_kind["constructor"].get("project_write") == "caroline-ferret-editor"
    assert "project_write" not in tool_groups._server_of_by_kind[""]
    assert tool_groups._server_of_by_kind[""]


def test_role_file_of_a_tab(tmp_path, monkeypatch):
    own, process = tmp_path / "builder.md", tmp_path / "secretary.md"
    own.write_text("YOU MAKE GAMES", encoding="utf-8")
    process.write_text("YOU ARE AT A DESK", encoding="utf-8")
    monkeypatch.setenv("CAROLINE_PRODUCT_ROLE_FILE", str(process))
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile(role_file=str(own)))
    assert product_role.role_text("builder") == "YOU MAKE GAMES" and "YOU MAKE GAMES" in product_role.role_clause("builder")
    assert product_role.role_text("secretary") == "YOU ARE AT A DESK"
    assert in_tab("builder", product_role.role_text) == "YOU MAKE GAMES"


def test_skill_dirs_of_a_tab(tmp_path):
    skill = tmp_path / "ferret-world"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: ferret-world\ndescription: The world.\n---\nbody\n", encoding="utf-8")
    ws = tmp_path / "ws"
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile(skill_dirs=(str(tmp_path),)))
    assert "ferret-world" in [s.name for s in in_tab("builder", lambda: skills.catalog(str(ws)))]
    assert "ferret-world" not in [s.name for s in in_tab("secretary", lambda: skills.catalog(str(ws)))]


def test_download_policy_text_only_in_the_builder_tab():
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile())
    assert "ferret-build:fex" in in_tab("builder", policies.file_download_link_instruction)
    assert "ferret-build:fex" not in in_tab("secretary", policies.file_download_link_instruction)


def test_local_stores_do_not_leak_between_tabs(tmp_path):
    ws = str(tmp_path)
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile())
    # the secretary writes to the workspace, the builder to its own folder, and neither reads the other's
    working_memory.remember_fact(ws, "facts", "tea", "green")
    in_tab("builder", lambda: working_memory.remember_fact(ws, "facts", "engine", "ferret"))
    secretary_keys = [f.key for f in working_memory.list_facts(ws)]
    builder_keys = [f.key for f in in_tab("builder", lambda: working_memory.list_facts(ws))]
    assert secretary_keys == ["tea"] and builder_keys == ["engine"]
    action_ledger.append(ws, "secretary", "send_email", {"to": "x@y.z", "subject": "s", "body": "b"})
    action_ledger.append(tab_profile.state_dir(ws, "builder"), "builder", "send_email", {"to": "g@y.z", "subject": "game", "body": "b"})
    mine = action_ledger.recent(ws)
    theirs = in_tab("builder", lambda: action_ledger.recent(ws))
    assert len(mine) == 1 and len(theirs) == 1 and mine != theirs
    memory_topics.set_current_topic(ws, "secretary", "t-1")
    memory_topics.set_current_topic(tab_profile.state_dir(ws, "builder"), "builder", "t-2")
    assert memory_topics.get_current_topic(ws, "secretary") == "t-1" and memory_topics.get_current_topic(ws, "builder") is None
    assert memory_topics.get_current_topic(tab_profile.state_dir(ws, "builder"), "builder") == "t-2"
    # idempotent: a path that is already a profile's folder is not nested again
    inner = tab_profile.state_dir(ws, "builder")
    assert tab_profile.state_dir(inner, "builder") == inner


def test_unfinished_work_markers_are_per_tab(tmp_path):
    from app import durability
    ws = str(tmp_path)
    durability.save_pending_turn(ws, "secretary", "write to Anna", [])
    durability.save_pending_turn(ws, "builder", "put the saddle on", [])
    durability.forget_unfinished_work(ws, "builder")        # what the builder does at its start
    assert durability.peek_pending_turn(ws, "secretary") and not durability.peek_pending_turn(ws, "builder")


def test_page_answer_goes_only_to_the_tab_that_asked():
    from app.plugins import ferret_editor_plugin as mod
    sent, results = [], {}

    async def send(frame):
        sent.append(frame)

    async def run():
        token_send = session_context.set_send(send)
        token_tab = session_context.set_tab_id("builder")
        try:
            call = asyncio.ensure_future(mod._call_page("project_list", {}))
            await asyncio.sleep(0.05)
            rid = sent[0]["id"]
            assert mod.resolve(rid, True, {"files": []}, None, "secretary") is False      # another tab's page cannot answer it
            assert mod.resolve(rid, True, {"files": []}, None, "builder") is True
            return await call
        finally:
            session_context._current_send.reset(token_send)
            session_context._current_tab_id.reset(token_tab)

    out = asyncio.run(run())
    assert "files" in out["text"]


def test_uploads_of_a_builder_tab_are_its_own(tmp_path, monkeypatch):
    from app import workspace_dir
    from app.plugins import ferret_editor_plugin as mod
    monkeypatch.setattr(workspace_dir, "WORKSPACE_DIR", str(tmp_path))
    tab_profile.register_tab_profile("builder", tab_profile.constructor_profile())
    assert in_tab("secretary", mod._uploads_dir) == tmp_path / "uploads"
    assert in_tab("builder", mod._uploads_dir) == tmp_path / tab_profile.PROFILES_DIR / "constructor" / "uploads"


def test_connection_parameter_declares_the_profile(tmp_path, monkeypatch):
    role = tmp_path / "role.md"
    role.write_text("YOU MAKE GAMES", encoding="utf-8")
    monkeypatch.setenv("CAROLINE_CONSTRUCTOR_ROLE_FILE", str(role))
    monkeypatch.setenv("CAROLINE_CONSTRUCTOR_SKILL_DIRS", str(tmp_path))
    assert tab_profile.declare_from_connection("b1", {"tab": "b1", "profile": "constructor"}).constructor
    assert tab_profile.is_constructor("b1") and product_role.role_text("b1") == "YOU MAKE GAMES"
    assert str(tmp_path) in tab_profile.skill_dirs("b1") and str(tmp_path) not in tab_profile.skill_dirs("s1")
    assert tab_profile.declare_from_connection("s1", {"tab": "s1"}) is None and not tab_profile.is_constructor("s1")
    # a reconnect without the parameter takes the profile away; an unknown name gives none
    assert tab_profile.declare_from_connection("b1", {"profile": "other"}) is None and not tab_profile.is_constructor("b1")


def test_connection_falls_back_to_the_product_role_file(tmp_path, monkeypatch):
    role = tmp_path / "role.md"
    role.write_text("FALLBACK ROLE", encoding="utf-8")
    monkeypatch.setenv("CAROLINE_PRODUCT_ROLE_FILE", str(role))
    tab_profile.declare_from_connection("b1", {"profile": "constructor"})
    assert product_role.role_text("b1") == "FALLBACK ROLE"


def test_ws_endpoint_registers_before_the_session_starts():
    from pathlib import Path
    text = (Path(__file__).parent / "app" / "main.py").read_text(encoding="utf-8")
    src = text[text.index("async def ws_endpoint"):]      # main.py needs fastapi, which the test environment may lack
    assert src.index("declare_from_connection") < src.index("ChatSession(tab_id=tab_id")
