"""Check layout switching, readable sample values and taskbar-safe placement."""

import ctypes
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path
import sys
import time
import tkinter as tk
from unittest.mock import patch

from PIL import ImageGrab

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import Application
from windows_integration import monitor_work_area
from usage import Usage, UsageWindow


def check_bounds(parent):
    for child in parent.winfo_children():
        if not child.winfo_ismapped():
            continue
        assert child.winfo_x() >= 0 and child.winfo_y() >= 0, str(child)
        assert child.winfo_x() + child.winfo_width() <= parent.winfo_width(), str(child)
        assert child.winfo_y() + child.winfo_height() <= parent.winfo_height(), str(child)
        if isinstance(child, tk.Label) and not child.winfo_pixels(child.cget("wraplength")):
            assert child.winfo_width() >= child.winfo_reqwidth(), (
                f"Clipped text: {child.cget('text')} ({child.winfo_width()} < {child.winfo_reqwidth()})")
        check_bounds(child)


def main():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    app = Application(smoke_test=True)
    app.root.after_cancel(app.smoke_after_id)
    app.snapshot = replace(app.snapshot, next_expiry=time.time() + 604800)
    app.layout_var = tk.StringVar(app.root)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    destination = ROOT / "test-artifacts"
    destination.mkdir(exist_ok=True)
    positions = {}
    try:
        if app.is_claude:
            app.switch_provider()
        app.layout_var.set("vertical")
        app.change_layout()
        for layout in ("horizontal", "horizontal-bottom", "vertical", "horizontal"):
            app.layout_var.set(layout)
            app.change_layout()
            app.root.update()
            time.sleep(0.6)
            app.root.update()
            check_bounds(app._outer)
            assert len(app.root.winfo_children()) == 1, "Duplicate outer frames"
            assert app.five.value.cget("text") == "72%"
            assert app.weekly.value.cget("text") == "47%"
            assert app.ticket_value.cget("text") == "3 枚"
            rect = wintypes.RECT()
            user32.GetWindowRect(app.hwnd, ctypes.byref(rect))
            if layout != "vertical":
                assert rect.bottom - rect.top == app.px(200), (layout, rect.bottom - rect.top)
                assert app._outer.winfo_reqheight() <= app.root.winfo_height(), (
                    f"Content exceeds 200px: {app._outer.winfo_reqheight()} > {app.root.winfo_height()}")
            left, top, right, bottom = monitor_work_area(rect.left, rect.top)
            assert rect.left >= left and rect.top >= top, (layout, rect.left, rect.top)
            assert rect.right <= right and rect.bottom <= bottom, (layout, rect.right, rect.bottom)
            positions[layout] = rect.top
            ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom),
                           all_screens=True).save(destination / f"widget-{layout}.png")
            print(f"{layout}: {rect.right - rect.left}x{rect.bottom - rect.top}, "
                  f"position=({rect.left}, {rect.top}), values and text bounds OK")
        assert positions["horizontal"] < positions["horizontal-bottom"], positions
        with patch.object(app, 'read_claude', return_value=60):
            app.switch_provider()
            app.render_claude()
            assert app.five.value.cget('text') == '—'
            with patch('app.simpledialog.askstring', return_value='0'):
                app.edit_claude_resets()
            app.claude_state = 'ok'
            app.claude_snapshot = Usage(UsageWindow(15, None), UsageWindow(40, None),
                                        None, None, 'Claude', time.time())
            for layout in ('horizontal', 'vertical', 'horizontal-bottom'):
                app.layout_var.set(layout)
                app.change_layout()
                app.refresh()
                app.render_claude()
                app.root.update()
                assert app.five.value.cget('text') == '85%'
                assert app.weekly.value.cget('text') == '60%'
                assert app.claude_reset_value.cget('text') == '0 回'
                check_bounds(app._outer)
                if layout != 'vertical':
                    user32.GetWindowRect(app.hwnd, ctypes.byref(rect))
                    assert rect.bottom - rect.top == app.px(200)
            app.switch_provider()
            time.sleep(0.6)
            app.root.update()
            assert app.five.value.cget('text') == '72%'
            assert app.ticket_value.cget('text') == '3 枚'
            print('Claude/Codex switching, missing and sample Claude data: OK')
        app.error = "接続を再試行しています。「接続」からログインを確認できます"
        time.sleep(0.6)
        app.root.update()
        check_bounds(app._outer)
        check_bounds(app._outer)
        # Startup also positions the window while withdrawn; Tk's root offsets
        # are not reliable for measuring native borders in that state.
        app.root.withdraw()
        app.config.update(layout="horizontal-bottom", x=None, y=None)
        app.build_ui()
        app.position()
        app.root.deiconify()
        app.root.update()
        rect = wintypes.RECT()
        user32.GetWindowRect(app.hwnd, ctypes.byref(rect))
        left, top, right, bottom = monitor_work_area(rect.left, rect.top)
        assert left <= rect.left < rect.right <= right
        assert top <= rect.top < rect.bottom <= bottom
        assert rect.bottom - rect.top == app.px(200)
        print("Top/bottom switching, vertical restoration, connection warning and bottom startup: OK")
    finally:
        app.quit()


if __name__ == "__main__":
    main()
