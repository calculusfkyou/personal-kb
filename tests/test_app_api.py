import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest

import kb.ask
import kb.config
import kb.index
import kb.llm
import kb.note
import kb.app.api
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
    assert r["ok"] and r["id"] is None and "不用寫進筆記" in r["message"] and "記在日記" in r["message"]


def test_preview_no_changes_with_file(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(kb.note, "propose", lambda *a, **k: [])
    f = tmp_path / "會議.txt"
    f.write_text("內容\n", encoding="utf-8")
    r = Api(vault).preview_note("我可以寫日記嗎", str(f), "m")
    assert r["ok"] and r["id"] is None and "附檔有送給 AI" in r["message"]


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
    assert r["ok"] and not r["lm"] and r["models"] == [] and r["notes"] == 1 and r["pending"] == 0 and r["loaded"] is None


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


def test_update_index_message(vault, index_calls):
    r = Api(vault).update_index()
    assert r == {"ok": True, "message": "索引已更新：這次新增 1 個段落、移除 0 個，知識庫一共 1 個段落。"}


def test_loaded_models(monkeypatch):
    data = {"data": [{"id": "a", "state": "loaded"}, {"id": "b", "state": "not-loaded"}]}
    seen = []

    def fake_get(url, **k):
        seen.append((url, k.get("trust_env")))
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    assert kb.app.api._loaded_models() == ["a"]
    assert seen == [(kb.config.LLM_BASE_URL.removesuffix("/v1") + "/api/v0/models", False)]
    monkeypatch.setattr(httpx, "get", lambda url, **k: httpx.Response(404, request=httpx.Request("GET", url)))
    assert kb.app.api._loaded_models() is None  # 不是 LM Studio：只顯示已連線
    def refused(url, **k):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx, "get", refused)
    assert kb.app.api._loaded_models() is None


def test_list_notes(vault):
    for rel in ("inbox/2026-11-08-153000.md", "imported/會議.md", "style.md", "index.md", ".trash/舊.md"):
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text("x\n", encoding="utf-8")
    (vault / "日記.md").write_text("x\n", encoding="utf-8")
    r = Api(vault).list_notes()
    assert r == {"ok": True, "pages": ["imported/會議.md", "inbox/2026-11-08-153000.md", SLEEP, "日記.md"]}


def test_read_note_links(vault):
    (vault / "inbox").mkdir()
    (vault / "inbox/2026-11-08-153000.md").write_text("原話\n", encoding="utf-8")
    (vault / "notes/private/咖啡.md").write_text(
        "---\nsummary: 咖啡的習慣\n---\n# 咖啡\n見 [[睡眠#作息|作息]]、[[不存在]]（來源：[[inbox/2026-11-08-153000]]）\n",
        encoding="utf-8")
    r = Api(vault).read_note("notes/private/咖啡.md")
    assert r["ok"] and r["summary"] == "咖啡的習慣"
    assert r["parts"] == [
        {"text": "# 咖啡\n見 ", "link": ""},
        {"text": "作息", "link": SLEEP},
        {"text": "、", "link": ""},
        {"text": "不存在", "link": None},
        {"text": "（來源：", "link": ""},
        {"text": "inbox/2026-11-08-153000", "link": "inbox/2026-11-08-153000.md"},
        {"text": "）\n", "link": ""},
    ]


def test_read_note_rejects_unlisted(vault):
    (vault / "style.md").write_text("- 寫作偏好\n", encoding="utf-8")
    api = Api(vault)
    for page in ("../../etc/passwd", "style.md", "notes/private/不存在.md", None, 1):
        r = api.read_note(page)
        assert not r["ok"] and "找不到這篇筆記" in r["error"]


def test_read_note_attachments_and_same_name(vault):
    (vault / "imported").mkdir()
    (vault / "imported/睡眠.md").write_text("匯入的\n", encoding="utf-8")
    (vault / "notes/private/咖啡.md").write_text("![[圖.png]] [[#作息]] [[睡眠]]\n", encoding="utf-8")
    parts = Api(vault).read_note("notes/private/咖啡.md")["parts"]
    links = [p for p in parts if p["text"] in ("圖.png", "#作息", "睡眠")]
    assert links == [{"text": "圖.png", "link": ""}, {"text": "#作息", "link": ""}, {"text": "睡眠", "link": SLEEP}]


