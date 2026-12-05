import functools
from pathlib import Path

import typer

from kb.config import CHAT_MODEL, LLM_BASE_URL, ROOT, VAULT

app = typer.Typer(help="個人知識庫", no_args_is_help=True)

# 各指令在函式內才 import，避免每次執行都要載入 chromadb，指令啟動比較快


@app.callback()
def main():
    if not VAULT.is_dir():
        typer.echo(f"找不到 vault 資料夾：{VAULT}\n請先建立這個資料夾（空的也可以），或用 KB_VAULT 指定其他資料夾。")
        raise typer.Exit(1)


def needs_lm_studio(fn):
    """LM Studio 沒開時印出提示，而不是一整段 traceback。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        import openai

        try:
            return fn(*args, **kwargs)
        except openai.APIConnectionError:
            typer.echo(f"連不上 LM Studio（{LLM_BASE_URL}），請先在 LM Studio 的 Developer 頁面開啟 Server。")
            raise typer.Exit(1)
    return wrapper


@app.command()
@needs_lm_studio
def index():
    """把 vault 的筆記同步進索引。"""
    from kb.edit import write_index
    from kb.index import build_index

    total, new, stale = build_index()
    write_index(VAULT)  # 使用者在 Obsidian 手動新增、刪除的筆記也反映到 index.md
    typer.echo(f"共 {total} 個段落：新增 {new}、刪除 {stale}")


@app.command()
@needs_lm_studio
def search(question: str, k: int = 5):
    """只搜尋，不呼叫 LLM。"""
    from kb.search import search as do_search

    top, extra = do_search(question, k)
    for n, d in enumerate(top, 1):
        typer.echo(f"{n}. [{d['path']}] {d['title']}")
    for d in extra:
        typer.echo(f"   ↳ 連結 [{d['path']}] {d['title']}")


@app.command()
@needs_lm_studio
def ask(question: str, model: str = CHAT_MODEL):
    """根據筆記回答問題，並附上出處。"""
    from kb.ask import ask as do_ask
    from kb.edit import clean

    answer, docs = do_ask(question, model)
    typer.echo(clean(answer))
    typer.echo("\n參考的筆記：" + "、".join(sorted({d["path"] for d in docs})))


@app.command(name="import")
def import_file(file: Path = typer.Argument(..., exists=True, dir_okay=False)):
    """把 PDF、Word、PPT 等檔案轉成 md，放進 vault/imported/。"""
    from kb.service import ConvertError, convert

    try:
        name, text = convert(VAULT, file)
    except ConvertError as err:
        typer.echo(str(err))
        raise typer.Exit(1)
    out = VAULT / "imported" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    typer.echo(f"已建立 {out}，記得執行 kb index")


@app.command()
def note(
    request: str,
    file: Path | None = typer.Option(None, "--file", exists=True, dir_okay=False, help="附加一個檔案，請 AI 依照說明整理"),
    model: str = CHAT_MODEL,
):
    """請 AI 新增、修改或刪除筆記；先顯示差異，確認後才生效。"""
    from kb import service
    from kb.edit import SaveError

    try:
        p = service.preview_note(VAULT, request, file, model, notify=typer.echo)
    except service.KbError as err:
        typer.echo(str(err))
        raise typer.Exit(1)
    if p is None:
        typer.echo("AI 認為不需要修改任何筆記，沒有寫入任何檔案。")
        return
    typer.echo(p.diff)
    # 差異很長時前面會被捲出畫面，確認前再列一次總覽
    typer.echo("\n總覽：" + "、".join(f"{k} {path}" for path, k in p.kinds.items()))
    for n in p.notices:
        typer.echo(n)
    if not typer.confirm("存檔？"):
        typer.echo("已取消，沒有任何檔案被改動。")
        return
    try:
        service.save_note(VAULT, p)
    except (service.ChangedSincePreview, FileExistsError, SaveError) as err:
        typer.echo(str(err))
        raise typer.Exit(1)
    typer.echo("已存檔。記得執行 kb index，搜尋才會找到新的內容。")


@app.command(name="eval")
@needs_lm_studio
def eval_cmd(
    answers: bool = typer.Option(False, "--answers", help="也讓 LLM 回答，檢查出處和「找不到」"),
    questions: Path = typer.Option(ROOT / "eval" / "questions.yaml", exists=True, dir_okay=False),
    model: str = CHAT_MODEL,
):
    """用固定的題目衡量搜尋（hit@3、hit@5、MRR）和回答的品質。"""
    from kb.evaluate import run

    typer.echo("\n".join(run(questions, answers, model)))


@app.command()
def lint(
    no_llm: bool = typer.Option(False, "--no-llm", help="只做程式檢查，不呼叫模型"),
    model: str = CHAT_MODEL,
):
    """健檢筆記：孤兒筆記、失效連結、沒有摘要、互相矛盾。只產生報告，不修改任何檔案。"""
    from kb import service

    issues, hint = service.lint(VAULT, not no_llm, model)
    if hint:
        typer.echo(hint)
    typer.echo("\n".join(f"- {i}" for i in issues) if issues else "沒有發現問題。")
