import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import reveal  # noqa: E402
from fake_reveal import FakeReveal  # noqa: E402


@pytest.fixture
def api(tmp_path, monkeypatch):
    """A fresh fake Reveal account; the CLI talks to it instead of the network."""
    fake = FakeReveal()
    monkeypatch.setattr(reveal, "TOKEN_FILE", tmp_path / "tokens.json")
    monkeypatch.setattr(reveal, "CONFIG_FILE", tmp_path / "config.toml")
    reveal._save_tokens({"access_token": "a", "id_token": "i", "refresh_token": "r", "expires_at": time.time() + 3600})
    monkeypatch.setattr(reveal.Client, "request", lambda self, m, p, params=None, body=None: fake.request(m, p, params, body))
    monkeypatch.setattr(reveal.requests, "get", fake.download)
    monkeypatch.setattr(reveal.time, "sleep", lambda s: None)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    monkeypatch.setenv("TZ", "America/Chicago")
    if hasattr(time, "tzset"):
        time.tzset()
    return fake


@pytest.fixture
def run(capsys):
    """Run the CLI; returns (exit_code, stdout + stderr)."""
    def _run(*args):
        code = 0
        try:
            reveal.main(list(args))
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (1 if e.code else 0)
            if isinstance(e.code, str):
                print(e.code)
        out = capsys.readouterr()
        return code, out.out + out.err
    return _run
