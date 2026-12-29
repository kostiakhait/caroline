"""A long letter is read in blocks aligned to paragraphs and sentences (owner's order 2026-12-29).
Run: python -m pytest test_mail_body_blocks.py -q"""
from app.context_cap import block_end
from app.plugins import email_plugin as ep


def _letter(paragraphs: int) -> str:
    return "\n\n".join(" ".join(f"Предложение {p}.{s} о деле, со словами и цифрами {p * s}." for s in range(30))
                       for p in range(paragraphs))


def test_a_block_ends_at_a_paragraph_and_the_blocks_give_the_whole_letter():
    text = _letter(40)
    assert len(text) > 3 * ep.EMAIL_BODY_MAX_CHARS
    pieces, offset = [], 0
    while True:
        data = {"text": text}
        ep._truncate_body(data, offset)
        body = data["text"].split("\n\n[... body truncated:")[0]
        pieces.append(body)
        if "bodyOffset=" not in data["text"]:
            break
        assert body.endswith("\n\n") and len(body) <= ep.EMAIL_BODY_MAX_CHARS
        offset = int(data["text"].rsplit("bodyOffset=", 1)[1].split()[0])
        assert offset == sum(len(p) for p in pieces)
    assert "".join(pieces) == text


def test_without_paragraphs_a_block_ends_at_a_sentence_else_a_word():
    sentences = " ".join(f"Фраза номер {i} кончается точкой." for i in range(2000))
    cut = block_end(sentences, 0, 20_000)
    assert sentences[:cut].endswith(".") and sentences[cut] == " "
    words = " ".join(["слово"] * 10_000)
    cut = block_end(words, 0, 20_000)
    assert words[:cut].endswith(" ") and cut <= 20_000


def test_html_ends_at_a_tag_and_a_short_text_is_whole():
    html = "<p>" + "</p><p>".join("абзац текста " * 20 for _ in range(200)) + "</p>"
    cut = block_end(html, 0, 20_000, markup=True)
    assert html[:cut].endswith(">")
    assert block_end("короткое письмо", 0, 20_000) == len("короткое письмо")
    data = {"text": "короткое письмо"}
    ep._truncate_body(data, 0)
    assert data == {"text": "короткое письмо"}
