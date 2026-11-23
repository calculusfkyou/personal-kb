import pytest

import kb.config
import kb.note
from kb.edit import Edit
from kb.service import (ChangedSincePreview, ConvertError, NotLocal, ProposeFailed, preview_note, save_note)

SLEEP = "notes/private/睡眠.md"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    v = tmp_path / "vault"
    (v / SLEEP).parent.mkdir(parents=True)
    (v / SLEEP).write_text("# 睡眠\n\n## 作息\n- 12 點半睡\n", encoding="utf-8")
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: [Edit("append", SLEEP, "- 11 點睡", section="作息")])
    return v


def snapshot(v):
    return {p.relative_to(v).as_posix(): p.read_text(encoding="utf-8") for p in v.rglob("*") if p.is_file()}


def test_preview_writes_nothing(vault):
    before = snapshot(vault)
    p = preview_note(vault, "最近都 11 點睡", None, "m")
    assert snapshot(vault) == before
    assert p.kinds == {SLEEP: "修改"} and "+- 11 點睡" in p.diff


def test_save_note_writes(vault):
    save_note(vault, preview_note(vault, "最近都 11 點睡", None, "m"))
    assert "（來源：[[inbox/" in (vault / SLEEP).read_text(encoding="utf-8")
    assert len(list((vault / "inbox").glob("*.md"))) == 1


def test_save_note_rejects_changed_note(vault):
    p = preview_note(vault, "最近都 11 點睡", None, "m")
    (vault / SLEEP).write_text("使用者改的", encoding="utf-8")
    with pytest.raises(ChangedSincePreview):
        save_note(vault, p)
    assert (vault / SLEEP).read_text(encoding="utf-8") == "使用者改的"
    assert not (vault / "inbox").exists()


def test_preview_refuses_non_local(vault, monkeypatch):
    called = []
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: called.append(1))
    monkeypatch.setattr(kb.config, "LLM_BASE_URL", "https://api.example.com/v1")
    with pytest.raises(NotLocal):
        preview_note(vault, "x", None, "m")
    assert not called


def test_preview_propose_failure(vault, monkeypatch):
    def bad(*a, **k):
        raise ValueError("x")
    monkeypatch.setattr(kb.note, "propose", bad)
    with pytest.raises(ProposeFailed) as e:
        preview_note(vault, "x", None, "m")
    assert e.value.reason == "x"


def test_preview_no_changes_returns_none(vault, monkeypatch):
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: [])
    assert preview_note(vault, "x", None, "m") is None


def test_convert_existing_imported(vault, tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: called.append(1))
    (vault / "imported").mkdir()
    (vault / "imported" / "講義.md").write_text("舊的", encoding="utf-8")
    f = tmp_path / "講義.txt"
    f.write_text("內容", encoding="utf-8")
    with pytest.raises(ConvertError, match="已經存在"):
        preview_note(vault, "x", f, "m")
    assert not called


def test_preview_style_notice(vault, monkeypatch):
    (vault / "style.md").write_text("# 寫作偏好\n- 簡短\n", encoding="utf-8")
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: [Edit("append", "style.md", "- 用條列", section="寫作偏好")])
    p = preview_note(vault, "x", None, "m")
    assert any("style.md" in n for n in p.notices)
