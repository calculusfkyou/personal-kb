import pytest

import kb.cli
import kb.config


@pytest.fixture(autouse=True)
def private_data(tmp_path, monkeypatch):
    """設定檔和 Chroma 都在 kb.config.DATA 底下，vault 也改到 tmp_path：忘了 patch 的測試會失敗，不會讀寫真的 data/、vault/。"""
    monkeypatch.setattr(kb.config, "DATA", tmp_path / "data")
    monkeypatch.setattr(kb.config, "VAULT", tmp_path / "vault")
    monkeypatch.setattr(kb.cli, "VAULT", tmp_path / "vault")  # cli 在 import 時就拿了 VAULT
