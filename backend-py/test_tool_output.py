"""app/tool_output.py -- what a tool's result looks like to the model. Run: python -m pytest test_tool_output.py -q"""

import json

from app import tool_output as to

SKIP = "not important (a mailing, a promotion, a routine notice): do NOT report it; pass its uid to email_reported so it is marked read"


def mail_listing(n_routine=40, important=2):
    msgs = [{"uid": str(1000 + i), "from": f"Shop {i} <news@shop{i}.com>", "subject": f"Sale {i}", "flags": [],
             "important": False, "report": SKIP, "reportCode": "skip"} for i in range(n_routine)]
    msgs += [{"uid": str(9000 + i), "from": "Bank <alerts@bank.com>", "subject": f"Balance {i}", "flags": [],
              "important": True, "report": "important: report it", "reportCode": "report"} for i in range(important)]
    data = {"me@x.org": {"INBOX": {"count": len(msgs), "messages": msgs}}}
    return "1/1 succeeded.\n%d message(s) total.\n\n%s" % (len(msgs), json.dumps(data, indent=2))


def test_a_finished_operation_is_shown_without_its_wrapper():
    assert to.render({"operation_id": "op1", "status": "done", "result": {"text": "Done."}}) == "Done."
    assert "op1" in to.render({"operation_id": "op1", "status": "running"})


def test_routine_items_are_left_out_but_their_ids_kept(tmp_path):
    text = mail_listing()
    out = to.render({"status": "done", "result": {"text": text}}, "email_list_messages_batch", str(tmp_path))
    assert "Balance 0" in out and "Balance 1" in out
    assert "Sale 3" not in out and SKIP not in out
    data = json.loads(out[out.index("{"):out.rindex("}") + 1])
    note = data["me@x.org"]["INBOX"]["messages"][-1]
    assert note["not_shown"] == 40 and note["ids"][0] == "1000" and len(note["ids"]) == 40
    assert len(out) < len(text) / 5
    saved = next((tmp_path / "tool-outputs").glob("*.txt"))
    assert str(saved) in out and saved.read_text(encoding="utf-8") == text      # nothing is lost


def test_json_is_compact_and_nothing_hidden_is_said_only_when_something_was():
    out = to.render({"status": "done", "result": {"a": [1, 2], "b": {"c": "d"}}})
    assert out == '{"a":[1,2],"b":{"c":"d"}}'


def test_a_repeated_long_text_goes_to_a_legend():
    long = "This message is from an address you have not written to before; be careful with links."
    items = [{"id": i, "note": long} for i in range(5)]
    out = to.render({"status": "done", "result": {"items": items}})
    assert out.count(long) == 1 and '"note":"@1"' in out


def test_a_very_long_result_is_cut_and_kept_whole(tmp_path):
    out = to.render({"status": "done", "result": {"text": "x" * 50_000}}, "read_file", str(tmp_path))
    assert len(out) < to.MAX_CHARS + 300 and "cut at" in out
    assert next((tmp_path / "tool-outputs").glob("*read_file*.txt")).read_text(encoding="utf-8") == "x" * 50_000


def test_a_text_without_json_is_left_alone():
    assert to.render({"status": "done", "result": {"text": "Sent to Anna {as asked}."}}) == "Sent to Anna {as asked}."


def test_a_repeated_call_with_the_same_result_is_said_in_one_line(tmp_path):
    to._seen.clear()
    big = {"status": "done", "result": {"text": "x" * 500}}
    first = to.render(big, "list", str(tmp_path), call_key="list {}", tab_id="1")
    again = to.render(big, "list", str(tmp_path), call_key="list {}", tab_id="1")
    assert first == "x" * 500 and "same result" in again and len(again) < 300


def test_a_changed_result_of_the_same_call_comes_whole():
    to._seen.clear()
    to.render({"status": "done", "result": {"text": "a" * 500}}, "read_file", call_key="read_file {\"path\":\"f\"}", tab_id="1")
    out = to.render({"status": "done", "result": {"text": "b" * 500}}, "read_file", call_key="read_file {\"path\":\"f\"}", tab_id="1")
    assert out == "b" * 500


def test_another_tab_or_other_arguments_are_not_repeats():
    to._seen.clear()
    r = {"status": "done", "result": {"text": "y" * 500}}
    to.render(r, "t", call_key="t {}", tab_id="1")
    assert to.render(r, "t", call_key="t {}", tab_id="2") == "y" * 500
    assert to.render(r, "t", call_key='t {"a":1}', tab_id="1") == "y" * 500
