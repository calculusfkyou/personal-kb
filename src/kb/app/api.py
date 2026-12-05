"""給 pywebview 視窗的 JavaScript 呼叫的後端。前端傳來的值都要檢查；寫入的內容只存在 Python 端。

注意：pywebview 用 getattr 解析 JS 傳來的「a.b.c」路徑並呼叫，底線開頭的名稱也擋不住。
所以 Api 的屬性只放字串、dict、鎖，不放 Path、Window、模組這類能一路摸到危險方法的物件；
視窗要用時才在方法裡取得。
"""
import functools
import re
import secrets
import subprocess
import threading
import traceback
from pathlib import Path
from urllib.parse import quote

import httpx
import openai

import kb.config
from kb import service
from kb.edit import SaveError
from kb.notes import in_folder, is_note, md_files, split_frontmatter

# 這個檔案不能在最上層 import webview：測試不安裝 app 的套件


NO_EDITS = """AI 判斷這句話不用寫進筆記，沒有寫入任何檔案。
想記下來的話，直接說要記在哪一篇，例如：
記在日記：今天整天下雨"""

NO_EDITS_FILE = """附檔有送給 AI，但它依照你打的那句話判斷不用記，沒有寫入任何檔案。
請說明要怎麼處理這個附檔，例如「記下這份會議紀錄」或「幫我整理這個附檔的重點」；也可以不打字，直接按記下來。"""

WIKI_RE = re.compile(r"\[\[([^\]]+)\]\]")

EXPECTED = (service.KbError, ValueError, FileExistsError, SaveError, openai.APIError)  # 訊息直接給使用者看，不印 traceback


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


def _index_text(total: int, new: int, stale: int) -> str:
    return f"索引已更新：這次新增 {new} 個段落、移除 {stale} 個，知識庫一共 {total} 個段落。"


