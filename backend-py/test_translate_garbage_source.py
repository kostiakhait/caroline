"""translate_text's garbage check against the source (2026-11-23): a tell the original reply has itself -- an apology,
a bracket at the start, a name with Ukrainian letters -- does not throw a correct translation away; a translator's own
refusal or JSON still does. Run: python -m pytest test_translate_garbage_source.py -q"""

from app.plugins.voice_api import _looks_like_narration_garbage as garbage

RU = "Russian"


def test_an_apologising_reply_keeps_its_translation():
    src = "I'm sorry, I can't open the file: it is damaged. Send it again and I will try once more."
    tr = "Извините, не могу открыть файл: он повреждён. Пришлите его ещё раз, и я попробую снова."
    assert garbage(tr, RU, max_chars=1000)                       # without the source: thrown away, as before
    assert not garbage(tr, RU, max_chars=1000, source=src)


def test_the_translators_own_refusal_is_still_garbage():
    assert garbage("Извините, не могу помочь с этим.", RU, max_chars=1000, source="The report is attached, three pages.")
    # a source that mentions "can't" somewhere does not excuse a short refusal in place of its translation
    src = "The store can't deliver today, so I booked the pickup for Friday at 10 and paid the deposit of 20 euros."
    assert garbage("Извините, не могу помочь с этим запросом.", RU, max_chars=1000, source=src)


def test_a_bare_cant_in_a_short_source_excuses_no_refusal():
    """2026-12-31: "can't" said in passing is no apology; the translator's refusal of about the same length is still garbage."""
    assert garbage("I'm sorry, I cannot help with that.", "English", max_chars=1000, source="Ты не прогадаешь с этим, не удалось бы лучше!")
    assert garbage("I'm sorry, I cannot help with that.", "English", max_chars=1000, source="You can't go wrong with this one!")


def test_a_source_that_refuses_or_apologises_in_its_own_words_keeps_its_translation():
    src = "Не могу помочь с налогами, но вот список бухгалтеров рядом с вами."
    assert not garbage("I can't help with taxes, but here is a list of accountants near you.", "English", max_chars=1000, source=src)
    src = "Вибачте, не можу відкрити цей сайт: він не відповідає."
    assert not garbage("Sorry, I can't help with opening this site: it does not answer.", "English", max_chars=1000, source=src)


def test_brackets_and_ukrainian_names_from_the_source_are_kept():
    assert not garbage("[1] Первый пункт: билеты.", RU, max_chars=1000, source="[1] First item: the tickets.")
    assert garbage('{"text": "Готово"}', RU, max_chars=1000, source="Done.")
    src = "The «Сторінка товару» page of Foxtrot shows the price."
    assert not garbage("Страница «Сторінка товару» на Foxtrot показывает цену.", RU, max_chars=1000, source=src)
    assert garbage("Сторінка товару показує ціну.", RU, max_chars=1000, source="The product page shows the price.")


def test_the_narration_draft_check_is_unchanged():
    assert garbage("I'm sorry, I can't help with that.", draft_only=True)
