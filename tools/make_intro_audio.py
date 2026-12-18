"""Voices app/intro_texts.py into one MP3 per language, with the voice Caroline speaks that language with.
Run from backend-py with Caroline's own Python:   python ../tools/make_intro_audio.py <out dir> [lang ...]
Needs the network (the speech service of edge-tts is free). Prints the length of every file. Only a language the free service refuses goes to Camerlengo's paid voice."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend-py"))

from app.intro_texts import TEXTS  # noqa: E402
from app.local_edge_tts import EdgeTtsOptions, synthesize_sentences_in_parallel  # noqa: E402
from app.plugins.voice_api import _edge_voice_for_language  # noqa: E402


async def main(out: Path, langs: list[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for lang in langs or sorted(TEXTS):
        text = TEXTS[lang]
        voice = await _edge_voice_for_language("Nova", lang)   # her female voice of the language; never Camerlengo's paid one
        if voice is None:
            print(f"{lang}: no local voice, skipped", flush=True)
            continue
        try:
            audio = await synthesize_sentences_in_parallel(text, EdgeTtsOptions(voice=voice, max_chunk_chars=1800, max_retries=3))
        except Exception as exc:   # the free service does not serve some voices (Russian, 2026-12-18): Camerlengo's, once, a few cents
            print(f"{lang}: free voice failed ({str(exc)[:60]}), Camerlengo's voice", flush=True)
            import base64
            from app.plugins.voice_api import synthesize_speech
            audio = base64.b64decode(await synthesize_speech(text, voice="Nova", language=lang))
        (out / f"{lang}.mp3").write_bytes(audio)
        print(f"{lang}: {len(audio) / 1e6:.2f} MB", flush=True)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2:]))
