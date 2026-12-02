"""WhatsApp and Messenger keep their unread baseline across runs, so a start reads what came while Caroline was away."""

import pytest

from app import messenger_channel as ms
from app import whatsapp_channel as wa


@pytest.mark.parametrize("module, value", [(wa, 3), (ms, "see you at 5")])
def test_the_baseline_survives_a_restart(module, value, tmp_path, monkeypatch):
    monkeypatch.setattr(module, "messenger_secrets_dir", lambda ws, name: tmp_path / name)
    assert module._load_baseline("self") is None                            # the very first run
    module._save_baseline("self", {"Anna": value})
    assert module._load_baseline("self") == {"Anna": value}
