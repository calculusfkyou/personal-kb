"""AI 提出的修改：驗證、在記憶體中套用、顯示差異，使用者確認後才寫入。"""

import re
import shutil
import unicodedata
from dataclasses import dataclass, replace
from difflib import unified_diff
from pathlib import Path

import yaml

from kb.notes import is_note, md_files, split_frontmatter

ACTIONS = ("create", "append", "replace", "delete")
STYLE = "style.md"
GENERATED = "由程式自動產生"
# index.md、log.md 第三行是這兩句之一才是我們的；使用者自己的同名檔案不覆蓋、不追加
INDEX_HEADER = f"> {GENERATED}，請勿手動編輯。"
LOG_HEADER = f"> {GENERATED}，只會追加。"


class SaveError(Exception):
    """存檔寫到一半失敗。"""


class ChangedOnDisk(Exception):
    """寫入前發現筆記和預覽時的原文不同（Obsidian 剛存檔）。"""


class EditError(Exception):
    pass


@dataclass
class Edit:
    action: str
    page: str
    content: str = ""
    section: str = ""
    old: str = ""
    summary: str = ""


_FIELDS = ("action", "page", "content", "section", "old", "summary")
# 給 LM Studio structured output 用；strict 模式要求每個欄位都必填，不用的欄位由模型填空字串
EDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {f: {"type": "string"} for f in _FIELDS} | {"action": {"type": "string", "enum": list(ACTIONS)}},
                "required": list(_FIELDS),
                "additionalProperties": False,
            },
        }
    },
    "required": ["edits"],
    "additionalProperties": False,
}


def join_frontmatter(meta: dict, body: str) -> str:
    if not meta:
        return body
    return "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False) + "---\n" + body


def check_path(e: Edit) -> None:
    if e.page == STYLE:
        if e.action not in ("append", "replace"):
            raise EditError("style.md 只能 append 或 replace")
        return
    if not is_note(e.page):
        raise EditError(f"不允許的路徑 {e.page}：AI 只能修改筆記和 {STYLE}，"
                        "不能動 inbox/、imported/、index.md、log.md、. 開頭的路徑和 .md 以外的檔案")


def check_real_path(vault: Path, page: str) -> None:
    """跟著捷徑（symlink）走到實際的檔案，再檢查一次：例如 link -> inbox 時，link/x.md 其實在 inbox/。"""
    real, root = (vault / page).resolve(), vault.resolve()
    if not real.is_relative_to(root):
        raise EditError("路徑在 vault 外面")
    rel = real.relative_to(root).as_posix()
    if not (rel == STYLE if page == STYLE else is_note(rel)):
        raise EditError(f"路徑實際指到 {rel}，AI 不能修改")


SOURCE_RE = re.compile(r"[（(]\s*來源\s*[：:]\s*\[\[[^\]]*\]\]\s*[）)]")
# 終端機控制字元可以在預覽中把內容藏起來，而預覽是唯一的把關
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f‪-‮⁦-⁩]")  # 含 C1 與文字方向覆寫字元


def hidden_chars(s: str) -> bool:
    """控制字元，或零寬字元、Unicode Tag 這類看不見的格式字元（emoji 組合用的 U+200D 除外）。"""
    return bool(CONTROL_RE.search(s)) or any(unicodedata.category(c) == "Cf" and c != "‍" for c in s)


def clean(s: str) -> str:
    """印到終端機前移除控制字元，避免模型輸出的跳脫序列改寫畫面或剪貼簿。"""
    return CONTROL_RE.sub("", s)


def with_source(content: str, source: str) -> str:
    """在每一行內容後面加上來源連結；標題和空行不加。模型自己寫的來源連結會先清掉。"""
    lines = []
    for line in content.strip("\n").splitlines():
        line = SOURCE_RE.sub("", line).rstrip()
        if line.strip() and not line.lstrip().startswith("#"):
            line = f"{line}（來源：[[{source}]]）"
        lines.append(line)
    return "\n".join(lines)


def same_line(a: str, b: str) -> bool:
    """比對一行時忽略空白和來源連結：模型抄寫原文時常常漏掉或多加空格。"""
    return re.sub(r"\s+", "", SOURCE_RE.sub("", a)) == re.sub(r"\s+", "", SOURCE_RE.sub("", b))