def _loaded_models() -> list[str] | None:
    """LM Studio 自己的 API 才看得到模型有沒有載入；不是 LM Studio 或查不到時回傳 None。"""
    url = kb.config.LLM_BASE_URL.rstrip("/").removesuffix("/v1") + "/api/v0/models"
    try:
        r = httpx.get(url, timeout=2, trust_env=False)  # 和 kb.llm 一樣不走代理
        r.raise_for_status()
        return [m["id"] for m in r.json()["data"] if m.get("state") == "loaded"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _viewable(vault: Path) -> dict[str, Path]:
    # 筆記頁能看的：筆記、匯入的檔案、原始輸入
    return {rel: f for f, rel in md_files(vault) if is_note(rel) or in_folder(rel, "imported") or in_folder(rel, "inbox")}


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
            return _fail("還有其他動作在處理中（可能是筆記有改動，正在背景更新索引；筆記很多時會比較久），請稍候。")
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
        return _index_text(total, new, stale)

    @_safe
    def lm_status(self) -> dict:
        """只查 LM Studio，不碰 vault：頁面每幾秒呼叫一次，更新燈號和模型選單。"""
        import kb.llm

        try:
            models = [m.id for m in kb.llm.client.models.list(timeout=3) if "embed" not in m.id]
            lm = True
        except openai.APIError:
            models, lm = [], False
        return {"ok": True, "lm": lm, "loaded": _loaded_models() if lm else None,
                "models": models, "default_model": kb.config.CHAT_MODEL}

    @_safe
    def status(self) -> dict:
        import kb.index
        from kb.edit import recent_changes
        from kb.lint import note_files, program_checks

        vault = self._vault()
        locked = kb.config.vault_from_env()
        if not vault.is_dir():  # 頁面仍要能換 vault，所以附上 vault_locked
            hint = "請先建立這個資料夾（空的也可以）" + ("。" if locked else "，或按「換 vault…」選其他資料夾。")
            return {**_fail(f"找不到 vault 資料夾：{vault}\n{hint}"), "vault_locked": locked}
        return {
            **self.lm_status(), "vault_ok": True, "vault": str(vault), "vault_locked": locked,
            "notes": len(note_files(vault)), "pending": len(kb.index.pending_notes(vault)),
            "issues": program_checks(vault), "recent": recent_changes(vault),
        }

    @_safe
    def preview_note(self, request: str, file: str | None, model: str) -> dict:
        root = self._root
        p = service.preview_note(Path(root), request, Path(file) if file else None, model)
        if self._root != root:  # 等模型的時候換了 vault：這份預覽是舊 vault 的修改，不能存進新的
            return _fail("等待 AI 的時候換了 vault，這份預覽已經丟掉，沒有寫入任何檔案。")
        if p is None:
            return {"ok": True, "id": None, "diff": "", "kinds": {}, "notices": [],
                    "message": NO_EDITS_FILE if file else NO_EDITS}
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
    def auto_index(self) -> dict:
        """頁面定時呼叫：在 Obsidian 手動改過筆記時自動更新索引。沒有要更新、或正在做別的事就跳過。"""
        import kb.index

        if not kb.index.pending_notes(self._vault()):
            return {"ok": True, "message": None}
        if not self.busy_lock.acquire(blocking=False):  # 不用 _busy：跳過就好，不必回報「處理中」
            return {"ok": True, "message": None}
        from kb.edit import write_index

        try:  # 失敗（例如 embedding 模型沒載入）交給 _safe，頁面不顯示，下次再試
            total, new, stale = kb.index.build_index()
            with self.save_lock:
                write_index(self._vault())
        finally:
            self.busy_lock.release()
        return {"ok": True, "message": "偵測到筆記有改動，" + _index_text(total, new, stale)}

    @_safe
    @_busy
    def update_index(self) -> dict:
        import kb.index
        from kb.edit import write_index

        total, new, stale = kb.index.build_index()
        with self.save_lock:
            write_index(self._vault())  # 使用者在 Obsidian 手動新增、刪除的筆記也反映到 index.md
        return {"ok": True, "message": _index_text(total, new, stale)}

    @_safe
    def lint(self, use_llm: bool, model: str) -> dict:
        issues, notice = service.lint(self._vault(), bool(use_llm), model)
        return {"ok": True, "issues": issues, "notice": notice}

    @_safe
    def choose_file(self) -> dict:
        import webview

        picked = webview.windows[0].create_file_dialog(webview.FileDialog.OPEN)  # OPEN_DIALOG 在 pywebview 6 已棄用
        return {"ok": True, "path": picked[0] if picked else None}

    @_safe
    @_busy
    def choose_vault(self) -> dict:
        """選資料夾的對話框由這裡打開：頁面不能傳路徑進來，以免頁面裡的程式把 vault 指到任意位置。"""
        if kb.config.vault_from_env():
            return _fail("目前由 KB_VAULT 指定，無法在 App 裡換 vault。")
        import webview

        picked = webview.windows[0].create_file_dialog(webview.FileDialog.FOLDER)
        if not picked:
            return {"ok": True, "changed": False}
        kb.config.save_vault(Path(picked[0]))
        self._root = str(kb.config.VAULT)
        self._previews.clear()  # 預覽是舊 vault 的修改，不能存進新的 vault
        return {"ok": True, "changed": True}

    @_safe
    def open_note(self, page: str) -> dict:
        from kb.edit import recent_changes

        vault = self._vault()
        listed = {c["page"] for c in recent_changes(vault)} | {rel for _, rel in md_files(vault)}
        f = vault / page if isinstance(page, str) and page in listed else None
        # log.md 可能被手動改過，所以列出的路徑也要確認真的在 vault 裡
        if f is None or not f.is_file() or not f.resolve().is_relative_to(vault.resolve()):
            return _fail(f"找不到這篇筆記：{page}")
        subprocess.run(["open", "obsidian://open?path=" + quote(str(f))], check=False)
        return {"ok": True}

    @_safe
    def list_notes(self) -> dict:
        return {"ok": True, "pages": list(_viewable(self._vault()))}

    @_safe
    def read_note(self, page: str) -> dict:
        """筆記頁用：只讀列表裡的檔案；[[連結]] 在這裡解析好，頁面只負責顯示文字。"""
        files = _viewable(self._vault())
        f = files.get(page) if isinstance(page, str) else None
        if f is None or not f.resolve().is_relative_to(self._vault().resolve()):
            return _fail(f"找不到這篇筆記：{page}")
        meta, body = split_frontmatter(f.read_text(encoding="utf-8"))
        by_name: dict[str, str] = {}
        for rel in sorted(files, key=lambda r: not is_note(r)):  # 同名時筆記優先於匯入的檔案
            by_name.setdefault(Path(rel).stem, rel)

        def resolve(target: str) -> str | None:
            # 和 load_links 一樣用檔名對應；寫了路徑（inbox/xxx）時先找完全相同的
            target = target.strip()
            return target + ".md" if target + ".md" in files else by_name.get(Path(target).name.removesuffix(".md"))

        parts, pos = [], 0
        for m in WIKI_RE.finditer(body):
            target, _, alias = m.group(1).partition("|")
            name = target.split("#")[0]
            parts.append({"text": body[pos:m.start()], "link": ""})
            if not name.strip() or Path(name).suffix not in ("", ".md"):
                # [[#標題]] 和 ![[圖.png]] 這類附件：健檢不算失效，這裡當一般文字
                parts.append({"text": alias or target, "link": ""})
            else:
                parts.append({"text": alias or target, "link": resolve(name) or None})
            pos = m.end()
        parts.append({"text": body[pos:], "link": ""})
        summary = meta.get("summary")
        return {"ok": True, "page": page, "summary": summary if isinstance(summary, str) else "", "parts": parts}
