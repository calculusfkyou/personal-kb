"""給 pywebview 視窗的 JavaScript 呼叫的後端。前端傳來的值都要檢查；寫入的內容只存在 Python 端。

注意：pywebview 用 getattr 解析 JS 傳來的「a.b.c」路徑並呼叫，底線開頭的名稱也擋不住。
所以 Api 的屬性只放字串、dict、鎖，不放 Path、Window、模組這類能一路摸到危險方法的物件；
視窗要用時才在方法裡取得。
"""
import functools
import secrets
import subprocess
import threading
import traceback
from pathlib import Path
from urllib.parse import quote

import openai

import kb.config
from kb import service

# 這個檔案不能在最上層 import webview：測試不安裝 app 的套件


EXPECTED = (service.KbError, ValueError, FileExistsError, openai.APIError)  # 訊息直接給使用者看，不印 traceback


def _fail(error: str) -> dict:
    return {"ok": False, "error": error}


def _error_text(err: Exception) -> str:
    # service 把模型錯誤包成 ProposeFailed，原本的連線錯誤留在 __context__
    if any(isinstance(e, openai.APIConnectionError) for e in (err, err.__cause__ or err.__context__)):
        return f"連不上 LM Studio（{kb.config.LLM_BASE_URL}），請先在 LM Studio 的 Developer 頁面開啟 Server。"
    if isinstance(err, service.ProposeFailed):  # 它的 str() 提到 CLI 的 --model，app 用自己的說法
        return f"沒有寫入任何檔案。原因：{err.reason}\n可以換個說法重試，或換一個模型。"
    # 下面兩個的 str() 提到 kb note 指令
    if isinstance(err, service.ChangedSincePreview):
        return "預覽之後這些筆記被改動過，沒有寫入任何檔案。請重新按一次「記下來」。"
    if isinstance(err, service.NotLocal):
        return "記筆記只能使用本機的模型，請把 LLM_BASE_URL 設為 localhost。"
    if isinstance(err, EXPECTED):
        return str(err)
    return f"發生未預期的錯誤：{type(err).__name__}: {err}"


