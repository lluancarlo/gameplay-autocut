"""Every test gets its own empty cache/."""

import pytest

from src import config, youtube


@pytest.fixture(autouse=True)
def own_cache(tmp_path_factory, monkeypatch):
    real = config.DATA_DIR
    cache = tmp_path_factory.mktemp("app") / "cache"
    account = cache / "account"
    monkeypatch.setattr(config, "DATA_DIR", cache)
    monkeypatch.setattr(youtube, "FOLDER", account)
    monkeypatch.setattr(youtube, "CLIENT_FILE", account / "client_secret.json")
    monkeypatch.setattr(youtube, "TOKEN_FILE", account / "token.json")
    return real
