"""Instruction memory: nothing is pushed out or cut, two tiers (in full / by topic), repeats, rendering."""

from app import instruction_memory as im


def test_add_and_render(tmp_path):
    item, evicted, repeated = im.add_instruction(str(tmp_path), "Отчитывайся строго по поручению", 5)
    assert not repeated and not evicted and item.priority == 5
    text = im.instruction_memory_system_prompt_clause(str(tmp_path))
    assert "Отчитывайся строго по поручению" in text and f"({item.id})" in text


def test_empty_renders_nothing(tmp_path):
    assert im.instruction_memory_system_prompt_clause(str(tmp_path)) == ""


def test_repeat_is_not_duplicated_and_raises_rank(tmp_path):
    a, _, _ = im.add_instruction(str(tmp_path), "Никогда не предлагай лишнего.", 2)
    b, _, repeated = im.add_instruction(str(tmp_path), "никогда не предлагай лишнего", 4)
    assert repeated and b.id == a.id and b.use_count == 2 and b.priority == 4
    assert len(im.load_instructions(str(tmp_path))) == 1


def test_nothing_is_ever_pushed_out(tmp_path):
    ws = str(tmp_path)
    ids = []
    for n in range(80):
        item, evicted, _ = im.add_instruction(ws, f"rule number {n} " + "x" * 600, 1 + n % 5)
        assert evicted == []
        ids.append(item.id)
    stored = im.load_instructions(ws)
    assert {i.id for i in stored} == set(ids)
    assert all(len(i.text) > 600 for i in stored)          # no text is cut either


def test_high_priority_in_full_the_rest_as_a_reminder(tmp_path):
    ws = str(tmp_path)
    hard, _, _ = im.add_instruction(ws, "Never write to the yacht group", 5)
    mild, _, _ = im.add_instruction(ws, "Prefer short answers when summarising the weekly mail digest for the owner", 2)
    text = im.instruction_memory_system_prompt_clause(ws)
    assert "Never write to the yacht group" in text and f"({hard.id})" in text
    assert "Prefer short answers when summarising the weekly mail digest for the owner" not in text   # not in full
    assert f"({mild.id}) Prefer short answers when summarising the weekly ..." in text            # the topic is
    assert "1 more standing instructions" in text and "instruction_list" in text


def test_only_low_priority_still_gives_the_reminder(tmp_path):
    ws = str(tmp_path)
    im.add_instruction(ws, "Mind the plant", 1)
    text = im.instruction_memory_system_prompt_clause(ws)
    assert "Standing instructions from your owner" not in text and "Mind the plant" in text


def test_find_by_topic_words(tmp_path):
    ws = str(tmp_path)
    a, _, _ = im.add_instruction(ws, "Never report LinkedIn job alerts", 2)
    im.add_instruction(ws, "Always write dates in ISO form", 2)
    items = im.load_instructions(ws)
    assert [i.id for i in im.find(items, "linkedin alerts")] == [a.id]
    assert len(im.find(items, "")) == 2 and im.find(items, "yacht") == []


def test_forget_and_applied(tmp_path):
    ws = str(tmp_path)
    item, _, _ = im.add_instruction(ws, "rule")
    assert im.mark_applied(ws, item.id).use_count == 2
    assert im.mark_applied(ws, "nope") is None
    assert im.forget_instruction(ws, item.id) and not im.forget_instruction(ws, item.id)


def test_empty_rejected_and_long_text_kept_whole(tmp_path):
    item, _, _ = im.add_instruction(str(tmp_path), "z" * 5000)
    assert len(item.text) == 5000
    try:
        im.add_instruction(str(tmp_path), "   ")
        assert False
    except ValueError:
        pass
