import json
from pathlib import Path

import pytest

import kb.config
import kb.index
from kb.config import chroma_dir
from kb.notes import is_note, is_private, load_chunks, load_links, md_files


def write(vault: Path, rel: str, text: str) -> None:
    f = vault / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")


def test_is_private():
    assert not is_private("notes/shared/a.md")
    for path in ["notes/private/a.md", "inbox/a.md", "imported/a.md", "imported/shared/a.md"]:
        assert is_private(path)


def test_load_chunks_scope(tmp_path):
    for rel in [
        "notes/private/a.md", "imported/b.md", "inbox/c.md",
        "index.md", "log.md", "style.md", ".trash/d.md",
    ]:
        write(tmp_path, rel, "# t\n內容")
    write(tmp_path, "頂層.md", "# t\n內容")
    assert {c.path for c in load_chunks(tmp_path)} == {"notes/private/a.md", "imported/b.md", "頂層.md"}


@pytest.mark.parametrize("rel, expected", [
    ("日記.md", True), ("專案/a.md", True), ("notes/private/a.md", True), ("notes/shared/a.md", True),
    ("inbox/a.md", False), ("imported/a.md", False), ("index.md", False), ("log.md", False),
    ("style.md", False), ("notes/index.md", True), (".trash/a.md", False), (".obsidian/a.md", False),
    ("a/.hidden/b.md", False), ("../a.md", False), ("/etc/a.md", False), ("a.txt", False), ("Inbox/a.md", False),
])
def test_is_note(rel, expected):
    assert is_note(rel) is expected


def test_switch_vault_at_runtime(tmp_path, monkeypatch):
    for name in ("a", "b"):
        write(tmp_path / name, f"{name}.md", "# t\n內容")
    monkeypatch.setattr(kb.config, "VAULT", tmp_path / "a")
    assert [rel for _, rel in md_files()] == ["a.md"]
    monkeypatch.setattr(kb.config, "VAULT", tmp_path / "b")
    assert [rel for _, rel in md_files()] == ["b.md"]
    assert [c.path for c in load_chunks()] == ["b.md"]
    assert kb.index.pending_notes() == ["b.md"]  # Chroma 在 conftest 改過的 tmp DATA 底下


def test_vault_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("KB_VAULT", raising=False)
    assert kb.config.load_vault() == kb.config.ROOT / "vault"  # 沒有設定檔
    settings = kb.config.DATA / "settings.json"
    settings.parent.mkdir(parents=True)
    for broken in ("{壞掉", "[]", '{"vault": 1}', ""):
        settings.write_text(broken, encoding="utf-8")
        assert kb.config.load_vault() == kb.config.ROOT / "vault"
    kb.config.save_vault(tmp_path / "v")
    assert json.loads(settings.read_text(encoding="utf-8")) == {"vault": str(tmp_path / "v")}
    assert kb.config.load_vault() == kb.config.VAULT == tmp_path / "v"
    monkeypatch.setenv("KB_VAULT", str(tmp_path / "env"))
    assert kb.config.load_vault() == tmp_path / "env"


def test_links_use_stem(tmp_path):
    write(tmp_path, "notes/private/a.md", "見 [[inbox/2026-11-08-153000]]、[[b]]、[[v1.0 計畫]]")
    assert load_links(tmp_path)["a"] == {"2026-11-08-153000", "b", "v1.0 計畫"}


def test_index_md_not_a_link_source(tmp_path):
    write(tmp_path, "index.md", "- [[a]]")
    write(tmp_path, "notes/private/a.md", "沒有連結")
    assert "a" not in load_links(tmp_path)


def test_chroma_dir_differs_per_vault():
    assert chroma_dir(Path("vault")) != chroma_dir(Path("other/vault"))


def test_folder_rules_ignore_case():
    from kb.notes import in_folder, is_indexed
    assert in_folder("Imported/x.md", "imported") and not is_note("Imported/x.md") and is_indexed("Imported/x.md")
    assert not is_indexed("INBOX/x.md")


def test_conftest_points_vault_at_tmp(tmp_path):
    import kb.cli
    assert kb.config.VAULT == kb.cli.VAULT == tmp_path / "vault"


def test_md_files_skips_broken_symlink(tmp_path):
    from kb.notes import md_files
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "壞掉.md").symlink_to(tmp_path / "不存在.md")
    assert [rel for _, rel in md_files(tmp_path)] == ["a.md"]


def test_md_files_skips_symlinks(tmp_path_factory):
    vault, out = tmp_path_factory.mktemp("v"), tmp_path_factory.mktemp("out")
    (out / "外面.md").write_text("x", encoding="utf-8")
    (vault / "notes/private").mkdir(parents=True)
    (vault / "notes/shared").mkdir(parents=True)
    (vault / "notes/private/秘密.md").write_text("x", encoding="utf-8")
    (vault / "外面.md").symlink_to(out / "外面.md")
    (vault / "notes/shared/偷看.md").symlink_to(vault / "notes/private/秘密.md")
    assert [rel for _, rel in md_files(vault)] == ["notes/private/秘密.md"]


def test_llm_client_does_not_follow_redirects():
    import kb.llm
    assert kb.llm.client._client.follow_redirects is False
