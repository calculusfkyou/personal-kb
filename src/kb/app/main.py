from pathlib import Path

import webview

WEB = Path(__file__).parent / "web"


def main() -> None:
    # 不開本機連接埠：http_server=False，用 file:// 載入
    webview.create_window(
        "kb",
        WEB.joinpath("index.html").as_uri(),
        width=1100,
        height=760,
        min_size=(800, 560),
    )
    webview.start(http_server=False)
