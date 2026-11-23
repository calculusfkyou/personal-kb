import subprocess
import threading
from pathlib import Path

import httpx
import openai
import pytest

import kb.ask
import kb.config
import kb.index
import kb.llm
import kb.note
from kb.app.api import Api
from kb.edit import Edit

SLEEP = "notes/private/睡眠.md"


def offline(*a, **k):
    raise openai.APIConnectionError(request=httpx.Request("GET", "http://localhost:1234/v1"))


@pytest.fixture
def vault(tmp_path, monkeypatch) -> Path:
    v = tmp_path / "vault"
    (v / SLEEP).parent.mkdir(parents=True)
    (v / SLEEP).write_text("# 睡眠\n\n## 作息\n- 12 點半睡\n", encoding="utf-8")
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: [Edit("append", SLEEP, "- 11 點睡", section="作息")])
    return v


@pytest.fixture
def index_calls(monkeypatch) -> list:
    calls = []

    def fake_build_index():
        calls.append(1)
        return 1, 1, 0
    monkeypatch.setattr(kb.index, "build_index", fake_build_index)
    return calls


def snapshot(v: Path) -> dict[str, str]:
    return {p.relative_to(v).as_posix(): p.read_text(encoding="utf-8") for p in v.rglob("*") if p.is_file()}


def test_save_note_writes_and_indexes(vault, index_calls):
    api = Api(vault)
    p = api.preview_note("最近都 11 點睡", None, "m")
    assert p["ok"] and p["id"] and "+- 11 點睡" in p["diff"]
    r = api.save_note(p["id"])
    assert r["ok"], r
    assert "（來源：[[inbox/" in (vault / SLEEP).read_text(encoding="utf-8")
    assert index_calls == [1]


def test_save_twice_rejected(vault, index_calls):
    api = Api(vault)
    pid = api.preview_note("最近都 11 點睡", None, "m")["id"]
    assert api.save_note(pid)["ok"]
    r = api.save_note(pid)
    assert not r["ok"] and "已經存檔或取消" in r["error"]
    assert len(list((vault / "inbox").glob("*.md"))) == 1


def test_save_after_cancel_rejected(vault, index_calls):
    api = Api(vault)
    pid = api.preview_note("最近都 11 點睡", None, "m")["id"]
    before = snapshot(vault)
    assert api.cancel_note(pid)["ok"]
    assert not api.save_note(pid)["ok"]
    assert snapshot(vault) == before


def test_save_changed_note_rejected(vault, index_calls):
    api = Api(vault)
    pid = api.preview_note("最近都 11 點睡", None, "m")["id"]
    (vault / SLEEP).write_text("使用者改的", encoding="utf-8")
    r = api.save_note(pid)
    assert not r["ok"] and "被改動過" in r["error"] and "記下來" in r["error"] and "kb note" not in r["error"]


def test_save_file_exists_is_expected_error(vault, index_calls, capsys):
    api = Api(vault)
    pid = api.preview_note("最近都 11 點睡", None, "m")["id"]
    (vault / "inbox").mkdir()
    (vault / "inbox" / f"{api._previews[pid].stamp}.md").write_text("已經有了", encoding="utf-8")
    r = api.save_note(pid)
    assert not r["ok"] and "檔案已經存在" in r["error"] and "未預期" not in r["error"]
    assert "Traceback" not in capsys.readouterr().err


def test_save_ok_when_index_fails(vault, monkeypatch):
    monkeypatch.setattr(kb.index, "build_index", offline)
    api = Api(vault)
    r = api.save_note(api.preview_note("最近都 11 點睡", None, "m")["id"])
    assert r["ok"] and "索引沒有更新" in r["index"]


def test_preview_no_changes(vault, monkeypatch):
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: [])
    r = Api(vault).preview_note("沒事", None, "m")
    assert r["ok"] and r["id"] is None and "不需要修改" in r["message"]


def test_preview_non_local_refused(vault, monkeypatch):
    monkeypatch.setattr(kb.config, "LLM_BASE_URL", "https://api.example.com/v1")
    r = Api(vault).preview_note("x", None, "m")
    assert not r["ok"] and "本機" in r["error"] and "kb note" not in r["error"]


def test_preview_lm_offline_message(vault, monkeypatch):
    monkeypatch.setattr(kb.note, "propose", offline)
    r = Api(vault).preview_note("x", None, "m")
    assert r == {"ok": False, "error": f"連不上 LM Studio（{kb.config.LLM_BASE_URL}），請先在 LM Studio 的 Developer 頁面開啟 Server。"}


def test_preview_failed_message(vault, monkeypatch):
    def bad(*a, **k):
        raise ValueError("模型回傳的不是合法的 JSON")
    monkeypatch.setattr(kb.note, "propose", bad)
    r = Api(vault).preview_note("x", None, "m")
    assert not r["ok"] and "合法的 JSON" in r["error"] and "--model" not in r["error"]


def test_api_lm_offline_message(vault, monkeypatch):
    monkeypatch.setattr(kb.ask, "ask", offline)
    r = Api(vault).ask("幾點睡", "m")
    assert r == {"ok": False, "error": f"連不上 LM Studio（{kb.config.LLM_BASE_URL}），請先在 LM Studio 的 Developer 頁面開啟 Server。"}


def test_status_without_lm(vault, monkeypatch):
    monkeypatch.setattr(kb.llm.client.models, "list", offline)
    monkeypatch.setattr(kb.index, "pending_notes", lambda v: [])
    r = Api(vault).status()
    assert r["ok"] and not r["lm"] and r["models"] == [] and r["notes"] == 1 and r["pending"] == 0


def test_status_missing_vault(tmp_path):
    r = Api(tmp_path / "沒有").status()
    assert not r["ok"] and "找不到 vault 資料夾" in r["error"]


def test_open_note_rejects_outside_path(vault, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    api = Api(vault)
    assert not api.open_note("../../etc/passwd")["ok"]
    assert not api.open_note("notes/private/不存在.md")["ok"]
    assert calls == []
    assert api.open_note(SLEEP)["ok"] and len(calls) == 1


def test_busy_rejects_second_write(vault, index_calls):
    api = Api(vault)
    api.busy_lock.acquire()
    r = api.update_index()
    assert not r["ok"] and "處理中" in r["error"] and index_calls == []


def test_evaluate_missing_file(vault, tmp_path):
    r = Api(vault).evaluate(str(tmp_path / "無.yaml"), False, "m")
    assert not r["ok"] and "找不到題目檔" in r["error"]


def test_import_file_writes_once(vault, index_calls, tmp_path):
    src = tmp_path / "會議.txt"
    src.write_text("今天討論了睡眠\n", encoding="utf-8")
    api = Api(vault)
    r = api.import_file(str(src))
    assert r["ok"] and r["name"] == "會議.md" and index_calls == [1]
    first = (vault / "imported" / "會議.md").read_text(encoding="utf-8")
    assert "今天討論了睡眠" in first
    src.write_text("改過的內容\n", encoding="utf-8")
    r = api.import_file(str(src))
    assert not r["ok"] and "已經存在" in r["error"] and index_calls == [1]
    assert (vault / "imported" / "會議.md").read_text(encoding="utf-8") == first


def test_api_holds_no_window_or_module(vault):
    # pywebview 讓頁面用 getattr 走任何屬性路徑；Window、模組都能一路摸到 os.system
    lock = type(threading.Lock())
    api = Api(vault)
    assert not [k for k in vars(api) if "window" in k.lower()]
    assert all(isinstance(v, (str, dict, lock)) for v in vars(api).values()), vars(api)