def append_to_section(body: str, section: str, content: str) -> str:
    # shortcut: 程式碼區塊裡以 # 開頭的行也會被當成標題；筆記裡有程式碼區塊時再處理
    lines = body.splitlines()
    hits = [i for i, l in enumerate(lines) if l.startswith("#") and l.lstrip("#").strip() == section]
    if len(hits) > 1:
        raise EditError(f"有 {len(hits)} 個段落都叫「{section}」，無法判斷要加在哪一個")
    if not hits:
        return f"{body.rstrip()}\n\n## {section}\n{content}\n".lstrip("\n")
    start = hits[0]
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("#")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():  # 插在段落的空行之前
        end -= 1
    lines[end:end] = content.splitlines()
    return "\n".join(lines) + "\n"


def replace_line(body: str, old: str, content: str) -> str:
    lines = body.splitlines()
    ok = re.sub(r"\s+", "", SOURCE_RE.sub("", old)) and "\n" not in old.strip()
    hits = [i for i, l in enumerate(lines) if ok and same_line(l, old)]
    if len(hits) != 1:
        raise EditError(f"要替換的那一行必須在筆記中剛好出現一次，實際出現 {len(hits)} 次：{old!r}")
    lines[hits[0] : hits[0] + 1] = content.splitlines()
    return "\n".join(lines) + "\n"


def plan_changes(vault: Path, edits: list[Edit], source: str) -> dict[str, str | None]:
    """依序在記憶體中套用修改，回傳 {路徑: 新內容}，None 表示刪除。任何一項不合格就整批拒絕。"""
    changes: dict[str, str | None] = {}

    def current(page: str) -> str | None:
        if page in changes:
            return changes[page]
        f = vault / page
        return f.read_text(encoding="utf-8") if f.is_file() else None

    for n, e in enumerate(edits, 1):
        try:
            # notes/private//a.md、notes/private/./a.md 都視為同一篇
            e = replace(e, page=Path(e.page).as_posix(), section=e.section.strip().lstrip("#").strip())
            if e.action not in ACTIONS:
                raise EditError(f"不認得的動作 {e.action!r}")
            if any(hidden_chars(v) for v in (e.page, e.content, e.section, e.old, e.summary)):
                raise EditError("內容含有控制字元或看不見的字元")
            if "\n" in e.summary:  # 摘要會寫進 index.md 的一行，換行會多出假的條目
                raise EditError("summary 只能有一行")
            if any(c in e.page for c in "\n\r\t"):  # 路徑會寫進 index.md、log.md 的一行
                raise EditError("路徑不能有換行或 tab")
            check_path(e)
            check_real_path(vault, e.page)
            if e.page in changes and changes[e.page] is None:
                raise EditError("這篇在同一批修改中已經被刪除")  # 避免「先刪再建」繞過 .trash/
            text = current(e.page)

            if e.action == "append" and text is None and e.section:
                # 小模型常對新主題用 append：視為新建（一樣會先給使用者確認）
                if e.page == STYLE:
                    changes[STYLE] = f"# 寫作偏好\n\n{e.content.strip()}\n"
                    continue
                stem = Path(e.page).stem
                e = Edit("create", e.page, f"# {stem}\n\n## {e.section}\n{e.content}", summary=e.summary or stem)
            content = e.content if e.page == STYLE else with_source(e.content, source)

            if e.action == "create":
                if text is not None:
                    raise EditError("筆記已經存在")
                if not e.summary.strip() or not e.content.strip():
                    raise EditError("新建筆記時 content 和 summary 都必填")
                changes[e.page] = join_frontmatter({"summary": e.summary.strip()}, content + "\n")
                continue
            if text is None:
                raise EditError("筆記不存在")
            if e.action == "delete":
                if not (vault / e.page).is_file():
                    raise EditError("只能刪除已經存在的筆記")
                changes[e.page] = None
                continue
            if not e.content.strip():
                raise EditError("content 不能是空的")

            meta, body = split_frontmatter(text)
            prefix = text[: len(text) - len(body)]  # 沒有更新摘要時，原樣保留使用者的 frontmatter
            if e.action == "append":
                if not e.section:
                    raise EditError("append 需要指定 section")
                body = append_to_section(body, e.section, content)
            else:  # replace
                if same_line(e.content, e.old):
                    raise EditError("替換前後的內容一樣，沒有實際變更")
                body = replace_line(body, e.old, content)
            if e.summary.strip() and e.page != STYLE:
                changes[e.page] = join_frontmatter(meta | {"summary": e.summary.strip()}, body)
            else:
                changes[e.page] = prefix + body
        except EditError as err:
            raise EditError(f"第 {n} 項修改（{e.action!r} {e.page!r}）不合格：{err}") from None
    return changes


