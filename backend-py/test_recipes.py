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
