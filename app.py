"""Codex Usage — Windows desktop widget and notification-area application."""

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog
import webbrowser
import winreg

from PIL import Image, ImageDraw, ImageTk
import pystray

from codex_client import CodexConnection, USAGE_URL
from errors import ConnectionProblem
from usage import Usage, parse_usage
import claude_usage
from windows_integration import RestoreHotkey, dark_title_bar, monitor_work_area, taskbar_window, window_frame_size
import ui
from ui import ACCENTS, AMBER, BG, FAINT, LINE, MUTED, PANEL, RED, TEXT, QuietButton, RoundedPanel, Segmented, UsageCard


APP_NAME = "Codex Usage"
DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "CodexUsage"
CONFIG_FILE = DATA_DIR / "settings.json"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "CodexUsage"
# claude.ai's usage endpoint rate-limits (HTTP 429) frequent readers; poll it gently.
CLAUDE_MIN_INTERVAL = 120
CLAUDE_RESET_INTERVAL = 1800


def launch_command():
    if getattr(sys, "frozen", False):
        return [sys.executable]
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return [str(pythonw if pythonw.exists() else Path(sys.executable)),
            str(Path(__file__).resolve())]


def startup_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
        return value == subprocess.list2cmdline(launch_command() + ["--startup"])
    except OSError:
        return False


def set_startup(enabled):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ,
                             subprocess.list2cmdline(launch_command() + ["--startup"]))
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def load_config():
    defaults = {"topmost": True, "interval": 60, "x": None, "y": None, "connected": False, "layout": "vertical", "provider": "codex", "claude_manual_resets": None}
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update({key: data[key] for key in defaults if key in data})
    except (OSError, ValueError):
        pass
    if defaults["interval"] not in (30, 60, 120, 300):
        defaults["interval"] = 60
    if defaults["layout"] not in ("vertical", "horizontal", "horizontal-bottom"):
        defaults["layout"] = "vertical"
    defaults["topmost"] = defaults["topmost"] is True
    defaults["connected"] = defaults["connected"] is True
    if defaults["provider"] not in ("codex", "claude"):
        defaults["provider"] = "codex"
    n = defaults["claude_manual_resets"]
    if type(n) is not int or not 0 <= n <= 9999:
        defaults["claude_manual_resets"] = None
    return defaults


def save_config(config):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(CONFIG_FILE)


class SingleInstance:
    """An existing instance receives a request to show its widget."""

    def __init__(self, request="show"):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateMutexW.restype = wintypes.HANDLE
        self.kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL,
                                           wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateEventW.restype = wintypes.HANDLE
        self.kernel.SetEvent.argtypes = [wintypes.HANDLE]
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.mutex = self.kernel.CreateMutexW(None, False, "Local\\CodexUsage.Widget.v1")
        if not self.mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        self.existing = ctypes.get_last_error() == 183
        self.event = self.kernel.CreateEventW(None, False, False, "Local\\CodexUsage.Show.v1")
        self.quit_event = self.kernel.CreateEventW(None, False, False, "Local\\CodexUsage.Quit.v1")
        if not self.event or not self.quit_event:
            raise ctypes.WinError(ctypes.get_last_error())
        if self.existing:
            self.kernel.SetEvent(self.quit_event if request == "quit" else self.event)

    def requested(self):
        return self.kernel.WaitForSingleObject(self.event, 0) == 0

    def close(self):
        self.kernel.CloseHandle(self.quit_event)
        self.kernel.CloseHandle(self.event)
        self.kernel.CloseHandle(self.mutex)


def make_icon(accent=ACCENTS["codex"]):
    big = 256
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((4, 4, big - 5, big - 5), radius=60, fill=ui.hex_rgb(BG))
    ring = ui.ring_image(160, 0.72, accent, 22).resize((160, 160))
    image.alpha_composite(ring, (48, 48))
    return image.resize((64, 64), Image.LANCZOS)


