"""The akinakes role plugins: project state and bureau decisions stored exactly as the old secretaries stored them
(app/plugins/project_state_plugin.py), against an in-memory Document Service; and the plugins that need a service
are not loaded without it.
Run: python -m pytest test_akinakes_role_plugins.py -q"""

import asyncio
import importlib
import json

import pytest

pytest.importorskip("claude_agent_sdk")
from app.plugins import project_state_plugin as ps  # noqa: E402


class FakeDS:
    def __init__(self):
        self.docs: dict[str, dict] = {}

    async def call(self, method, path, *, params=None, body=None):
        parts = path.strip("/").split("/")
        if method == "GET" and path == "/documents":
            tags = set((params or {}).get("tags", "").split(",")) - {""}
            pid = (params or {}).get("project_id")
            return [d for d in self.docs.values() if tags <= set(d["tags"]) and (pid is None or d.get("project_id") == pid)]
        if method == "POST" and path == "/documents":
            doc = {**body, "id": f"d{len(self.docs) + 1}", "sections": []}
            self.docs[doc["id"]] = doc
            return doc
        if method == "GET" and len(parts) == 2:
            return self.docs[parts[1]]
        if method == "POST" and parts[2:] == ["sections"]:
            section = {**body, "id": f"s{len(self.docs[parts[1]]['sections']) + 1}"}
            self.docs[parts[1]]["sections"].append(section)
            return section
        if method == "PATCH" and parts[2] == "sections":
            section = next(s for s in self.docs[parts[1]]["sections"] if s["id"] == parts[3])
            section["content"] = body["content"]
            return section
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def ds(monkeypatch):
    fake = FakeDS()
    monkeypatch.setattr(ps, "_call", fake.call)
    return fake


def run(coro):
    return asyncio.run(coro)


def state(ds, project_id):
    doc = next(d for d in ds.docs.values() if d.get("project_id") == project_id)
    return json.loads(doc["sections"][0]["content"])


def test_project_state_is_kept_as_the_old_secretary_kept_it(ds):
    run(ps.project_add_objective({"project_id": "p1", "objective": "Ship v2"}, None))
    run(ps.project_add_decision({"project_id": "p1", "decision": "Use LoRa", "chain_id": "c7"}, None))
    run(ps.project_assign_task({"project_id": "p1", "task_title": "Order sensors", "assignee": "bob"}, None))
    assert len(ds.docs) == 1
    doc = next(iter(ds.docs.values()))
    assert doc["type"] == "project-state" and doc["tags"] == ["project-state"] and len(doc["sections"]) == 1
    assert state(ds, "p1") == {
        "objectives": [{"text": "Ship v2", "set_by": "user"}],
        "decisions": [{"text": "Use LoRa", "decided_by": "user", "chain_id": "c7"}],
        "tasks": [{"title": "Order sensors", "assignee": "bob", "status": "assigned", "chain_id": None}],
        "status": "active",
    }
    got = json.loads(run(ps.project_state_get({"project_id": "p1"}, None))["text"])
    assert got["doc_id"] == doc["id"] and got["state"]["objectives"][0]["text"] == "Ship v2"
    assert run(ps.project_add_objective({"objective": "x"}, None))["is_error"]


def test_set_objective_replaces_the_earlier_ones(ds):
    run(ps.project_add_objective({"project_id": "p1", "objective": "Ship v2"}, None))
    run(ps.project_add_objective({"project_id": "p1", "objective": "Ship v2"}, None))
    run(ps.project_add_decision({"project_id": "p1", "decision": "Use LoRa"}, None))
    run(ps.project_set_objective({"project_id": "p1", "objective": "Ship v3", "set_by": "ann"}, None))
    assert state(ds, "p1")["objectives"] == [{"text": "Ship v3", "set_by": "ann"}]
    assert state(ds, "p1")["decisions"][0]["text"] == "Use LoRa"
    assert run(ps.project_set_objective({"objective": "x"}, None))["is_error"]