def test_read_note_rejects_symlink_outside(vault, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("秘密\n", encoding="utf-8")
    (vault / "notes/private/捷徑.md").symlink_to(secret)
    r = Api(vault).read_note("notes/private/捷徑.md")
    assert not r["ok"] and "秘密" not in str(r)


def test_status_reports_loaded(vault, monkeypatch):
    monkeypatch.setattr(kb.llm.client.models, "list", lambda **_: [type("M", (), {"id": "m"})()])
    monkeypatch.setattr(kb.index, "pending_notes", lambda v: [])
    monkeypatch.setattr(kb.app.api, "_loaded_models", lambda: ["m"])
    r = Api(vault).status()
    assert r["ok"] and r["lm"] and r["loaded"] == ["m"] and r["vault"] == str(vault)


def test_lm_status_skips_vault(tmp_path, monkeypatch):
    # 每幾秒呼叫一次，不能碰 vault（這裡的 vault 根本不存在）
    monkeypatch.setattr(kb.llm.client.models, "list", lambda **_: [type("M", (), {"id": i})() for i in ("a", "b", "x-embed")])
    monkeypatch.setattr(kb.app.api, "_loaded_models", lambda: ["a"])
    r = Api(tmp_path / "沒有").lm_status()
    assert r == {"ok": True, "lm": True, "loaded": ["a"], "models": ["a", "b"], "default_model": kb.config.CHAT_MODEL}


def test_auto_index(vault, index_calls, monkeypatch):
    pending = []
    monkeypatch.setattr(kb.index, "pending_notes", lambda v: pending)
    api = Api(vault)
    assert api.auto_index() == {"ok": True, "message": None} and index_calls == []
    pending.append(SLEEP)
    api.busy_lock.acquire()  # 正在存檔：跳過，不回報錯誤
    assert api.auto_index() == {"ok": True, "message": None} and index_calls == []
    api.busy_lock.release()
    r = api.auto_index()
    assert r["ok"] and r["message"].startswith("偵測到筆記有改動，索引已更新") and index_calls == [1]
    assert not api.busy_lock.locked()


def fake_webview(monkeypatch, picked):
    calls = []

    def dialog(kind):
        calls.append(kind)
        return picked
    window = SimpleNamespace(create_file_dialog=dialog)
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(windows=[window], FileDialog=SimpleNamespace(FOLDER="folder")))
    return calls


def test_choose_vault_cancelled(vault, monkeypatch):
    monkeypatch.delenv("KB_VAULT", raising=False)
    calls = fake_webview(monkeypatch, None)
    api = Api(vault)
    before = kb.config.VAULT
    assert api.choose_vault() == {"ok": True, "changed": False} and calls == ["folder"]
    assert kb.config.VAULT == before and api._root == str(vault)
    assert not (kb.config.DATA / "settings.json").exists()


def test_choose_vault_switches(vault, tmp_path, monkeypatch):
    monkeypatch.delenv("KB_VAULT", raising=False)
    new = tmp_path / "新的"
    new.mkdir()
    fake_webview(monkeypatch, (str(new),))
    api = Api(vault)
    pid = api.preview_note("最近都 11 點睡", None, "m")["id"]
    assert api.choose_vault() == {"ok": True, "changed": True}
    assert kb.config.VAULT == new and api._root == str(new) and api._previews == {}
    assert kb.config.load_vault() == new  # 寫進了設定檔（conftest 把它放在 tmp_path）
    assert not api.save_note(pid)["ok"]
    r = api.status()
    assert r["ok"] and r["vault"] == str(new) and r["notes"] == 0 and r["vault_locked"] is False


def test_choose_vault_locked_by_env(vault, monkeypatch):
    monkeypatch.setenv("KB_VAULT", str(vault))
    calls = fake_webview(monkeypatch, ("/somewhere",))
    r = Api(vault).choose_vault()
    assert not r["ok"] and "KB_VAULT" in r["error"] and calls == []
    assert not (kb.config.DATA / "settings.json").exists()


def test_status_missing_vault_reports_lock(tmp_path, monkeypatch):
    monkeypatch.delenv("KB_VAULT", raising=False)
    r = Api(tmp_path / "沒有").status()
    assert not r["ok"] and r["vault_locked"] is False and "換 vault" in r["error"]


def test_preview_dropped_if_vault_switched(vault, tmp_path, monkeypatch):
    api = Api(vault)

    def switch_meanwhile(*a, **k):
        api._root = str(tmp_path / "別的")  # 等模型時使用者換了 vault
        return [Edit("create", "notes/private/新.md", "# 新", summary="s")]
    monkeypatch.setattr(kb.note, "propose", switch_meanwhile)
    r = api.preview_note("x", None, "m")
    assert not r["ok"] and "換了 vault" in r["error"] and api._previews == {}


def test_list_notes_imported_any_case(vault):
    (vault / "Imported").mkdir()
    (vault / "Imported/講義.md").write_text("x\n", encoding="utf-8")
    assert Api(vault).list_notes()["pages"] == ["Imported/講義.md", SLEEP]
