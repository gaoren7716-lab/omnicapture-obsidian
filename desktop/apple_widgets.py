import tkinter as tk
import tkinter.font as tkfont
from PIL import Image, ImageDraw, ImageTk
import ctypes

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
        
        # 1. GDI 物理裁剪真实圆角
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, radius, radius)
        ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)

        # 2. Windows 11 DWM 圆角与阴影属性
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWCP_ROUND = 2
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(ctypes.c_int(DWMWCP_ROUND)),
            ctypes.sizeof(ctypes.c_int)
        )
    except Exception:
        pass


class AppleCloseButton(tk.Canvas):
    """右上角苹果风格独立矢量关闭按钮 (28x28 热区，常态/悬停/按下三态，阻止拖拽冒泡)"""
    def __init__(self, parent, command=None, size=28,
                 parent_bg="#1E2028", idle_bg="#2E3140", idle_fg="#C4C7D8",
                 hover_bg="#FF453A", hover_fg="#FFFFFF", press_bg="#D70015", **kwargs):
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

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.config(cursor="hand2")
        self.render()

    def update_colors(self, parent_bg, idle_bg, idle_fg, hover_bg="#FF453A", hover_fg="#FFFFFF", press_bg="#D70015"):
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
            bg_col = self.press_bg
            fg_col = self.hover_fg
        elif self.is_hovered:
            bg_col = self.hover_bg
            fg_col = self.hover_fg
        else:
            bg_col = self.idle_bg
            fg_col = self.idle_fg

        pad = 2
        self.create_oval(
            pad, pad, self.size - pad, self.size - pad,
            fill=bg_col, outline=bg_col
        )

        # 矢量居中绘制叉号 ✕（不依赖字体基线偏移）
        cx = self.size / 2.0
        cy = self.size / 2.0
        arm = max(4.0, (self.size - 16) / 2.0)
        self.create_line(cx - arm, cy - arm, cx + arm, cy + arm, fill=fg_col, width=2, capstyle=tk.ROUND)
        self.create_line(cx + arm, cy - arm, cx - arm, cy + arm, fill=fg_col, width=2, capstyle=tk.ROUND)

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
    """macOS 原生质感红黄绿交通灯 (14px 饱满圆润，带悬停微符号)"""
    def __init__(self, parent, on_close=None, on_minimize=None, on_maximize=None, bg="#1E1F26", **kwargs):
        super().__init__(parent, width=76, height=28, bg=bg, highlightthickness=0, **kwargs)
        self.on_close = on_close
        self.on_minimize = on_minimize
        self.on_maximize = on_maximize
        self.bg_color = bg
        self.is_hovered = False

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Button-1>", self._on_click)
        self._draw_dots()

    def set_bg(self, bg_color):
        self.bg_color = bg_color
        self.configure(bg=bg_color)
        self._draw_dots()

    def _draw_dots(self):
        self.delete("all")
        # 3个圆心坐标: x = 14, 38, 62; y = 14; 半径 = 7 (直径 14px)
        r = 7
        dots = [
            (14, 14, "#FF5F56", "#E0443E", "✕", "close"),
            (38, 14, "#FFBD2E", "#DEA123", "—", "min"),
            (62, 14, "#27C93F", "#1AAB29", "+", "max")
        ]
        
        for cx, cy, fill_col, border_col, symbol, tag in dots:
            # 绘制饱满有边框的原型胶囊
            self.create_oval(
                cx - r, cy - r, cx + r, cy + r,
                fill=fill_col,
                outline=border_col,
                width=1,
                tags=(tag, "dot")
            )
            if self.is_hovered:
                self.create_text(
                    cx, cy - 1,
                    text=symbol,
                    fill="#4D0000" if tag == "close" else ("#5C3D00" if tag == "min" else "#004D11"),
                    font=("Segoe UI", 8, "bold"),
                    tags=(tag, "symbol")
                )

    def _on_enter(self, e):
        self.is_hovered = True
        self._draw_dots()

    def _on_leave(self, e):
        self.is_hovered = False
        self._draw_dots()

    def _on_motion(self, e):
        # 悬停在小球上时光标变为手势
        x, y = e.x, e.y
        if (7 <= x <= 21 and 7 <= y <= 21) or (31 <= x <= 45 and 7 <= y <= 21) or (55 <= x <= 69 and 7 <= y <= 21):
            self.config(cursor="hand2")
        else:
            self.config(cursor="")

    def _on_click(self, e):
        x, y = e.x, e.y
        if 7 <= x <= 21 and 7 <= y <= 21:
            if self.on_close:
                self.on_close()
        elif 31 <= x <= 45 and 7 <= y <= 21:
            if self.on_minimize:
                self.on_minimize()
        elif 55 <= x <= 69 and 7 <= y <= 21:
            if self.on_maximize:
                self.on_maximize()


