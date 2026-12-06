import ctypes
import tkinter as tk
import tkinter.font as tkfont
from PIL import Image, ImageDraw, ImageTk

_FONT_CACHE = {}
_AA_IMG_CACHE = {}


def _get_cached_font(widget, font_tuple):
    try:
        tk_id = id(widget.winfo_toplevel().tk) if widget is not None else 0
    except Exception:
        tk_id = 0
    f_family = font_tuple[0]
    f_size = font_tuple[1]
    f_weight = font_tuple[2] if len(font_tuple) > 2 else "normal"
    key = (tk_id, f_family, f_size, f_weight)
    f_obj = _FONT_CACHE.get(key)
    if f_obj is None:
        if len(_FONT_CACHE) > 64:
            _FONT_CACHE.clear()
        f_obj = tkfont.Font(
            root=widget.winfo_toplevel() if widget is not None else None,
            family=f_family,
            size=f_size,
            weight=f_weight,
        )
        _FONT_CACHE[key] = f_obj
    return f_obj


def prewarm_fonts(root):
    """在启动时预先唤醒常用字体与图标度量缓存，消除首次弹框 GDI 建表延迟"""
    for f_tuple in [
        ("Microsoft YaHei UI", 8, "normal"),
        ("Microsoft YaHei UI", 8, "bold"),
        ("Microsoft YaHei UI", 9, "normal"),
        ("Microsoft YaHei UI", 9, "bold"),
        ("Microsoft YaHei UI", 10, "bold"),
        ("Microsoft YaHei UI", 11, "normal"),
    ]:
        try:
            f_obj = _get_cached_font(root, f_tuple)
            f_obj.measure("☀☾⚡📌🎯💡📋📝🌐💾✕✓")
        except Exception:
            pass


def _hex_to_rgba(hex_color: str, alpha: int = 255):
    c = (hex_color or "#141519").lstrip("#")
    if len(c) == 3:
        c = "".join([ch * 2 for ch in c])
    if len(c) != 6:
        return (20, 21, 25, alpha)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)


def _render_aa_squircle(widget, w: int, h: int, radius: int, parent_bg: str, fill_color: str, outline_color: str | None):
    """PIL 3x 超采样抗锯齿 Squircle 底图渲染（按 Tk root 缓存，<0.1ms）"""
    try:
        tk_id = id(widget.winfo_toplevel().tk)
    except Exception:
        tk_id = 0
    key = ("squircle", tk_id, w, h, radius, parent_bg, fill_color, outline_color)
    cached = _AA_IMG_CACHE.get(key)
    if cached is not None:
        return cached

    if len(_AA_IMG_CACHE) > 256:
        _AA_IMG_CACHE.clear()

    scale = 3
    img = Image.new("RGBA", (w * scale, h * scale), _hex_to_rgba(parent_bg, 255))
    draw = ImageDraw.Draw(img)
    pad = scale
    box = [pad, pad, w * scale - pad - 1, h * scale - pad - 1]
    r_scaled = radius * scale
    draw.rounded_rectangle(
        box,
        radius=r_scaled,
        fill=_hex_to_rgba(fill_color, 255),
        outline=_hex_to_rgba(outline_color, 255) if outline_color else None,
        width=scale if outline_color else 0,
    )
    img_down = img.resize((w, h), Image.Resampling.LANCZOS).convert("RGB")
    tk_img = ImageTk.PhotoImage(img_down, master=widget.winfo_toplevel())
    _AA_IMG_CACHE[key] = tk_img
    return tk_img


def _render_aa_close_circle(widget, size: int, parent_bg: str, bg_col: str, fg_col: str):
    """PIL 3x 超采样抗锯齿圆形关闭按钮底图（含居中圆帽叉号 ✕）"""
    try:
        tk_id = id(widget.winfo_toplevel().tk)
    except Exception:
        tk_id = 0
    key = ("close", tk_id, size, parent_bg, bg_col, fg_col)
    cached = _AA_IMG_CACHE.get(key)
    if cached is not None:
        return cached

    if len(_AA_IMG_CACHE) > 256:
        _AA_IMG_CACHE.clear()

    scale = 3
    S = size * scale
    img = Image.new("RGBA", (S, S), _hex_to_rgba(parent_bg, 255))
    draw = ImageDraw.Draw(img)
    pad = 2 * scale
    draw.ellipse([pad, pad, S - pad - 1, S - pad - 1], fill=_hex_to_rgba(bg_col, 255))

    cx = S / 2.0
    cy = S / 2.0
    arm = max(4.0, (size - 16) / 2.0) * scale
    lw = max(2, int(round(1.8 * scale)))
    fg_rgba = _hex_to_rgba(fg_col, 255)
    draw.line([cx - arm, cy - arm, cx + arm, cy + arm], fill=fg_rgba, width=lw)
    draw.line([cx + arm, cy - arm, cx - arm, cy + arm], fill=fg_rgba, width=lw)

    img_down = img.resize((size, size), Image.Resampling.LANCZOS).convert("RGB")
    tk_img = ImageTk.PhotoImage(img_down, master=widget.winfo_toplevel())
    _AA_IMG_CACHE[key] = tk_img
    return tk_img