def render_diff(vault: Path, changes: dict[str, str | None], before: dict[str, str | None] | None = None) -> str:
    """before：每篇的原文（沒有就是 None）。給了就用它，讓 diff 和存檔時的比對是同一份原文。"""
    out = []
    for page, new in changes.items():
        f = vault / page
        if before is not None:
            old = before[page] or ""
        else:
            old = f.read_text(encoding="utf-8") if f.is_file() else ""
        if new is None:
            out.append(f"=== 刪除 {page}（會移到 .trash/）===\n{old}")
        else:
            # 比較時統一補上結尾換行，否則最後一行會黏在一起
            a, b = (s if s.endswith("\n") or not s else s + "\n" for s in (old, new))
            out.append("".join(unified_diff(a.splitlines(True), b.splitlines(True), f"a/{page}", f"b/{page}")))
    return "\n".join(out)


def write_new(f: Path, text: str) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    fh = f.open("x", encoding="utf-8")  # inbox、imported 不覆蓋既有檔案
    try:
        with fh:  # 關檔時才把緩衝寫出去，也可能失敗
            fh.write(text)
    except BaseException:  # 檔案已經建立但沒寫完：刪掉，不留殘檔
        f.unlink(missing_ok=True)
        raise


def save(vault: Path, changes: dict[str, str | None], request: str, stamp: str,
         imported: tuple[str, str] | None = None, before: dict[str, str | None] | None = None) -> None:
    """使用者確認後才呼叫：寫入原話、附件、筆記，刪除的移到 .trash/，更新 index.md 和 log.md。
    before：預覽時的原文；每篇寫入前再比對一次，不同就全部復原。"""
    kinds = {p: "刪除" if new is None else ("修改" if (vault / p).exists() else "新增") for p, new in changes.items()}
    targets = [vault / "inbox" / f"{stamp}.md"] + ([vault / "imported" / imported[0]] if imported else [])
    if existing := [t.name for t in targets if t.exists()]:  # 先檢查，避免寫到一半才失敗
        raise FileExistsError(f"檔案已經存在，沒有寫入任何檔案：{existing}")
    writes = targets + [vault / p for p, new in changes.items() if new is not None]
    if blocked := [t.relative_to(vault).as_posix() for t in writes
                   if t.is_dir() or any((vault / q).is_file() for q in t.relative_to(vault).parents)]:
        raise FileExistsError(f"這些位置有同名的資料夾或檔案擋住，沒有寫入任何檔案：{blocked}")
    attached = f"\n附加檔案：[[imported/{Path(imported[0]).stem}]]\n" if imported else ""
    # (檔案, 這次寫進去的內容, 復原時放回的東西)：放回 None 是刪掉、Path 是從 .trash 搬回、文字是寫回原文
    done: list[tuple[Path, str | None, str | Path | None]] = []
    inflight = None  # 正在寫的筆記：寫到一半失敗時，內容一定和 new 不同，仍要復原
    try:
        news = [(vault / "inbox" / f"{stamp}.md", request.strip() + "\n" + attached)]
        news += [(vault / "imported" / imported[0], imported[1])] if imported else []
        for f, text in news:
            write_new(f, text)
            done.append((f, text, None))
        for page, new in changes.items():
            f = vault / page
            # shortcut: 比對和寫入之間仍有極短的空檔；要完全避免得鎖檔，Obsidian 不支援
            if before is not None and _current(f) != before[page]:
                raise ChangedOnDisk(f"預覽之後 {page} 被改動過，請重新預覽")
            if new is None:
                dest = vault / ".trash" / page
                if dest.exists():
                    dest = dest.with_name(f"{dest.stem}-{stamp}.md")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(f, dest)
                done.append((f, None, dest))
            else:
                inflight = (f, new, _current(f))
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(new, encoding="utf-8")
                done.append(inflight)
                inflight = None
    except Exception as err:  # 任何錯誤都先復原，再回報
        if failed := undo(vault, done + ([inflight] if inflight else []), inflight):
            raise SaveError(f"存檔失敗，沒辦法完全復原，請檢查這些檔案：{failed}（原因：{err}）") from err
        raise SaveError(f"存檔失敗，已經復原，沒有改動任何檔案。原因：{err}") from err
    try:
        write_index(vault)
        append_log(vault, stamp, kinds, imported[0] if imported else None)
    except Exception as err:  # 包括既有 log.md 不是 UTF-8 的 UnicodeDecodeError
        raise SaveError(f"筆記已經存好，但更新 index.md 或 log.md 失敗：{err}") from err


