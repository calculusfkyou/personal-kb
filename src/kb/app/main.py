import os
from pathlib import Path

import webview

from kb.app.api import Api

WEB = Path(__file__).parent / "web"


def main() -> None:
    api = Api()
    # 不開本機連接埠：http_server=False，用 file:// 載入
    api._window = webview.create_window(
        "kb",
        WEB.joinpath("index.html").as_uri(),
        js_api=api,
        width=1100,
        height=760,
        min_size=(800, 560),
    )
    webview.start(http_server=False)
    # 視窗已經關掉：等正在寫的檔案寫完就直接結束，進行中的模型呼叫和 embedding 一併放棄
    api.save_lock.acquire()
    os._exit(0)