def _safe(fn):
    """所有例外都轉成 {"ok": False, "error": ...}，不丟給前端。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as err:
            if not isinstance(err, EXPECTED):
                traceback.print_exc()  # 預期外的錯誤留下 traceback 方便除錯
            return _fail(_error_text(err))
    return wrapper


def _busy(fn):
    """會寫檔的動作同時只能有一個。"""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if not self.busy_lock.acquire(blocking=False):
            return _fail("還有其他動作在處理中，請稍候。")
        try:
            return fn(self, *args, **kwargs)
        finally:
            self.busy_lock.release()
    return wrapper


class Api:
    def __init__(self, vault: Path | None = None):
        self._root = str(vault or kb.config.VAULT)
        self.save_lock = threading.Lock()  # 正在寫檔時持有；關閉視窗時要等它
        self.busy_lock = threading.Lock()
        self._previews: dict[str, service.Preview] = {}

    def _vault(self) -> Path:
        return Path(self._root)

    def _reindex(self) -> str:
        """存檔後自動更新索引；失敗時檔案已經寫好了，只回報原因。"""
        import kb.index
        from kb.edit import write_index

        try:
            total, new, stale = kb.index.build_index()
            with self.save_lock:
                write_index(self._vault())
        except Exception as err:
            return f"已存檔，但索引沒有更新：{_error_text(err)}"
        return f"索引已更新：共 {total} 個段落，新增 {new}、刪除 {stale}"

    @_safe
    def status(self) -> dict:
        import kb.index
        import kb.llm
        from kb.edit import recent_changes
        from kb.lint import note_files, program_checks

        vault = self._vault()
        if not vault.is_dir():  # 和 cli.main() 的提示相同
            return _fail(f"找不到 vault 資料夾：{vault}\n第一次使用請先建立：mkdir -p vault/notes/private vault/notes/shared")
        try:
            models = [m.id for m in kb.llm.client.models.list() if "embed" not in m.id]
            lm = True
        except openai.APIError:
            models, lm = [], False
        return {
            "ok": True, "vault_ok": True, "lm": lm, "models": models, "default_model": kb.config.CHAT_MODEL,
            "notes": len(note_files(vault)), "pending": len(kb.index.pending_notes(vault)),
            "issues": program_checks(vault), "recent": recent_changes(vault),
        }

    @_safe
    def preview_note(self, request: str, file: str | None, model: str) -> dict:
        p = service.preview_note(self._vault(), request, Path(file) if file else None, model)
        if p is None:
            return {"ok": True, "id": None, "diff": "", "kinds": {}, "notices": [],
                    "message": "AI 認為不需要修改任何筆記，沒有寫入任何檔案。"}
        pid = secrets.token_hex(8)
        self._previews[pid] = p
        return {"ok": True, "id": pid, "diff": p.diff, "kinds": p.kinds, "notices": p.notices, "message": ""}

    @_safe
    @_busy
    def save_note(self, preview_id: str) -> dict:
        # 先 pop：同一份預覽不會被存兩次，存檔失敗也要重新預覽
        p = self._previews.pop(preview_id, None) if isinstance(preview_id, str) else None
        if p is None:
            return _fail("這份預覽已經存檔或取消，請重新按一次記下來。")
        with self.save_lock:
            service.save_note(self._vault(), p)
        return {"ok": True, "index": self._reindex()}

    @_safe
    def cancel_note(self, preview_id: str) -> dict:
        if isinstance(preview_id, str):
            self._previews.pop(preview_id, None)
        return {"ok": True}

    @_safe
    def ask(self, question: str, model: str) -> dict:
        import kb.ask
        from kb.edit import clean

        answer, docs = kb.ask.ask(question, model)
        return {"ok": True, "answer": clean(answer), "sources": sorted({d["path"] for d in docs})}

    @_safe
    def search(self, question: str, k: int) -> dict:
        import kb.search

        top, extra = kb.search.search(question, int(k))
        top, extra = ([{"path": d["path"], "title": d["title"]} for d in ds] for ds in (top, extra))
        return {"ok": True, "top": top, "extra": extra}

    @_safe
    @_busy
    def import_file(self, path: str) -> dict:
        from kb.edit import write_new

        name, text = service.convert(self._vault(), Path(path))
        with self.save_lock:
            write_new(self._vault() / "imported" / name, text)  # 不覆蓋既有檔案
        return {"ok": True, "name": name, "index": self._reindex()}

    @_safe
    @_busy
    def update_index(self) -> dict:
        import kb.index
        from kb.edit import write_index

        total, new, stale = kb.index.build_index()
        with self.save_lock:
            write_index(self._vault())  # 使用者在 Obsidian 手動新增、刪除的筆記也反映到 index.md
        return {"ok": True, "total": total, "new": new, "stale": stale}

    @_safe
    def lint(self, use_llm: bool, model: str) -> dict:
        issues, notice = service.lint(self._vault(), bool(use_llm), model)
        return {"ok": True, "issues": issues, "notice": notice}

    @_safe
    def evaluate(self, path: str | None, answers: bool, model: str) -> dict:
        import kb.evaluate

        questions = Path(path) if path else kb.config.ROOT / "eval" / "questions.yaml"
        if not questions.is_file():
            return _fail("找不到題目檔，請選擇一個題目檔。")
        return {"ok": True, "lines": kb.evaluate.run(questions, bool(answers), model)}

    @_safe
    def choose_file(self) -> dict:
        import webview

        picked = webview.windows[0].create_file_dialog(webview.FileDialog.OPEN)  # OPEN_DIALOG 在 pywebview 6 已棄用
        return {"ok": True, "path": picked[0] if picked else None}

    @_safe
    def open_note(self, page: str) -> dict:
        from kb.edit import recent_changes
        from kb.notes import md_files

        vault = self._vault()
        listed = {c["page"] for c in recent_changes(vault)} | {rel for _, rel in md_files(vault)}
        f = vault / page if isinstance(page, str) and page in listed else None
        # log.md 可能被手動改過，所以列出的路徑也要確認真的在 vault 裡
        if f is None or not f.is_file() or not f.resolve().is_relative_to(vault.resolve()):
            return _fail(f"找不到這篇筆記：{page}")
        subprocess.run(["open", "obsidian://open?path=" + quote(str(f))], check=False)
        return {"ok": True}