def test_bureau_decisions_and_summaries(ds):
    run(ps.bureau_capture_decision({"bureau_id": "b1", "decision": "We publish the paper in May, after the review",
                                    "title": "Publish in May", "context": "after review"}, None))
    run(ps.bureau_capture_decision({"bureau_id": "b1", "decision": "Ann is the second author", "title": "Second author: Ann"}, None))
    decisions = json.loads(run(ps.bureau_list_decisions({"bureau_id": "b1"}, None))["text"])["decisions"]
    assert [d["title"] for d in decisions] == ["Publish in May", "Second author: Ann"]
    # no title: refused, nothing cut out of the decision text
    assert run(ps.bureau_capture_decision({"bureau_id": "b1", "decision": "Untitled"}, None))["is_error"]
    assert "*Context:* after review" in decisions[0]["content"]
    summary = json.loads(run(ps.bureau_add_summary({"bureau_id": "b1", "summary": "We agreed."}, None))["text"])
    doc = ds.docs[summary["doc_id"]]
    assert doc["type"] == "bureau-summary" and doc["tags"] == ["bureau-summary", "b1"] and doc["sections"][0]["content"] == "We agreed."
    assert run(ps.bureau_capture_decision({"bureau_id": "b1"}, None))["is_error"]


@pytest.mark.parametrize("module, env", [
    ("app.plugins.document_write_plugin", "DOCUMENT_SERVICE_URL"),
    ("app.plugins.experiment_service_plugin", "EXPERIMENT_SERVICE_URL"),
    ("app.plugins.research_corpus_plugin", "AKINAKES_RESEARCH_DIR"),
])
def test_a_service_plugin_is_not_loaded_without_its_service(monkeypatch, module, env):
    monkeypatch.delenv(env, raising=False)
    assert importlib.reload(importlib.import_module(module)).PLUGIN is None
    monkeypatch.setenv(env, "http://svc")
    assert importlib.reload(importlib.import_module(module)).PLUGIN is not None


def test_file_plugin_only_for_the_document_creator(monkeypatch):
    from app.plugins import akinakes_file_plugin as fp
    monkeypatch.setenv("DOCUMENT_SERVICE_URL", "http://svc")
    monkeypatch.delenv("AGENT_ROLE", raising=False)
    assert importlib.reload(fp).PLUGIN is None
    monkeypatch.setenv("AGENT_ROLE", "writer")
    assert importlib.reload(fp).PLUGIN is None
    monkeypatch.setenv("AGENT_ROLE", "doc_creator")
    assert [t.name for t in importlib.reload(fp).PLUGIN.tools] == ["document_render_file"]
    monkeypatch.delenv("DOCUMENT_SERVICE_URL")
    assert importlib.reload(fp).PLUGIN is None