def apply_apple_window_corners(window, radius=20):
    """通过 Windows 原生 GDI 和 DWM 为顶层无边框窗口赋予真正的物理圆角与阴影"""
    try:
        if not isinstance(window, (tk.Tk, tk.Toplevel)):
            return
        window.update_idletasks()
        w = window.winfo_width()
        h = window.winfo_height()
        if w < 100 or h < 50:
            w = max(w, window.winfo_reqwidth())
            h = max(h, window.winfo_reqheight())
        if w < 100 or h < 50:
            return
        hwnd = window.winfo_id()

        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, radius, radius)
        ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)

        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWCP_ROUND = 2
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(ctypes.c_int(DWMWCP_ROUND)),
            ctypes.sizeof(ctypes.c_int),
        )
    except Exception:
        pass


class AppleCloseButton(tk.Canvas):
    """右上角 3x 超采样抗锯齿矢量关闭按钮（28x28 充足热区，三态丝滑响应，阻止拖拽冒泡）"""
    def __init__(self, parent, command=None, size=28,
                 parent_bg="#141519", idle_bg="#222530", idle_fg="#9498A8",
                 hover_bg="#EF4444", hover_fg="#FFFFFF", press_bg="#DC2626", **kwargs):
        super().__init__(parent, width=size, height=size, bg=parent_bg, highlightthickness=0, **kwargs)
        self.command = command
        self.size = size
        self.parent_bg = parent_bg
        self.idle_bg = idle_bg
        self.idle_fg = idle_fg
        self.hover_bg = hover_bg
        self.hover_fg = hover_fg
        self.press_bg = press_bg
        self.is_hovered = False
        self.is_pressed = False
        self._is_interactive = True
        self._tk_img_ref = None

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.config(cursor="hand2")
        self.render()

    def update_colors(self, parent_bg, idle_bg, idle_fg, hover_bg="#EF4444", hover_fg="#FFFFFF", press_bg="#DC2626"):
        if (
            self.parent_bg == parent_bg
            and self.idle_bg == idle_bg
            and self.idle_fg == idle_fg
            and self.hover_bg == hover_bg
            and self.hover_fg == hover_fg
            and self.press_bg == press_bg
        ):
            return
        self.parent_bg = parent_bg
        self.idle_bg = idle_bg
        self.idle_fg = idle_fg
        self.hover_bg = hover_bg
        self.hover_fg = hover_fg
        self.press_bg = press_bg
        self.configure(bg=parent_bg)
        self.render()

    def render(self):
        self.delete("all")
        if self.is_pressed:
            bg_col, fg_col = self.press_bg, self.hover_fg
        elif self.is_hovered:
            bg_col, fg_col = self.hover_bg, self.hover_fg
        else:
            bg_col, fg_col = self.idle_bg, self.idle_fg

        self._tk_img_ref = _render_aa_close_circle(self, self.size, self.parent_bg, bg_col, fg_col)
        self.create_image(0, 0, anchor="nw", image=self._tk_img_ref)

    def _on_enter(self, e):
        self.is_hovered = True
        self.render()

    def _on_leave(self, e):
        self.is_hovered = False
        self.is_pressed = False
        self.render()

    def _on_press(self, e):
        self.is_pressed = True
        self.render()
        return "break"

    def _on_release(self, e):
        was_pressed = self.is_pressed
        self.is_pressed = False
        self.render()
        if was_pressed and 0 <= e.x <= self.size and 0 <= e.y <= self.size:
            if self.command:
                self.command()
        return "break"


class AppleTrafficLights(tk.Canvas):
    """兼容保留控件"""
    def __init__(self, parent, on_close=None, on_minimize=None, on_maximize=None, bg="#141519", **kwargs):
        super().__init__(parent, width=76, height=28, bg=bg, highlightthickness=0, **kwargs)
        self.on_close = on_close
        self.on_minimize = on_minimize
        self.on_maximize = on_maximize
        self.bg_color = bg
        self.is_hovered = False
        self.bind("<Enter>", lambda e: (setattr(self, "is_hovered", True), self._draw_dots()))
        self.bind("<Leave>", lambda e: (setattr(self, "is_hovered", False), self._draw_dots()))
        self.bind("<Button-1>", self._on_click)
        self._draw_dots()

    def set_bg(self, bg_color):
        self.bg_color = bg_color
        self.configure(bg=bg_color)
        self._draw_dots()

    def _draw_dots(self):
        self.delete("all")
        r = 7
        for cx, cy, fill_col, border_col, tag in [
            (14, 14, "#FF5F56", "#E0443E", "close"),
            (38, 14, "#FFBD2E", "#DEA123", "min"),
            (62, 14, "#27C93F", "#1AAB29", "max"),
        ]:
            self.create_oval(cx - r, cy - r, cx + r, cy + r, fill=fill_col, outline=border_col, width=1, tags=(tag,))

    def _on_click(self, e):
        x, y = e.x, e.y
        if 7 <= x <= 21 and 7 <= y <= 21 and self.on_close:
            self.on_close()
        elif 31 <= x <= 45 and 7 <= y <= 21 and self.on_minimize:
            self.on_minimize()
        elif 55 <= x <= 69 and 7 <= y <= 21 and self.on_maximize:
            self.on_maximize()


