"""Visual language of the widget: palette, type, ring gauges, rounded panels and quiet controls.

Tk has no anti-aliased shapes or rounded corners, so gauges and panel backgrounds are rendered
with Pillow at 4x and scaled down. Everything else stays plain Tk widgets.
"""

from datetime import datetime
import math
import time
import tkinter as tk
import tkinter.font as tkfont

from PIL import Image, ImageDraw, ImageTk


# Warm-neutral dark surfaces; one accent per service so the active service is obvious at a glance.
BG = "#0e1013"
PANEL = "#171a1f"
RAISED = "#22262d"
HOVER = "#2a2f37"
LINE = "#2a2e36"
TRACK = "#262a31"
TEXT = "#eceef1"
MUTED = "#8c94a1"
FAINT = "#5e6672"
AMBER = "#f0b455"
RED = "#f2555a"
ACCENTS = {"codex": "#3ed6ae", "claude": "#e0825f"}

ICONS = {"refresh": ("", "⟳"), "more": ("", "⋯"), "minimize": ("", "—"),
         "open": ("", "↗"), "edit": ("", "✎")}
SS = 4  # supersampling factor for Pillow-rendered shapes


def hex_rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def level_color(remaining, accent):
    return RED if remaining <= 10 else AMBER if remaining <= 25 else accent


class Theme:
    """Fonts resolved once per Tk root; sizes are in points and follow Tk scaling."""

    def __init__(self, root, scale):
        families = set(tkfont.families(root))
        pick = lambda *names: next((n for n in names if n in families), "TkDefaultFont")
        self.scale = scale
        self.numeric = pick("Segoe UI Variable Display", "Segoe UI")
        self.text = pick("Yu Gothic UI", "Meiryo UI", "Segoe UI")
        self.icons = pick("Segoe Fluent Icons", "Segoe MDL2 Assets")
        self.has_icons = self.icons != "TkDefaultFont"

    def px(self, n):
        return round(n * self.scale)

    def font(self, size, weight="normal", role="text"):
        family = {"text": self.text, "numeric": self.numeric, "icons": self.icons}[role]
        if role == "numeric" and weight == "bold" and family == "Segoe UI Variable Display":
            family, weight = "Segoe UI Variable Display Semibold", "normal"
            if family not in tkfont.families():
                family, weight = "Segoe UI Variable Display", "bold"
        return (family, size, weight)

    def icon(self, name):
        glyph, fallback = ICONS[name]
        return (glyph, self.font(10, role="icons")) if self.has_icons else (fallback, self.font(11))


_ring_cache = {}


def ring_image(size, fraction, color, width):
    """A ring gauge: full track, plus an arc from 12 o'clock clockwise with round caps."""
    key = (size, round(fraction, 3) if fraction is not None else None, color, width)
    if key in _ring_cache:
        return _ring_cache[key]
    big, stroke = size * SS, width * SS
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    box = (0, 0, big - 1, big - 1)  # Pillow strokes inward from the box edge
    draw.ellipse(box, outline=hex_rgb(TRACK), width=stroke)
    if fraction:
        fraction = max(0.0, min(1.0, fraction))
        rgb = hex_rgb(color)
        if fraction >= 0.999:
            draw.ellipse(box, outline=rgb, width=stroke)
        else:
            start, end = -90, -90 + 360 * fraction
            draw.arc(box, start, end, fill=rgb, width=stroke)
            radius = (big - 1) / 2 - stroke / 2  # centre line of the stroke
            centre = (big - 1) / 2
            for angle in (start, end):
                x = centre + radius * math.cos(math.radians(angle))
                y = centre + radius * math.sin(math.radians(angle))
                draw.ellipse((x - stroke / 2, y - stroke / 2, x + stroke / 2, y + stroke / 2), fill=rgb)
    image = image.resize((size, size), Image.LANCZOS)
    _ring_cache[key] = image
    return image


def rounded_image(width, height, radius, fill, outline=None):
    big = Image.new("RGBA", (width * SS, height * SS), (0, 0, 0, 0))
    draw = ImageDraw.Draw(big)
    draw.rounded_rectangle((0, 0, width * SS - 1, height * SS - 1), radius=radius * SS,
                           fill=hex_rgb(fill), outline=hex_rgb(outline) if outline else None,
                           width=SS if outline else 0)
    return big.resize((width, height), Image.LANCZOS)