class ApplePillButton(tk.Canvas):
    """真正的 Apple 胶囊药丸按钮 (自适应文本宽度，支持禁用态，阻止事件冒泡)"""
    def __init__(self, parent, text, command=None, width=120, height=32,
                 bg_color="#1E1F26", pill_color="#34C759", hover_color="#2DB84D",
                 text_color="#FFFFFF", font=("Microsoft YaHei UI", 9, "bold"),
                 outline_color=None, **kwargs):
        self._min_width = width
        self.text = text
        self.font = font
        actual_w = self._measure_width(text, width, font)
        super().__init__(parent, width=actual_w, height=height, bg=bg_color, highlightthickness=0, **kwargs)
        self.command = command
        self.btn_w = actual_w
        self.btn_h = height
        self.parent_bg = bg_color
        self.pill_color = pill_color
        self.hover_color = hover_color
        self.text_color = text_color
        self.outline_color = outline_color
        self.is_hovered = False
        self.is_pressed = False
        self.enabled = True
        self._is_interactive = True

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.config(cursor="hand2")
        self.render()

    @staticmethod
    def _measure_width(text, min_width, font_tuple):
        try:
            f_family = font_tuple[0]
            f_size = font_tuple[1]
            f_weight = font_tuple[2] if len(font_tuple) > 2 else "normal"
            f_obj = tkfont.Font(family=f_family, size=f_size, weight=f_weight)
            return max(min_width, f_obj.measure(text) + 22)
        except Exception:
            return min_width

    def set_text(self, text: str):
        self.text = text
        new_w = self._measure_width(text, self._min_width, self.font)
        if new_w != self.btn_w:
            self.btn_w = new_w
            self.configure(width=new_w)
        self.render()

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        self.config(cursor="hand2" if enabled else "arrow")
        if not enabled:
            self.is_hovered = False
            self.is_pressed = False
        self.render()

    def update_colors(self, parent_bg, pill_color, hover_color, text_color, outline_color=None, text=None):
        self.parent_bg = parent_bg
        self.pill_color = pill_color
        self.hover_color = hover_color
        self.text_color = text_color
        if outline_color is not None:
            self.outline_color = outline_color
        if text is not None:
            self.text = text
            new_w = self._measure_width(text, self._min_width, self.font)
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
        
        # 绘制药丸圆角底色 (使用圆角矩形)
        r = self.btn_h // 2
        self.create_arc(1, 1, self.btn_h - 1, self.btn_h - 1, start=90, extent=180, fill=cur_color, outline=self.outline_color or cur_color)
        self.create_arc(self.btn_w - self.btn_h + 1, 1, self.btn_w - 1, self.btn_h - 1, start=270, extent=180, fill=cur_color, outline=self.outline_color or cur_color)
        self.create_rectangle(r, 1, self.btn_w - r + 1, self.btn_h - 1, fill=cur_color, outline=cur_color)
        if self.outline_color:
            self.create_line(r, 1, self.btn_w - r + 1, 1, fill=self.outline_color)
            self.create_line(r, self.btn_h - 1, self.btn_w - r + 1, self.btn_h - 1, fill=self.outline_color)

        self.create_text(
            self.btn_w // 2, self.btn_h // 2,
            text=self.text,
            fill=self.text_color,
            font=self.font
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
