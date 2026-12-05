import os
import threading
from pathlib import Path

import webview

from kb.app.api import Api

WEB = Path(__file__).parent / "web"


def _navigation(window) -> None:
    """標題列紅黃綠按鈕右邊放原生的 ‹ ›，並接滑鼠側鍵；兩者都呼叫頁面的 step()。"""
    import AppKit

    ns = window.native

    def step(d: int) -> None:
        # run_js 會等主執行緒執行完；這裡就在主執行緒上，直接呼叫會卡死
        threading.Thread(target=window.run_js, args=(f"step({d})",), daemon=True).start()

    class Arrows(AppKit.NSObject):  # 視窗只有一個，這個類別只會定義一次
        def go_(self, sender):
            step(-1 if sender.selectedSegment() == 0 else 1)

    _keep.append(target := Arrows.alloc().init())  # 控制項對 target 是弱參照，要自己留著
    arrows = AppKit.NSSegmentedControl.segmentedControlWithImages_trackingMode_target_action_(
        [AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, label)
         for name, label in (("chevron.left", "上一頁"), ("chevron.right", "下一頁"))],
        AppKit.NSSegmentSwitchTrackingMomentary, target, "go:")
    arrows.setSegmentStyle_(AppKit.NSSegmentStyleSeparated)
    arrows.setToolTip_("上一頁（⌘[）／下一頁（⌘]）")
    accessory = AppKit.NSTitlebarAccessoryViewController.alloc().init()
    accessory.setView_(arrows)
    accessory.setLayoutAttribute_(AppKit.NSLayoutAttributeLeft)
    ns.addTitlebarAccessoryViewController_(accessory)

    def on_side_button(event):
        if event.window() != ns or event.buttonNumber() not in (3, 4):
            return event
        step(-1 if event.buttonNumber() == 3 else 1)
        return None

    _keep.append(AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(AppKit.NSEventMaskOtherMouseDown, on_side_button))


_keep = []


def main() -> None:
    api = Api()
    # 不開本機連接埠：http_server=False，用 file:// 載入
    window = webview.create_window(
        "kb",
        WEB.joinpath("index.html").as_uri(),
        js_api=api,
        width=1100,
        height=760,
        min_size=(800, 560),
    )
    window.events.before_show += _navigation
    webview.start(http_server=False)
    # 視窗已經關掉：等正在寫的檔案寫完就直接結束，進行中的模型呼叫和 embedding 一併放棄
    api.save_lock.acquire()
    os._exit(0)