class RoundedPanel(tk.Canvas):
    """A rounded surface. Put children in ``.inner``; the panel sizes itself to them."""

    def __init__(self, parent, theme, *, fill=PANEL, outer=BG, radius=10, padx=14, pady=12, outline=None):
        super().__init__(parent, bg=outer, highlightthickness=0, borderwidth=0)
        self.theme, self.fill, self.radius, self.outline = theme, fill, theme.px(radius), outline
        self.padx, self.pady = theme.px(padx), theme.px(pady)
        self.inner = tk.Frame(self, bg=fill)
        self._image = None
        self._bg = self.create_image(0, 0, anchor="nw")
        self._window = self.create_window(self.padx, self.pady, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._fit, add="+")
        self.bind("<Configure>", self._paint, add="+")

    @classmethod
    def fit_all(cls, widget):
        """Size every panel under ``widget`` to its content now (before it is ever mapped)."""
        widget.update_idletasks()
        stack = [widget]
        while stack:
            current = stack.pop()
            stack.extend(current.winfo_children())
            if isinstance(current, cls):
                current._fit()
        widget.update_idletasks()

    def _fit(self, _=None):
        self.configure(width=self.inner.winfo_reqwidth() + 2 * self.padx,
                       height=self.inner.winfo_reqheight() + 2 * self.pady)

    def _paint(self, event):
        width, height = max(1, event.width), max(1, event.height)
        self._image = ImageTk.PhotoImage(rounded_image(width, height, self.radius, self.fill, self.outline))
        self.itemconfigure(self._bg, image=self._image)
        self.itemconfigure(self._window, width=max(1, width - 2 * self.padx),
                           height=max(1, height - 2 * self.pady))


class QuietButton(tk.Label):
    """Flat text or icon button that only shows a surface on hover."""

    def __init__(self, parent, theme, text, command, *, icon=None, bg=BG, fg=MUTED, hover=HOVER,
                 padx=9, pady=4, font=None, tooltip=None):
        if icon:
            text, font = theme.icon(icon)
        super().__init__(parent, text=text, bg=bg, fg=fg, cursor="hand2", padx=theme.px(padx),
                         pady=theme.px(pady), font=font or theme.font(9))
        self.command, self.base_bg, self.base_fg, self.hover_bg = command, bg, fg, hover
        self.bind("<Enter>", lambda _: self.configure(bg=self.hover_bg, fg=TEXT))
        self.bind("<Leave>", lambda _: self.configure(bg=self.base_bg, fg=self.base_fg))
        self.bind("<ButtonRelease-1>", self._release)
        if tooltip:
            Tooltip(self, theme, tooltip)

    def _release(self, event):
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.command()

    def invoke(self):
        self.command()


class Tooltip:
    def __init__(self, widget, theme, text):
        self.widget, self.theme, self.text, self.window, self.job = widget, theme, text, None, None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _):
        self.job = self.widget.after(500, self._show)

    def _show(self):
        if self.window:
            return
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + self.theme.px(4)
        self.window = tk.Toplevel(self.widget)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        tk.Label(self.window, text=self.text, bg=RAISED, fg=TEXT, font=self.theme.font(9),
                 padx=self.theme.px(8), pady=self.theme.px(3)).pack()
        self.window.geometry(f"+{x}+{y}")

    def _hide(self, _=None):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.window:
            self.window.destroy()
            self.window = None


class Segmented(RoundedPanel):
    """Two-option switch (Codex | Claude); the selected option carries the service accent."""

    def __init__(self, parent, theme, options, selected, on_select, *, outer=BG):
        super().__init__(parent, theme, fill=PANEL, outer=outer, radius=8, padx=3, pady=3)
        for key, label in options:
            active = key == selected
            bg = RAISED if active else PANEL
            segment = tk.Frame(self.inner, bg=bg, cursor="arrow" if active else "hand2")
            segment.pack(side="left")
            if active:
                size = theme.px(7)
                big = Image.new("RGBA", (size * SS, size * SS), hex_rgb(bg) + (255,))
                ImageDraw.Draw(big).ellipse((0, 0, size * SS - 1, size * SS - 1), fill=hex_rgb(ACCENTS[key]))
                self._dot = ImageTk.PhotoImage(big.resize((size, size), Image.LANCZOS))
                tk.Label(segment, image=self._dot, bg=bg, borderwidth=0).pack(side="left", padx=(theme.px(10), 0))
            text = tk.Label(segment, text=label, bg=bg, fg=TEXT if active else MUTED,
                            font=theme.font(9, "bold" if active else "normal"),
                            padx=theme.px(6 if active else 12), pady=theme.px(2))
            text.pack(side="left", padx=(0, theme.px(4 if active else 0)))
            if not active:
                for widget in (segment, text):
                    widget.bind("<Enter>", lambda _, t=text: t.configure(fg=TEXT))
                    widget.bind("<Leave>", lambda _, t=text: t.configure(fg=MUTED))
                    widget.bind("<ButtonRelease-1>", lambda _, k=key: on_select(k))


