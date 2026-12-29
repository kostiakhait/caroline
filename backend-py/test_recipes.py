"""app/recipes.py -- earlier ways of doing tasks, found at once. Run: python -m pytest test_recipes.py -q"""
from app import recipes as r

MAIL = "To check mail across accounts: call email_list_messages_batch with all accounts, report the important ones, mark the rest read."


def test_words_are_stems_without_stop_words():
    assert r.words("Проверь почту и отчитайся") == r.words("проверь ПОЧТА, отчитайся")
    assert "the" not in r.words("check the mail")


def test_a_similar_request_finds_the_recipe_and_a_different_one_does_not(tmp_path):
    ws = str(tmp_path)
    r.add(ws, "Проверь почту и отчитайся", MAIL)
    assert r.find(ws, "Проверь почту")[0]["method"] == MAIL
    assert r.find(ws, "Проверь почту и расскажи что нового")                  # shares the main words
    assert not r.find(ws, "Забронируй столик в ресторане на пятницу")
    assert r.block(ws, "Проверь почту").count(MAIL) == 1 and "ignore it" in r.block(ws, "Проверь почту")


def test_the_same_kind_of_request_replaces_its_recipe(tmp_path):
    ws = str(tmp_path)
    r.add(ws, "Проверь почту и отчитайся", "old way")
    r.add(ws, "Проверь почту и отчитайся", "new way")
    assert [x["method"] for x in r._load(ws)] == ["new way"]


def test_nothing_found_is_an_empty_block_and_use_is_counted(tmp_path):
    ws = str(tmp_path)
    assert r.block(ws, "что-нибудь") == ""
    r.add(ws, "Check the mail and report", MAIL)
    r.block(ws, "check mail")
    assert r._load(ws)[0]["uses"] == 1


def test_a_bad_file_is_no_recipes(tmp_path):
    (tmp_path / r.FILE).write_text("not json", encoding="utf-8")
    assert r.block(str(tmp_path), "Проверь почту") == ""


def test_no_count_cap_and_the_untouched_ones_move_to_the_archive_and_are_still_found(tmp_path, monkeypatch):
    ws = str(tmp_path)
    word = lambda i, salt: "".join("абвгдежзиклмнопрстуф"[(i * 7 + salt * 13 + k * 3) % 20] + "абвгдежзиклмнопрстуф"[(i // 20 + k + salt) % 20] for k in range(3))
    ask = lambda i: f"{word(i, 1)} {word(i, 2)} {word(i, 5)}"
    for i in range(250):
        r.add(ws, ask(i), f"способ {i}")
    assert len(r._load(ws)) + len(r._load(ws, r.ARCHIVE_FILE)) == 250        # nothing dropped
    later = r.time.time() + (r.HOT_DAYS + 1) * 86400
    monkeypatch.setattr(r.time, "time", lambda: later)
    r.add(ws, "Проверь почту и отчитайся", MAIL)
    assert [x["method"] for x in r._load(ws)] == [MAIL]
    assert len(r._load(ws, r.ARCHIVE_FILE)) == 250
    assert "способ 7" in r.block(ws, ask(7))       # found in the archive
    assert any(x["method"] == "способ 7" for x in r._load(ws))               # and hot again


def test_a_long_method_is_kept_whole_and_shown_as_a_digest_with_its_id(tmp_path):
    ws = str(tmp_path)
    long = " ".join(f"Шаг {i}: сделать то-то и то-то." for i in range(200))
    r.add(ws, "Проверь почту и отчитайся", long)
    kept = r._load(ws)[0]
    assert kept["method"] == long
    shown = r.block(ws, "Проверь почту")
    assert long not in shown and kept["id"] in shown and "recipe_get" in shown
    head = shown.split("\n- ", 1)[1].split(" [...]")[0]
    assert head.endswith(".") and len(head) <= r.DIGEST_CHARS
    assert r.get(ws, kept["id"])["method"] == long


def test_recipe_get_tool_gives_the_whole_method(tmp_path, monkeypatch):
    import asyncio
    from app.plugins import recipes_plugin

    monkeypatch.setattr(recipes_plugin, "WORKSPACE_DIR", str(tmp_path))
    r.add(str(tmp_path), "Проверь почту и отчитайся", MAIL)
    rid = r._load(str(tmp_path))[0]["id"]
    assert MAIL in asyncio.run(recipes_plugin.recipe_get({"id": rid}, None))["text"]
    assert asyncio.run(recipes_plugin.recipe_get({"id": "nope"}, None))["is_error"]