class Application:
    def __init__(self, instance=None, smoke_test=False, startup=False):
        self.instance = instance
        self.smoke_test = smoke_test
        self.config = load_config()
        self.snapshot: Usage | None = None
        self.claude_snapshot = None
        self.claude_error = ""
        self.claude_state = None  # None (not read yet), ok, login, missing, error
        self.claude_login_until = 0
        self.claude_resets = None  # claude_usage.ResetStatus from the server, if it sent one
        self.claude_failures = 0
        self.claude_reset_due = 0  # monotonic time of the next reset-status read
        self.error = ""
        self.tray = None
        self.hotkey = None
        self.actions = queue.Queue()
        self.messages = queue.Queue()
        self.stop = threading.Event()
        self.wake = threading.Event()
        # Claude reads wake only on user actions or the timer, never on Codex client notifications,
        # so the rate-limited claude.ai usage endpoint keeps its spacing.
        self.claude_wake = threading.Event()
        self.login_thread = None
        self.login_pending = False
        self.login_open = False
        self.client = CodexConnection(DATA_DIR / "Auth", on_change=self.wake.set)
        self.worker_thread = None
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", self.config["topmost"])
        self.scale = max(1.0, float(self.root.tk.call("tk", "scaling")) / (96 / 72))
        self.theme = ui.Theme(self.root, self.scale)
        self.icon_image = ImageTk.PhotoImage(make_icon())
        self.root.iconphoto(True, self.icon_image)
        self.build_ui()
        self.position()
        self.root.protocol("WM_DELETE_WINDOW", self.minimize)
        self.root.bind("<Escape>", lambda _: self.minimize())
        self.root.bind("<Button-3>", self.popup_menu)
        self.root.deiconify()
        self.hwnd = taskbar_window(self.root)
        dark_title_bar(self.hwnd, BG, TEXT)
        self.root.after(100, self.tick)
        if smoke_test:
            now = time.time()
            self.snapshot = parse_usage({
                "plan_type": "plus",
                "rate_limit": {
                    "primary_window": {"used_percent": 28, "limit_window_seconds": 18000,
                                       "reset_at": now + 7200},
                    "secondary_window": {"used_percent": 53, "limit_window_seconds": 604800,
                                         "reset_at": now + 172800},
                }, "rate_limit_reset_credits": {"available_count": 3},
            })
            self.smoke_after_id = self.root.after(2500, self.quit)
        else:
            self.start_tray()
            self.hotkey = RestoreHotkey(lambda: self.actions.put("show"))
            self.worker_thread = threading.Thread(target=self.worker, name="usage-reader", daemon=True)
            self.worker_thread.start()
            if not self.is_claude and not self.config["connected"] and not startup:
                self.connect()

    def px(self, n):
        return round(n * self.scale)

    def label(self, parent, text, *, size=10, fg=TEXT, bg=BG, bold=False, role="text", **kwargs):
        return tk.Label(parent, text=text, fg=fg, bg=bg,
                        font=self.theme.font(size, "bold" if bold else "normal", role), **kwargs)

    def button(self, parent, text, command, *, icon=None, tooltip=None, bg=BG):
        return QuietButton(parent, self.theme, text, command, icon=icon, tooltip=tooltip, bg=bg)

    @property
    def accent(self):
        return ACCENTS["claude" if self.is_claude else "codex"]

    @property
    def is_claude(self):
        return self.config.get("provider") == "claude"

    def provider_button(self, parent):
        return Segmented(parent, self.theme, (("codex", "Codex"), ("claude", "Claude")),
                         self.config.get("provider", "codex"), lambda _: self.switch_provider())

    def switch_provider(self):
        # The window may have been moved by its native title bar, which saves nothing: keep it there.
        self.remember_position()
        self.config["provider"] = "codex" if self.is_claude else "claude"
        self.build_ui()
        self.position()
        self.persist()
        self.wake_all()
        if self.tray:
            self.tray.title = "Claude" if self.is_claude else "Codex"

    def open_usage_page(self):
        webbrowser.open(claude_usage.USAGE_URL if self.is_claude else USAGE_URL)

    def build_ui(self):
        self.root.title("Claude Usage" if self.is_claude else APP_NAME)
        if getattr(self, "_outer", None) is not None:
            self._outer.destroy()
        outer = tk.Frame(self.root, bg=BG)
        outer.pack(fill="both")
        self._outer = outer
        vertical = self.config.get("layout", "vertical") == "vertical"
        body = tk.Frame(outer, bg=BG, padx=self.px(14), pady=self.px(12 if vertical else 8))
        body.pack(fill="both", expand=True)
        self._body = body
        if vertical:
            self.build_vertical(body)
        else:
            self.build_horizontal(body)

    def draggable(self, *widgets):
        for widget in widgets:
            widget.bind("<ButtonPress-1>", self.drag_start)
            widget.bind("<B1-Motion>", self.drag_move)
            widget.bind("<ButtonRelease-1>", self.drag_end)

    def icon_buttons(self, parent):
        """Refresh, menu and minimize: the controls used every day, as quiet icons."""
        box = tk.Frame(parent, bg=BG)
        for icon, command, tip in (("refresh", self.refresh, "今すぐ更新"),
                                   ("more", self.popup_menu, "メニュー"),
                                   ("minimize", self.minimize, "最小化")):
            self.button(box, "", command, icon=icon, tooltip=tip).pack(side="left", padx=(self.px(2), 0))
        return box

    def build_vertical(self, body):
        header = tk.Frame(body, bg=BG)
        header.pack(fill="x", pady=(0, self.px(12)))
        self.provider_button(header).pack(side="left")
        self.icon_buttons(header).pack(side="right")
        self.draggable(header)
        self.five = UsageCard(self, body, "5時間枠")
        self.five.panel.pack(fill="x", pady=(0, self.px(8)))
        self.weekly = UsageCard(self, body, "1週間枠")
        self.weekly.panel.pack(fill="x", pady=(0, self.px(8)))
        if self.is_claude:
            self.build_claude_tickets(body, horizontal=False)
        else:
            self.build_tickets(body, horizontal=False)
        self.build_vertical_footer(body)

    def build_vertical_footer(self, body):
        tk.Frame(body, bg=LINE, height=1).pack(fill="x", pady=(self.px(12), self.px(10)))
        self.status = self.label(body, "接続を準備しています…", size=9, fg=MUTED,
                                 wraplength=self.px(320), justify="left", anchor="w")
        self.status.pack(fill="x")
        self.updated = self.label(body, "最終取得：—", size=8, fg=FAINT, anchor="w")
        self.updated.pack(fill="x", pady=(self.px(2), self.px(8)))
        links = tk.Frame(body, bg=BG)
        links.pack(fill="x")
        self.login_button = self.button(links, "Claude連携" if self.is_claude else "接続 / ログイン", self.connect)
        self.login_button.pack(side="left")
        self.usage_link(links).pack(side="right")

    def usage_link(self, parent):
        return self.button(parent, "使用状況 ↗", self.open_usage_page, tooltip="公式の使用状況ページを開く")

    def build_horizontal(self, body):
        cards = tk.Frame(body, bg=BG)
        cards.pack(fill="x")
        for column in range(3):
            cards.columnconfigure(column, weight=1, uniform="cards")
        self.five = UsageCard(self, cards, "5時間枠", horizontal=True)
        self.five.panel.grid(row=0, column=0, sticky="nsew", padx=(0, self.px(8)))
        self.weekly = UsageCard(self, cards, "1週間枠", horizontal=True)
        self.weekly.panel.grid(row=0, column=1, sticky="nsew", padx=(0, self.px(8)))
        if self.is_claude:
            self.build_claude_tickets(cards, horizontal=True)
        else:
            self.build_tickets(cards, horizontal=True)
        self.build_horizontal_footer(body)

    def ticket_panel(self, parent, horizontal, title):
        panel = RoundedPanel(parent, self.theme, padx=16, pady=8 if horizontal else 12)
        if horizontal:
            panel.grid(row=0, column=2, sticky="nsew")
        else:
            panel.pack(fill="x")
        inner = panel.inner
        self.label(inner, title, bg=PANEL, fg=MUTED, size=9, anchor="w").pack(fill="x")
        row = tk.Frame(inner, bg=PANEL)
        row.pack(fill="x", pady=(self.px(2 if horizontal else 0), 0))
        return inner, row

    def build_tickets(self, parent, *, horizontal):
        inner, row = self.ticket_panel(parent, horizontal, "利用上限のリセット")
        self.ticket_value = self.label(row, "—", bg=PANEL, size=22 if horizontal else 20, bold=True, role="numeric")
        self.ticket_value.pack(side="left")
        self.expiry = self.label(inner, "残数：未取得", bg=PANEL, fg=MUTED, size=9, anchor="w", justify="left",
                                 wraplength=self.px(300))
        self.expiry.pack(fill="x", pady=(self.px(2), 0))

    def build_claude_tickets(self, parent, *, horizontal):
        inner, row = self.ticket_panel(parent, horizontal, "無料リセット権")
        self.claude_reset_value = self.label(row, self.claude_reset_text(), bg=PANEL,
                                            size=22 if horizontal else 20, bold=True, role="numeric")
        self.claude_reset_value.pack(side="left")
        self.button(row, "", self.edit_claude_resets, icon="edit", tooltip="残数を手動で記録",
                    bg=PANEL).pack(side="right", anchor="n")
        self.claude_reset_detail = self.label(inner, self.claude_reset_detail_text(), bg=PANEL, fg=MUTED,
                                              size=9, anchor="w")
        self.claude_reset_detail.pack(fill="x", pady=(self.px(2), 0))

    @property
    def claude_auto_resets(self):
        status = self.claude_resets
        return status if status is not None and status.eligible and status.resets_left is not None else None

    def claude_reset_text(self):
        status = self.claude_auto_resets
        n = status.resets_left if status else self.config.get("claude_manual_resets")
        return "—" if n is None else f"{n} 回"

    def claude_reset_detail_text(self):
        status = self.claude_auto_resets
        if status is None:
            return "残数（手動記録）"
        stamp = lambda t: datetime.fromtimestamp(t).strftime("%m/%d %H:%M")
        if status.cooldown_until and status.cooldown_until > time.time():
            return f"自動取得 · 次に使える {stamp(status.cooldown_until)}"
        if status.next_expiry:
            return f"自動取得 · 期限 {stamp(status.next_expiry)}"
        return "自動取得"

    def update_claude_resets(self):
        if hasattr(self, "claude_reset_value"):
            self.claude_reset_value.configure(text=self.claude_reset_text())
            self.claude_reset_detail.configure(text=self.claude_reset_detail_text())

    def edit_claude_resets(self):
        current = self.config.get("claude_manual_resets")
        text = simpledialog.askstring("Claudeの無料リセット権", "確認した残数を入力してください（0～9999）。\n空欄で未登録に戻せます。",
                                      initialvalue="" if current is None else str(current), parent=self.root)
        if text is None:
            return
        text = text.strip()
        if text and (not text.isdecimal() or len(text) > 4):
            messagebox.showerror("残数を保存できません", "0～9999の整数を入力してください。", parent=self.root)
            return
        self.config["claude_manual_resets"] = int(text) if text else None
        self.persist()
        self.update_claude_resets()
        if self.claude_auto_resets:
            messagebox.showinfo("Claudeの無料リセット権", "現在は自動取得した残数を表示しています。\n"
                                "手動記録は自動取得できないときに表示します。", parent=self.root)

    def build_horizontal_footer(self, body):
        footer = tk.Frame(body, bg=BG)
        footer.pack(fill="x", pady=(self.px(6), 0))
        self.provider_button(footer).pack(side="left")
        self.icon_buttons(footer).pack(side="right")
        self.usage_link(footer).pack(side="right", padx=(self.px(6), 0))
        self.login_button = self.button(footer, "Claude連携" if self.is_claude else "接続 / ログイン", self.connect)
        self.login_button.pack(side="right")
        details = tk.Frame(footer, bg=BG)
        details.pack(side="left", fill="x", expand=True, padx=(self.px(14), self.px(10)))
        self.updated = self.label(details, "最終取得：—", size=8, fg=FAINT)
        self.updated.pack(side="right", padx=(self.px(10), 0))
        self.status = self.label(details, "接続を準備しています…", size=9, fg=MUTED,
                                 wraplength=self.px(560), justify="left", anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.status.bind("<Configure>", lambda event: self.status.configure(wraplength=max(1, event.width)))
        self.draggable(footer, details)

    def base_width(self):
        if self.config.get("layout", "vertical") == "vertical":
            return self.px(354)
        return self.px(1080)

    def position(self):
        self.root.update_idletasks()
        if isinstance(self._outer, tk.Misc):
            RoundedPanel.fit_all(self._outer)
        x, y = self.config["x"], self.config["y"]
        left, top, right, bottom = monitor_work_area(
            x if isinstance(x, int) else 0,
            y if isinstance(y, int) else self.root.winfo_y() if isinstance(x, int) else 0)
        # Geometry is the client size; reserve room for the native title bar/borders.
        frame_width, frame_height = window_frame_size(self.root)
        width = min(self.base_width(), right - left - frame_width)
        height = (self._outer.winfo_reqheight() if self.config.get("layout") == "vertical"
                  else max(1, self.px(200) - frame_height))
        window_width = width + frame_width
        window_height = height + frame_height
        if not isinstance(x, int):
            x = right - window_width - self.px(24)
        if not isinstance(y, int):
            y = (bottom - window_height - self.px(8)
                 if self.config.get("layout") == "horizontal-bottom" else top + self.px(40))
        x = max(left, min(x, right - window_width))
        y = max(top, min(y, bottom - window_height))
        self.root.geometry(f"{width}x{height}")
        self.move_window(x, y)

    def move_window(self, x, y):
        # Tk's negative geometry offsets mean distance from the right/bottom;
        # Win32 coordinates also support monitors left of the primary display.
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        self.root.update_idletasks()
        hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        user32.SetWindowPos(hwnd, None, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)

    def drag_start(self, event):
        self.drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def drag_move(self, event):
        dx, dy = self.drag
        self.move_window(event.x_root - dx, event.y_root - dy)

    def drag_end(self, _):
        self.config.update(x=self.root.winfo_x(), y=self.root.winfo_y())
        self.persist()

    def persist(self):
        if not self.smoke_test:
            try:
                save_config(self.config)
            except OSError:
                self.error = "設定を保存できませんでした"

    def show(self):
        self.remember_position()
        self.root.deiconify()
        self.position()
        self.hwnd = taskbar_window(self.root)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.ShowWindow(self.hwnd, 9)
        self.root.lift()
        self.root.attributes("-topmost", self.config["topmost"])
        user32.SetForegroundWindow(self.hwnd)

    def remember_position(self):
        if self.root.state() == "normal":
            self.config.update(x=self.root.winfo_x(), y=self.root.winfo_y())
            self.persist()

    def minimize(self):
        self.remember_position()
        self.root.iconify()

    def hide(self):
        self.minimize()

    def hide_to_tray(self):
        self.remember_position()
        if self.tray is not None and self.tray.visible:
            self.root.withdraw()
        else:
            self.minimize()

    def connect(self):
        if self.is_claude:
            self.connect_claude()
            return
        self.login_pending = True
        self.error = ""
        self.status.configure(text="通常のブラウザーで公式ログインを開いています…", fg=AMBER)
        if self.login_thread is None or not self.login_thread.is_alive():
            self.login_thread = threading.Thread(target=self.open_login, name="login-window", daemon=True)
            self.login_thread.start()
        self.wake.set()

    def connect_claude(self):
        exe = claude_usage.find_cli()
        if exe is None:
            messagebox.showinfo("Claude連携", "Claude Codeが見つかりません。\nClaudeデスクトップアプリ、またはClaude Code（CLI）を"
                                "インストールしてから、もう一度「Claude連携」を押してください。", parent=self.root)
            return
        if self.claude_state == "ok" and not messagebox.askyesno(
                "Claude連携", "Claudeの利用枠は取得できています。\n別のアカウントで再ログインしますか？", parent=self.root):
            return
        if not messagebox.askyesno(
                "Claude連携", "Claude Code公式のログインを開きます。\n表示されたウィンドウからブラウザーが開くので、"
                "Claudeのサブスクリプションのアカウントでログインしてください。\n\n"
                "本アプリは認証情報を読み取らず、Claude Codeに利用枠（/usage）だけを問い合わせます。", parent=self.root):
            return
        try:
            claude_usage.open_login(exe)
        except OSError as exc:
            logging.warning("Claude login failed: %s", type(exc).__name__)
            messagebox.showerror("Claude連携", "Claude Codeのログインを開始できませんでした。", parent=self.root)
            return
        self.claude_login_until = time.monotonic() + 600
        self.wake_all()

    def setup_statusline(self):
        settings = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
        try:
            claude_usage.enable_statusline(DATA_DIR, settings)
        except (ValueError, OSError) as exc:
            messagebox.showerror("statusLine連携", f"設定できませんでした。\n{exc}", parent=self.root)
        else:
            messagebox.showinfo("statusLine連携", "ターミナル版Claude Codeの利用時にも利用枠を受信します。\n"
                                "（通常は「Claude連携」のログインだけで取得できます）", parent=self.root)

    def open_login(self):
        try:
            self.client.open_login()
            self.messages.put(("login_open", None))
        except Exception as exc:
            logging.warning("Login window failed: %s", type(exc).__name__)
            message = str(exc) if isinstance(exc, ConnectionProblem) else "ログイン画面を開けませんでした。再度「接続」を押してください"
            self.messages.put(("login_error", message))
        finally:
            self.wake.set()

    def refresh(self):
        self.wake_all()

    def wake_all(self):
        self.wake.set()
        self.claude_wake.set()

    def popup_menu(self, event=None):
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="今すぐ更新", command=self.refresh)
        menu.add_command(label="Claude Codeにログイン" if self.is_claude else "ChatGPTに接続 / 再ログイン", command=self.connect)
        if self.is_claude:
            menu.add_command(label="ターミナル版のstatusLine連携を設定", command=self.setup_statusline)
        menu.add_separator()
        self.topmost_var = tk.BooleanVar(value=self.config["topmost"])
        menu.add_checkbutton(label="常に最前面", variable=self.topmost_var, command=self.toggle_topmost)
        self.startup_var = tk.BooleanVar(value=startup_enabled())
        menu.add_checkbutton(label="Windows起動時に常駐", variable=self.startup_var,
                             command=self.toggle_startup)
        interval = tk.Menu(menu, tearoff=False)
        self.interval_var = tk.IntVar(value=self.config["interval"])
        for seconds in (30, 60, 120, 300):
            interval.add_radiobutton(label=f"{seconds}秒", value=seconds,
                                     variable=self.interval_var, command=self.change_interval)
        menu.add_cascade(label="自動更新間隔", menu=interval)
        layout = tk.Menu(menu, tearoff=False)
        self.layout_var = tk.StringVar(value=self.config.get("layout", "vertical"))
        for key, label in (("vertical", "縦長"),
                            ("horizontal", "横長（上部表示）"),
                            ("horizontal-bottom", "横長（下部表示）")):
            layout.add_radiobutton(label=label, value=key,
                                   variable=self.layout_var, command=self.change_layout)
        menu.add_cascade(label="レイアウト", menu=layout)
        menu.add_separator()
        menu.add_command(label="最小化（タスクバーに残す）", command=self.minimize)
        menu.add_command(label="通知領域に格納", command=self.hide_to_tray)
        menu.add_command(label="再表示：Ctrl+Alt+U / 起動.cmd", state="disabled")
        menu.add_command(label="終了", command=self.quit)
        x = event.x_root if event else self.root.winfo_pointerx()
        y = event.y_root if event else self.root.winfo_pointery()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def toggle_topmost(self):
        self.config["topmost"] = self.topmost_var.get()
        self.root.attributes("-topmost", self.config["topmost"])
        self.persist()

    def toggle_startup(self):
        try:
            set_startup(self.startup_var.get())
        except OSError:
            messagebox.showerror(APP_NAME, "自動起動の設定に失敗しました", parent=self.root)

    def change_interval(self):
        self.config["interval"] = self.interval_var.get()
        self.persist()
        self.wake.set()

    def change_layout(self):
        layout = self.layout_var.get()
        if layout == self.config["layout"]:
            return
        self.config.update(layout=layout, y=None)
        self.build_ui()
        self.position()
        self.config.update(x=self.root.winfo_x(), y=self.root.winfo_y())
        self.persist()

    def start_tray(self):
        def action(name):
            return lambda *_: self.actions.put(name)
        menu = pystray.Menu(
            pystray.MenuItem("ウィジェットを表示", action("show"), default=True),
            pystray.MenuItem("最小化（タスクバーに残す）", action("minimize")),
            pystray.MenuItem("通知領域に格納", action("hide_to_tray")),
            pystray.MenuItem("今すぐ更新", action("refresh")),
            pystray.MenuItem("表示中のサービスに接続", action("connect")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("終了", action("quit")),
        )
        try:
            self.tray = pystray.Icon("CodexUsage", make_icon(), APP_NAME, menu)
            self.tray.run_detached()
        except Exception:
            logging.exception("Notification-area icon failed")
            self.tray = None

    def worker(self):
        failures = 0
        try:
            while not self.stop.is_set():
                self.wake.clear()
                if self.is_claude:
                    self.claude_wake.clear()
                    delay = self.read_claude()
                    if not self.stop.is_set():
                        self.claude_wake.wait(delay)
                    continue
                try:
                    self.client.start()
                    payload, details = self.client.fetch()
                    snapshot = parse_usage(payload, details)
                    self.messages.put(("usage", snapshot))
                    failures = 0
                    delay = self.config["interval"]
                except ConnectionProblem as exc:
                    failures += 1
                    self.messages.put(("error", str(exc)))
                    delay = 3 if self.client.login_in_progress else 15 if exc.needs_login else min(300, 30 * 2 ** min(failures - 1, 4))
                except Exception as exc:
                    failures += 1
                    # Do not log browser replies: they can contain account data.
                    logging.warning("Usage read failed: %s", type(exc).__name__)
                    self.messages.put(("error", "接続を再試行しています。「接続」からログインを確認できます"))
                    delay = 3 if self.client.login_in_progress else min(300, 30 * 2 ** min(failures - 1, 4))
                if not self.stop.is_set():
                    self.wake.wait(delay)
        finally:
            self.client.close()

    def read_claude(self):
        """Worker thread: ask Claude Code for the plan usage. Returns the delay until the next read."""
        waiting_login = time.monotonic() < self.claude_login_until
        try:
            self.messages.put(("claude", claude_usage.fetch_usage()))
            self.claude_login_until = 0
            self.claude_failures = 0
            self.read_claude_resets()
            return self.claude_interval
        except claude_usage.NotLoggedIn:
            state, message = "login", "Claude：未ログイン。「Claude連携」からClaude Codeにログインしてください"
        except FileNotFoundError:
            state, message = "missing", "Claude Codeが見つかりません。Claudeデスクトップアプリ等をインストールしてください"
        except Exception as exc:
            # Do not log replies: they can contain account data.
            logging.warning("Claude usage read failed: %s", type(exc).__name__)
            state, message = "error", "Claudeの利用枠を取得できません。自動で再試行します"
            self.claude_failures += 1
        try:
            fallback = claude_usage.read_usage(DATA_DIR)
        except (OSError, ValueError):
            fallback = None
        if fallback and (fallback.five_hour or fallback.weekly) and time.time() - fallback.fetched_at < 6 * 3600:
            self.messages.put(("claude", fallback))
        else:
            self.messages.put(("claude_error", (state, message)))
        if waiting_login:
            return 5
        if state == "error":  # back off: 2, 4, 8, then 15 minutes
            return min(900, self.claude_interval * 2 ** (self.claude_failures - 1))
        return 600 if state == "missing" else self.claude_interval

    @property
    def claude_interval(self):
        return max(CLAUDE_MIN_INTERVAL, self.config["interval"])

    def read_claude_resets(self):
        """At most every 30 minutes; the last answer stays on screen in between."""
        if time.monotonic() < self.claude_reset_due:
            return
        self.claude_reset_due = time.monotonic() + CLAUDE_RESET_INTERVAL
        try:
            self.messages.put(("claude_resets", claude_usage.fetch_reset_status()))
        except Exception as exc:
            # Never log the request or reply: they carry the token and account data.
            logging.info("Claude reset status unavailable: %s", type(exc).__name__)

    def tick(self):
        if self.stop.is_set():
            return
        if self.instance and self.instance.requested():
            self.show()
        if self.instance and self.instance.kernel.WaitForSingleObject(self.instance.quit_event, 0) == 0:
            self.quit()
            return
        while True:
            try:
                action = self.actions.get_nowait()
            except queue.Empty:
                break
            getattr(self, action)()
            if self.stop.is_set():
                return
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "login_open":
                self.login_pending = False
                self.login_open = True
            elif kind == "login_error":
                self.login_pending = False
                self.login_open = False
                self.error = value
            elif kind == "claude":
                self.claude_snapshot = value
                self.claude_state, self.claude_error = "ok", ""
            elif kind == "claude_resets":
                self.claude_resets = value
                self.update_claude_resets()
            elif kind == "claude_error":
                self.claude_state, self.claude_error = value
            elif kind == "usage":
                self.snapshot = value
                self.error = ""
                if not self.config["connected"]:
                    self.config["connected"] = True
                    self.persist()
            else:
                self.error = value
        if self.is_claude:
            self.render_claude()
            self.root.after(500, self.tick)
            return
        snapshot = self.snapshot
        if snapshot:
            self.five.update(snapshot.five_hour)
            self.weekly.update(snapshot.weekly)
            self.ticket_value.configure(text=f"{snapshot.reset_count} 枚"
                                        if snapshot.reset_count is not None else "—")
            if snapshot.next_expiry:
                expiry = datetime.fromtimestamp(snapshot.next_expiry).strftime("%Y/%m/%d %H:%M")
                self.expiry.configure(text=f"最も近い有効期限：{expiry}")
            else:
                self.expiry.configure(text="保有しているリセット権の残数"
                                      if snapshot.reset_count is not None else "残数を取得できませんでした")
            age = max(0, int(time.time() - snapshot.fetched_at))
            at = datetime.fromtimestamp(snapshot.fetched_at).strftime("%m/%d %H:%M:%S")
            self.updated.configure(text=f"最終取得 {at}  ·  {age}秒前")
            stale = age > max(180, self.config["interval"] * 2)
            warning = self.error or ("更新が遅れています。前回の取得値です" if stale else "")
            if warning:
                self.status.configure(text=f"{warning}（前回値）", fg=AMBER)
            else:
                plan = snapshot.plan.upper()
                self.status.configure(text=f"● 接続済み  {plan}  ·  {self.config['interval']}秒ごとに更新", fg=self.accent)
            if self.tray:
                short = lambda w: f"{w.remaining:g}%" if w else "未取得"
                tickets = snapshot.reset_count if snapshot.reset_count is not None else "未取得"
                title = f"Codex | 5時間 {short(snapshot.five_hour)} | 週間 {short(snapshot.weekly)} | リセット {tickets}"
                title = ("[前回値] " if warning else "") + title
                if self.tray.title != title:
                    self.tray.title = title
        elif self.error:
            self.status.configure(text=self.error, fg=AMBER)
        if self.login_pending:
            self.status.configure(text="通常のブラウザーで公式ログインを開いています…", fg=AMBER)
        elif self.login_open and self.client.login_in_progress:
            self.status.configure(text="通常のブラウザーでCodexへのログインを完了してください", fg=AMBER)
        self.root.after(500, self.tick)

    def render_claude(self):
        snapshot = self.claude_snapshot
        five = snapshot.five_hour if snapshot else None
        weekly = snapshot.weekly if snapshot else None
        self.five.update(five)
        self.weekly.update(weekly)
        interval = self.claude_interval
        old = bool(snapshot) and (self.claude_state != "ok"
                                  or time.time() - snapshot.fetched_at > max(180, 2 * interval))
        if time.monotonic() < self.claude_login_until and self.claude_state != "ok":
            message, color = "表示されたClaude Codeのウィンドウ・ブラウザーでログインを完了してください", AMBER
        elif self.claude_state is None:
            message, color = "Claudeの利用枠を取得しています…", MUTED
        elif self.claude_error:
            message, color = self.claude_error + ("（前回値）" if snapshot else ""), AMBER
        elif old:
            message, color = "更新が遅れています。前回の取得値です", AMBER
        else:
            plan = f"  {snapshot.plan.upper()}" if snapshot and snapshot.plan else ""
            message, color = f"● 接続済み{plan}  ·  {interval}秒ごとに更新", self.accent
        self.status.configure(text=message, fg=color)
        if snapshot:
            age = max(0, int(time.time() - snapshot.fetched_at))
            at = datetime.fromtimestamp(snapshot.fetched_at).strftime("%m/%d %H:%M:%S")
            self.updated.configure(text=f"最終取得 {at}  ·  {age}秒前")
        else:
            self.updated.configure(text="最終取得：—")
        if self.tray:
            short = lambda w: f"{w.remaining:g}%" if w else "未取得"
            title = f"Claude | 5時間 {short(five)} | 週間 {short(weekly)}"
            if old:
                title = "[前回値] " + title
            if self.tray.title != title:
                self.tray.title = title

    def quit(self):
        if self.stop.is_set():
            return
        self.remember_position()
        self.stop.set()
        self.wake_all()
        if self.tray:
            self.tray.stop()
        if self.hotkey:
            self.hotkey.close()
        self.root.destroy()

    def run(self):
        try:
            self.root.mainloop()
        finally:
            self.stop.set()
            self.wake_all()
            if self.login_thread:
                self.login_thread.join(timeout=30)
            if self.worker_thread:
                self.worker_thread.join(timeout=40)


def install():
    if not getattr(sys, "frozen", False):
        raise RuntimeError("インストールにはビルド済みのexeを使用してください")
    destination = DATA_DIR / "bin" / "CodexUsage.exe"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if Path(sys.executable).resolve() != destination.resolve():
        runtime = Path(sys.executable).with_name("codex.exe")
        if not runtime.is_file():
            raise RuntimeError("Codex公式コンポーネント codex.exe が見つかりません")
        shutil.copy2(sys.executable, destination)
        shutil.copy2(runtime, destination.with_name("codex.exe"))
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        command = subprocess.list2cmdline([str(destination), "--startup"])
        winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
    print(f"Installed: {destination}")
    return destination


def main():
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--startup", action="store_true")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--disable-startup", action="store_true")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--quit", action="store_true", help="起動中のアプリに終了を要求する")
    args = parser.parse_args()
    if args.disable_startup:
        set_startup(False)
        return
    if args.install:
        install()
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(DATA_DIR / "app.log", maxBytes=250000, backupCount=2,
                                  encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass
    instance = None if args.smoke_test else SingleInstance("quit" if args.quit else "show")
    try:
        if args.quit or (instance and instance.existing):
            return
        Application(instance, args.smoke_test, args.startup).run()
    except Exception:
        logging.exception("Application failed")
        ctypes.windll.user32.MessageBoxW(None, f"起動できませんでした。\n{DATA_DIR / 'app.log'}", APP_NAME, 16)
        raise
    finally:
        if instance:
            instance.close()


if __name__ == "__main__":
    main()