def countdown(timestamp):
    """('あと1時間59分', '12/03 21:55 に回復') or Nones when unknown."""
    if timestamp is None:
        return None, None
    try:
        at = datetime.fromtimestamp(timestamp)
    except (ValueError, OSError, OverflowError):
        return None, None
    seconds = max(0, int(timestamp - time.time()))
    if seconds == 0:
        left = "まもなく回復"
    elif seconds >= 86400:
        left = f"あと{seconds // 86400}日{seconds % 86400 // 3600}時間"
    elif seconds >= 3600:
        left = f"あと{seconds // 3600}時間{seconds % 3600 // 60}分"
    else:
        left = f"あと{max(1, seconds // 60)}分"
    return left, f"{at:%m/%d %H:%M} に回復"


class UsageCard:
    """Ring gauge with the remaining percentage inside, title and reset countdown beside it."""

    def __init__(self, app, parent, title, *, horizontal=False):
        theme = app.theme
        self.app, self.theme, self.window = app, theme, None
        self.ring_size = theme.px(80 if horizontal else 72)
        self.ring_width = max(3, theme.px(6))
        self.panel = RoundedPanel(parent, theme, padx=14, pady=8 if horizontal else 12)
        inner = self.panel.inner
        self.canvas = tk.Canvas(inner, width=self.ring_size, height=self.ring_size, bg=PANEL,
                                highlightthickness=0)
        self.canvas.pack(side="left")
        self._ring = self.canvas.create_image(0, 0, anchor="nw")
        self._image = None
        self.value = tk.Label(self.canvas, text="—", bg=PANEL, fg=TEXT,
                              font=theme.font(17 if horizontal else 15, "bold", "numeric"))
        self.canvas.create_window(self.ring_size / 2, self.ring_size / 2, window=self.value)
        text = tk.Frame(inner, bg=PANEL)
        text.pack(side="left", fill="both", expand=True, padx=(theme.px(14), 0))
        self.title = tk.Label(text, text=title, bg=PANEL, fg=MUTED, font=theme.font(9), anchor="w")
        self.title.pack(fill="x")
        self.left = tk.Label(text, text="未取得", bg=PANEL, fg=TEXT,
                             font=theme.font(12 if horizontal else 11, "bold"), anchor="w")
        self.left.pack(fill="x", pady=(theme.px(1), 0))
        self.reset = tk.Label(text, text="回復時刻：未取得", bg=PANEL, fg=MUTED, font=theme.font(9), anchor="w")
        self.reset.pack(fill="x")
        self.info = tk.Label(text, text="", bg=PANEL, fg=FAINT, font=theme.font(8), anchor="w")
        if not horizontal:  # the short horizontal strip keeps only what is read at a glance
            self.info.pack(fill="x", pady=(theme.px(2), 0))
        self.draw()

    @property
    def frame(self):
        return self.panel

    def draw(self):
        window = self.window
        color = level_color(window.remaining, self.app.accent) if window else TRACK
        image = ring_image(self.ring_size, window.remaining / 100 if window else None, color, self.ring_width)
        self._image = ImageTk.PhotoImage(image)
        self.canvas.itemconfigure(self._ring, image=self._image)

    def update(self, window):
        self.window = window
        self.value.configure(text=f"{window.remaining:g}%" if window else "—")
        left, at = countdown(window.resets_at) if window else (None, None)
        self.left.configure(text=left or ("残り" if window else "未取得"))
        self.reset.configure(text=at or "回復時刻：未取得")
        self.info.configure(text=f"使用済み {window.used:g}%" if window else "")
        self.draw()
