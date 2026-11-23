"""前端的靜態檢查：視窗裡的 JS 能呼叫存檔，所以不能有 HTML 注入的入口，也不能連到外部。"""
from pathlib import Path

WEB = Path(__file__).parent.parent / "src" / "kb" / "app" / "web"
CSP = "default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'self'; img-src 'self' data:"


def web_files(*suffixes: str) -> dict[str, str]:
    files = {f.name: f.read_text(encoding="utf-8") for f in WEB.iterdir() if f.suffix in suffixes}
    assert "app.js" in files or ".js" not in suffixes
    return files


def test_web_has_no_html_injection_sinks():
    for name, text in web_files(".js", ".html").items():
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert sink not in text, f"{name} 用了 {sink}"


def test_web_has_no_external_urls():
    for name, text in web_files(".js", ".html", ".css").items():
        assert "http://" not in text and "https://" not in text, name


def test_web_has_csp():
    assert CSP in (WEB / "index.html").read_text(encoding="utf-8")