def _current(f: Path) -> str | None:
    return f.read_text(encoding="utf-8") if f.is_file() else None


def undo(vault: Path, done: list, inflight) -> list[str]:
    """把 save 寫到一半的東西改回去，回傳沒有復原的檔案。寫入後又被外部改過的不動，以免蓋掉 Obsidian 的修改。"""
    failed = []
    for entry in reversed(done):
        f, wrote, back = entry
        try:
            if entry is not inflight and _current(f) != wrote:
                failed.append(f.relative_to(vault).as_posix())
            elif back is None:
                f.unlink(missing_ok=True)
            elif isinstance(back, Path):
                shutil.move(back, f)
            else:
                f.write_text(back, encoding="utf-8")
        except Exception:
            failed.append(f.relative_to(vault).as_posix())
    return failed


def ours(f: Path) -> bool:
    """還沒有這個檔案，或它是程式產生的。換成使用者自己的 Obsidian vault 時，裡面的 index.md 可能是手寫的目錄。"""
    if not f.exists():
        return True
    lines = f.read_text(encoding="utf-8").splitlines()
    return len(lines) > 2 and lines[2] in (INDEX_HEADER, LOG_HEADER)  # 只認程式寫的完整檔頭


def write_generated(f: Path, text: str) -> None:
    if ours(f):
        f.write_text(text, encoding="utf-8")


def write_index(vault: Path) -> None:
    """依資料夾列出所有筆記和一句話摘要。使用者手動新增或刪除的筆記也會反映出來。"""
    lines = ["# 筆記目錄", "", INDEX_HEADER]
    folder = None
    notes = [(f, Path(rel)) for f, rel in md_files(vault) if is_note(rel)]
    for f, rel in sorted(notes, key=lambda n: (len(n[1].parts) > 1, n[1].parent.as_posix(), n[1].name)):
        if rel.parent.as_posix() != folder:
            folder = rel.parent.as_posix()
            lines += ["", f"## {'最上層' if folder == '.' else folder}", ""]
        summary = split_frontmatter(f.read_text(encoding="utf-8"))[0].get("summary", "")
        lines.append(f"- [[{rel.with_suffix('').as_posix()}]]" + (f"：{summary}" if summary else ""))
    write_generated(vault / "index.md", "\n".join(lines) + "\n")


def append_log(vault: Path, stamp: str, kinds: dict[str, str], imported_name: str | None) -> None:
    f = vault / "log.md"
    if not ours(f):
        return
    lines = [] if f.exists() else ["# 變動紀錄", "", LOG_HEADER, ""]
    lines += [f"## {stamp}", f"- 原話：[[inbox/{stamp}]]"]
    if imported_name:
        lines.append(f"- 附加檔案：[[imported/{Path(imported_name).stem}]]")
    lines += [f"- {kind} {page}" for page, kind in kinds.items()]
    with f.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n\n")


def recent_changes(vault: Path, limit: int = 10) -> list[dict]:
    """解析 log.md 裡 append_log 寫的「- 新增/修改/刪除 頁面」行，最新的在前面。"""
    f = vault / "log.md"
    if not f.exists():
        return []
    out, stamp = [], ""
    for line in f.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            stamp = line[3:].strip()
        elif m := re.fullmatch(r"- (新增|修改|刪除) (.+)", line):
            out.append({"stamp": stamp, "kind": m[1], "page": m[2]})
    return out[::-1][:limit]