def test_render_file_exports_then_stores(monkeypatch):
    import httpx
    from app.plugins import akinakes_file_plugin as fp
    monkeypatch.setenv("DOCUMENT_SERVICE_URL", "http://svc")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        return httpx.Response(200, content=b"PK-file") if request.method == "GET" else httpx.Response(200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(fp.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    got = json.loads(run(fp.document_render_file({"doc_id": "d1", "format": "docx"}, None))["text"])
    assert got == {"doc_id": "d1", "format": "docx", "bytes": 7}
    assert seen == [("GET", "/documents/d1/export", {"format": "docx"}), ("POST", "/documents/d1/file", {})]
    assert run(fp.document_render_file({"doc_id": "d1", "format": "md"}, None))["is_error"]


# --- experiments and audit -----------------------------------------------------------------------------------------

def test_the_audit_role_stores_events_by_chain_and_finds_the_trail(monkeypatch):
    import httpx
    from app import akinakes_audit as au

    calls = []

    class Resp:
        def __init__(self, code, data=None):
            self.status_code, self._d = code, data

        def json(self):
            return self._d

    class Client:
        def __init__(self, **_kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, url, params=None):
            calls.append(("GET", url, params))
            return Resp(200, [])

        async def post(self, url, json=None):
            calls.append(("POST", url, json))
            return Resp(201, {"id": "a1"})

    monkeypatch.setenv("DOCUMENT_SERVICE_URL", "http://ds")
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(au, "_chain_to_doc", {})
    msg = {"envelope": {"chainId": "c1", "senderUid": "writerAgent"}, "payload": {"type": "event.section_written", "n": 1}}
    run(au.record(msg, "auditAgent"))
    run(au.record(msg, "auditAgent"))
    creates = [c for c in calls if c[0] == "POST" and c[1] == "http://ds/documents"]
    sections = [c for c in calls if c[1].endswith("/sections")]
    assert len(creates) == 1 and creates[0][2]["tags"] == ["audit-trail", "c1"] and len(sections) == 2   # one document per chain
    assert "event.section_written" in sections[0][2]["title"] and '"sender": "writerAgent"' in sections[0][2]["content"]
    run(au.record({"envelope": {}, "payload": {"type": "event.x"}}, "auditAgent"))   # no chainId: nothing
    assert len([c for c in calls if c[1].endswith("/sections")]) == 2


def test_an_experiment_run_is_a_child_document_with_a_status_tag(monkeypatch):
    import httpx
    from app import akinakes_channel as ch
    from app.plugins import akinakes_experiment_plugin as ex

    calls, docs = [], {"plan1": {"id": "plan1", "title": "Heat test"}}

    class Resp:
        def __init__(self, code, data=None):
            self.status_code, self._d = code, data

        def json(self):
            return self._d

    class Client:
        def __init__(self, **_kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, url, params=None):
            doc = docs.get(url.rsplit("/", 1)[-1])
            return Resp(200, doc) if doc else Resp(404, {})

        async def post(self, url, json=None):
            calls.append(("POST", url, json))
            if url.endswith("/documents"):
                docs["run1"] = {"id": "run1", "title": json["title"], "tags": json["tags"], "sections": []}
                return Resp(201, {"id": "run1"})
            return Resp(201, {})

        async def patch(self, url, json=None):
            calls.append(("PATCH", url, json))
            return Resp(200, {})

    events = []

    async def publish(message):
        events.append(message["payload"]["type"])
        return {}

    monkeypatch.setattr(ex, "_base", lambda: "http://ds")
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(ch, "_publish", publish)
    monkeypatch.setattr(ch, "session_chain_id", lambda given: "c1")
    started = run(ex.experiment_start_run({"plan_doc_id": "plan1", "parameters": {"t": 5}}, None))
    assert '"run_doc_id": "run1"' in started["text"] and events == ["event.experiment_run_started"]
    create = next(c for c in calls if c[1] == "http://ds/documents")
    assert create[2]["parent_id"] == "plan1" and create[2]["title"] == "Run: Heat test" and "status:running" in create[2]["tags"]
    done = run(ex.experiment_record_result({"run_doc_id": "run1", "result": "ok", "success": False}, None))
    assert '"success": false' in done["text"] and ("POST", "http://ds/documents/run1/tags", {"tag": "status:failed"}) in calls
    assert run(ex.experiment_start_run({}, None))["is_error"] and run(ex.experiment_record_result({"run_doc_id": "nope"}, None))["is_error"]
    docs["run1"]["tags"] = ["status:failed"]
    assert '"status": "failed"' in run(ex.experiment_get_status({"run_doc_id": "run1"}, None))["text"]


def test_the_trainer_teaches_an_agent_and_reads_its_answer(monkeypatch):
    from app import akinakes_channel as ch
    from app.plugins import akinakes_training_plugin as tp

    sent = []

    async def publish(message):
        sent.append(message)
        if message["payload"]["type"] == "task.train":   # the agent answers after it got the lesson
            answered = ch.make_message("writerAgent", "result.trained", chain_id="B1", kind="instruction", stored="I write sections")
            ch._level_intake(answered, "result.trained", "B1", config, lambda *a: None, None)
        return {}

    async def agents():
        return {"writerAgent": {"role": "writer", "accepts": [{"type": "task.write_section"}]}}

    config = ch.ChannelConfig("http://bus", "agentBuilder", "builder", [], "", "http://registry", trainer=True)
    monkeypatch.setattr(ch, "_config", config)
    monkeypatch.setattr(ch, "_publish", publish)
    monkeypatch.setattr(ch, "_registry_agents", agents)
    monkeypatch.setattr(ch, "_subtasks", {})
    monkeypatch.setattr(ch, "_subtask_results", {})
    monkeypatch.setattr(ch, "session_chain_id", lambda given: "B1")
    monkeypatch.setattr(ch, "WAIT_POLL_S", 0.01)
    bad = run(tp.builder_teach({"agent_uid": "writerAgent", "kind": "habit", "content": "x"}, None))
    assert bad["is_error"]
    assert run(tp.builder_teach({"agent_uid": "ghost", "kind": "instruction", "content": "x", "seconds": 1}, None))["is_error"]
    got = json.loads(run(tp.builder_teach({"agent_uid": "writerAgent", "kind": "instruction", "content": "You write sections.", "priority": 5, "seconds": 1}, None))["text"])
    assert sent[-1]["payload"]["type"] == "task.train" and sent[-1]["envelope"]["routing"]["route"] == ["writerAgent"]
    assert sent[-1]["payload"]["priority"] == 5 and got["answered"] and got["result"]["fields"]["stored"] == "I write sections"
    assert run(tp.builder_trial({"agent_uid": "writerAgent", "task_type": "task.edit_section", "fields": {}}, None))["is_error"]   # it takes only write_section


def test_dropbox_is_opened_with_the_token_of_the_person_who_asked(monkeypatch, tmp_path):
    from app import akinakes_channel as ch
    from app.plugins import akinakes_dropbox_plugin as dp

    (tmp_path / "file_ops.py").write_text(
        "def list_folder(token, path):\n    return {'entries': [{'name': 'a.md', 'path': '/a.md', 'type': 'file'}], 'token': token}\n"
        "def download_file(token, path):\n    if path == '/gone': raise FileNotFoundError('File not found in Dropbox')\n    return b'hello', 'a.md', 'text/markdown'\n")
    monkeypatch.setenv("AKINAKES_DROPBOX_DIR", str(tmp_path))
    msg = ch.make_message("chatSecretary", "chat.message", chain_id="C1", asked_by="alice@x.org", room_id="r1", text="x")
    monkeypatch.setattr(ch, "_pending", {"C1": msg})
    monkeypatch.setattr(ch, "session_chain_id", lambda given: "C1")
    asked = []

    async def token(email):
        asked.append(email)
        return "T-" + email

    monkeypatch.setattr(dp, "_token", token)
    assert "T-alice@x.org" in run(dp.dropbox_list_folder({}, None))["text"] and asked == ["alice@x.org"]
    assert '"content": "hello"' in run(dp.dropbox_read_file({"path": "/a.md"}, None))["text"]
    assert "not found" in run(dp.dropbox_read_file({"path": "/gone"}, None))["content"][0]["text"]


def test_the_builder_starts_a_new_agent_only_through_the_incubator(monkeypatch):
    import httpx
    from app.plugins import akinakes_training_plugin as tp

    monkeypatch.delenv("INCUBATOR_URL", raising=False)
    assert run(tp.builder_create_agent({"uid": "taxAgent"}, None))["is_error"]
    posted = []

    class Client:
        def __init__(self, **_kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def post(self, url, json=None, headers=None):
            posted.append((url, json, headers))
            return type("R", (), {"status_code": 201, "text": "", "json": lambda self: {"uid": json["uid"]}})()

    monkeypatch.setenv("INCUBATOR_URL", "http://incubator:8010/")
    monkeypatch.setenv("INCUBATOR_TOKEN", "tok")
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    out = run(tp.builder_create_agent({"uid": "taxAgent", "role": "tax", "description": "d", "persona_name": "T", "persona_bio": "b", "accepts": []}, None))
    assert posted[0][0] == "http://incubator:8010/agents" and posted[0][2] == {"X-Internal-Token": "tok"} and "accepts" not in posted[0][1]
    assert "taxAgent" in out["text"]


def test_an_event_about_an_audit_document_is_not_recorded(monkeypatch):
    # Recording it would write that document, which is another event: 2026-12-15, live, documents without end.
    import httpx
    from app import akinakes_audit as au

    posted = []

    class Resp:
        status_code = 200

        def json(self):
            return {"type": "audit-trail"}

    class Client:
        def __init__(self, **_kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False

        async def get(self, url, params=None):
            return Resp()

        async def post(self, url, json=None):
            posted.append(url)

    monkeypatch.setenv("DOCUMENT_SERVICE_URL", "http://ds")
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(au, "_is_trail", {})
    run(au.record({"envelope": {"chainId": "c9"}, "payload": {"type": "event.document_created", "doc_id": "a1"}}, "auditAgent"))
    assert posted == []


def test_a_level_secretary_has_its_record_tools_loaded_from_the_start(monkeypatch):
    import importlib
    from app.plugins import project_state_plugin as ps

    monkeypatch.setenv("DOCUMENT_SERVICE_URL", "http://ds")
    monkeypatch.setenv("AKINAKES_LEVEL_SECRETARY", "bureau")
    assert importlib.reload(ps).PLUGIN.always_loaded is True
    monkeypatch.delenv("AKINAKES_LEVEL_SECRETARY")
    assert importlib.reload(ps).PLUGIN.always_loaded is False
