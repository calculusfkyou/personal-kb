import pytest

import kb.config
import kb.service as service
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


def _long_file(tmp_path):
    f = tmp_path / "長.txt"
    f.write_text("字" * (kb.note.MAX_ATTACH_CHARS + 1), encoding="utf-8")
    return f


def test_preview_attachment_notice_via_notify(vault, tmp_path, monkeypatch):
    got = []
    p = preview_note(vault, "x", _long_file(tmp_path), "m", notify=got.append)
    assert len(got) == 1 and "附加檔案太長" in got[0]
    assert not any("附加檔案太長" in n for n in p.notices)

    got.clear()
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    (vault / "imported").mkdir(exist_ok=True)
    with pytest.raises(ProposeFailed):
        preview_note(vault, "x", _long_file(tmp_path), "m", notify=got.append)
    assert len(got) == 1


def test_cli_attachment_notice_before_diff(vault, tmp_path, monkeypatch):
    import kb.cli
    from typer.testing import CliRunner

    monkeypatch.setattr(kb.cli, "VAULT", vault)
    r = CliRunner().invoke(kb.cli.app, ["note", "x", "--file", str(_long_file(tmp_path))], input="n\n")
    assert 0 <= r.output.index("附加檔案太長") < r.output.index("+- 11 點睡")


def test_service_lint_non_local_hint(vault, monkeypatch):
    monkeypatch.setattr(kb.config, "LLM_BASE_URL", "https://api.example.com/v1")
    issues, hint = service.lint(vault, True, "m")
    assert hint == "LLM 檢查只能使用本機的模型，這次只做程式檢查。"
    assert isinstance(issues, list)


def test_convert_ok(vault, tmp_path):
    f = tmp_path / "講義.txt"
    f.write_text("講義內容", encoding="utf-8")
    name, text = service.convert(vault, f)
    assert name == "講義.md" and "講義內容" in text


# --- 總覽用的兩個查詢 ---
import kb.index
from kb.edit import append_log, recent_changes
from kb.notes import load_chunks


class FakeCol:
    def __init__(self, items):  # items: [(id, path)]
        self.items = items

    def get(self, include=None):
        return {"ids": [i for i, _ in self.items], "metadatas": [{"path": p} for _, p in self.items]}


def two_notes(tmp_path):
    for n in "ab":
        f = tmp_path / f"notes/private/{n}.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"# {n}\n\n## 段\n- 內容 {n}\n", encoding="utf-8")
    return tmp_path


def test_pending_notes_empty_index(tmp_path, monkeypatch):
    v = two_notes(tmp_path)
    monkeypatch.setattr(kb.index, "collection", lambda vault: FakeCol([]))
    assert kb.index.pending_notes(v) == ["notes/private/a.md", "notes/private/b.md"]


def test_pending_notes_up_to_date(tmp_path, monkeypatch):
    v = two_notes(tmp_path)
    items = [(kb.index.chunk_id(c.path, c.text), c.path) for c in load_chunks(v)]
    monkeypatch.setattr(kb.index, "collection", lambda vault: FakeCol(items))
    assert kb.index.pending_notes(v) == []


def test_pending_notes_deleted_note(tmp_path, monkeypatch):
    v = two_notes(tmp_path)
    items = [(kb.index.chunk_id(c.path, c.text), c.path) for c in load_chunks(v)]
    items.append(("old", "notes/private/gone.md"))
    monkeypatch.setattr(kb.index, "collection", lambda vault: FakeCol(items))
    assert kb.index.pending_notes(v) == ["notes/private/gone.md"]


def test_recent_changes_order(tmp_path):
    append_log(tmp_path, "2026-11-08-000000", {"a": "新增"}, None)
    append_log(tmp_path, "2026-11-09-000000", {"b": "修改"}, "x.pdf")
    got = recent_changes(tmp_path)
    assert got[0] == {"stamp": "2026-11-09-000000", "kind": "修改", "page": "b"}
    assert len(got) == 2


def test_recent_changes_no_log(tmp_path):
    assert recent_changes(tmp_path) == []


def test_preview_rejects_note_changed_during_preview(vault, monkeypatch):
    real = service._snapshot

    def obsidian_saves_first(v, changes):  # Obsidian 在產生修改之後、存快照之前存檔
        (vault / SLEEP).write_text("# 睡眠\n\n## 作息\n- Obsidian 剛改的\n", encoding="utf-8")
        return real(v, changes)
    monkeypatch.setattr(service, "_snapshot", obsidian_saves_first)
    with pytest.raises(ProposeFailed):
        preview_note(vault, "最近都 11 點睡", None, "m")


def test_preview_diff_shows_version_that_save_compares(vault, monkeypatch):
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: [Edit("delete", SLEEP)])
    real = service._snapshot

    def obsidian_saves_first(v, changes):  # 產生修改之後、存快照之前，Obsidian 存了新版本
        (vault / SLEEP).write_text("# 睡眠\n\n- Obsidian 剛改的\n", encoding="utf-8")
        return real(v, changes)
    monkeypatch.setattr(service, "_snapshot", obsidian_saves_first)
    p = preview_note(vault, "刪掉睡眠", None, "m")
    assert "Obsidian 剛改的" in p.diff  # 要刪的是新版本，預覽就要顯示新版本