class ApplePillButton(tk.Canvas):
    """现代 Raycast/Linear 风格 3x 超采样抗锯齿 Squircle 按钮（自适应宽度、零锯齿、缓存加速）"""
    def __init__(self, parent, text, command=None, width=120, height=32,
                 bg_color="#141519", pill_color="#3B82F6", hover_color="#2563EB",
                 text_color="#FFFFFF", font=("Microsoft YaHei UI", 9, "bold"),
                 outline_color=None, radius=8, **kwargs):
        self._min_width = width
        self.text = text
        self.font = font
        actual_w = self._measure_width(parent, text, width, font)
        super().__init__(parent, width=actual_w, height=height, bg=bg_color, highlightthickness=0, **kwargs)
        self.command = command
        self.btn_w = actual_w
        self.btn_h = height
        self.parent_bg = bg_color
        self.pill_color = pill_color
        self.hover_color = hover_color
        self.text_color = text_color
        self.outline_color = outline_color
        self.radius = min(radius, height // 2)
        self.is_hovered = False
        self.is_pressed = False
        self.enabled = True
        self._is_interactive = True
        self._tk_img_ref = None

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.config(cursor="hand2")
        self.render()

    @staticmethod
    def _measure_width(widget, text, min_width, font_tuple):
        try:
            f_obj = _get_cached_font(widget, font_tuple)
            return max(min_width, f_obj.measure(text) + 18)
        except Exception:
            return min_width

    def set_text(self, text: str):
        if self.text == text:
            return
        self.text = text
        new_w = self._measure_width(self, text, self._min_width, self.font)
        if new_w != self.btn_w:
            self.btn_w = new_w
            self.configure(width=new_w)
        self.render()

    def set_enabled(self, enabled: bool):
        if self.enabled == enabled:
            return
        self.enabled = enabled
        self.config(cursor="hand2" if enabled else "arrow")
        if not enabled:
            self.is_hovered = False
            self.is_pressed = False
        self.render()

    def update_colors(self, parent_bg, pill_color, hover_color, text_color, outline_color=None, text=None):
        new_outline = outline_color if outline_color is not None else self.outline_color
        new_text = text if text is not None else self.text
        if (
            self.parent_bg == parent_bg
            and self.pill_color == pill_color
            and self.hover_color == hover_color
            and self.text_color == text_color
            and self.outline_color == new_outline
            and self.text == new_text
        ):
            return
        self.parent_bg = parent_bg
        self.pill_color = pill_color
        self.hover_color = hover_color
        self.text_color = text_color
        self.outline_color = new_outline
        if text is not None and text != self.text:
            self.text = text
            new_w = self._measure_width(self, text, self._min_width, self.font)
            if new_w != self.btn_w:
                self.btn_w = new_w
                self.configure(width=new_w)
        self.configure(bg=parent_bg)
        self.render()

    def render(self):
        self.delete("all")
        if not self.enabled:
            cur_color = self.pill_color
        elif self.is_hovered or self.is_pressed:
            cur_color = self.hover_color
        else:
            cur_color = self.pill_color

        self._tk_img_ref = _render_aa_squircle(
            self,
            self.btn_w,
            self.btn_h,
            self.radius,
            self.parent_bg,
            cur_color,
            self.outline_color,
        )
        self.create_image(0, 0, anchor="nw", image=self._tk_img_ref)
        self.create_text(
            self.btn_w // 2,
            self.btn_h // 2,
            text=self.text,
            fill=self.text_color,
            font=self.font,
        )

    def _on_enter(self, e):
        if self.enabled:
            self.is_hovered = True
            self.render()

    def _on_leave(self, e):
        self.is_hovered = False
        self.is_pressed = False
        self.render()

    def _on_press(self, e):
        if self.enabled:
            self.is_pressed = True
            self.render()
        return "break"

    def _on_release(self, e):
        was_pressed = self.is_pressed
        self.is_pressed = False
        self.render()
        if self.enabled and was_pressed and 0 <= e.x <= self.btn_w and 0 <= e.y <= self.btn_h:
            if self.command:
                self.command()
        return "break"
