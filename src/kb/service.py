"""CLI 和 app 共用的流程：安全檢查只有這一份。錯誤訊息是可直接顯示給使用者的中文。"""
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# 重的模組在函式內才 import，和 cli.py 一樣，避免指令啟動變慢


class KbError(Exception):
    pass


class NotLocal(KbError):
    pass


class ConvertError(KbError):
    pass


class ChangedSincePreview(KbError):
    pass


class ProposeFailed(KbError):
    def __init__(self, reason: str):
        super().__init__(f"沒有寫入任何檔案。原因：{reason}\n可以換個說法重試，或用 --model 換成其他模型。")
        self.reason = reason


@dataclass
class Preview:
    request: str
    stamp: str
    changes: dict[str, str | None]
    before: dict[str, str | None]
    kinds: dict[str, str]
    diff: str
    imported: tuple[str, str] | None
    notices: list[str]


def convert(vault: Path, file: Path) -> tuple[str, str]:
    """把檔案轉成 md，回傳 (imported/ 裡的檔名, 內容)；已存在或讀不到文字時丟 ConvertError。"""
    from markitdown import MarkItDown

    name = f"{file.stem}.md"
    if (vault / "imported" / name).exists():
        raise ConvertError(f"imported/{name} 已經存在，請先刪除或改名再匯入")
    try:
        text = MarkItDown().convert(str(file)).text_content or ""
    except Exception as err:  # markitdown 對各種格式會丟出不同的例外
        raise ConvertError(f"無法轉換這個檔案：{err}")
    if not text.strip():
        raise ConvertError("讀不到任何文字，可能是掃描檔")
    return name, text


def _snapshot(vault: Path, paths) -> dict[str, str | None]:
    return {p: (vault / p).read_text(encoding="utf-8") if (vault / p).is_file() else None for p in paths}


def preview_note(vault: Path, request: str, file: Path | None, model: str, *,
                 notify: Callable[[str], None] | None = None) -> Preview | None:
    """產生預覽，不寫入任何檔案；沒有修改時回傳 None。給 notify 時，附件太長的提醒會在呼叫模型前立刻送出。"""
    from datetime import datetime

    import openai

    import kb.config
    from kb import note as note_mod
    from kb.edit import EditError, plan_changes, render_diff
    from kb.llm import is_local

    if not is_local(kb.config.LLM_BASE_URL):  # 說明和筆記都是私人資料，只能送到本機
        raise NotLocal("kb note 只能使用本機的模型，請把 LLM_BASE_URL 設為 localhost")

    imported = convert(vault, file) if file else None
    notices = []
    if imported and len(imported[1]) > note_mod.MAX_ATTACH_CHARS:
        msg = f"附加檔案太長，AI 只會整理前 {note_mod.MAX_ATTACH_CHARS} 字。"
        if notify:
            notify(msg)
        else:
            notices.append(msg)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    try:
        edits = note_mod.propose(vault, request, imported[1] if imported else None, model)
        changes = plan_changes(vault, edits, f"inbox/{stamp}")
    except (EditError, ValueError, openai.APIError) as err:
        raise ProposeFailed(str(err))
    if not changes:
        return None

    before = _snapshot(vault, changes)
    diff = render_diff(vault, changes, before)  # 使用者看到的、存檔時比對的，是同一份原文
    try:  # 產生修改之後、存快照之前筆記剛好被改：快照就不是修改的基準，存檔時比對不出來
        same = plan_changes(vault, edits, f"inbox/{stamp}") == changes
    except EditError:
        same = False
    if not same:
        raise ProposeFailed("產生預覽時筆記剛好被改動，請再試一次。")
    kinds = {p: "刪除" if new is None else ("修改" if before[p] is not None else "新增") for p, new in changes.items()}
    if "style.md" in changes:
        notices.append("注意：這次會修改 style.md，它會影響之後每一次 AI 寫的筆記。")
    return Preview(request, stamp, changes, before, kinds, diff, imported, notices)


def save_note(vault: Path, p: Preview) -> None:
    """預覽期間筆記被改過就丟 ChangedSincePreview，否則寫入。"""
    from kb.edit import save

    if _snapshot(vault, p.changes) != p.before:  # 直接寫入會蓋掉在 Obsidian 的修改
        raise ChangedSincePreview("預覽之後這些筆記被改動過，沒有寫入任何檔案。請重新執行 kb note。")
    save(vault, p.changes, p.request, p.stamp, p.imported, p.before)


def lint(vault: Path, use_llm: bool, model: str) -> tuple[list[str], str | None]:
    """回傳 (問題清單, 提示文字)。"""
    import openai

    import kb.config
    from kb.lint import llm_checks, program_checks
    from kb.llm import is_local

    issues = program_checks(vault)
    hint = None
    if use_llm:
        if not is_local(kb.config.LLM_BASE_URL):
            hint = "LLM 檢查只能使用本機的模型，這次只做程式檢查。"
        else:
            try:
                issues += llm_checks(vault, model)
            except (ValueError, openai.APIError) as err:
                issues.append(f"（LLM 檢查失敗，只顯示程式檢查的結果：{err}）")
    return list(dict.fromkeys(issues)), hint  # 同一組矛盾可能在不同分組裡各被找到一次
