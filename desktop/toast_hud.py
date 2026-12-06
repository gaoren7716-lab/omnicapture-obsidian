import ctypes
import queue
import tkinter as tk
from ui_theme import ThemeManager
from apple_widgets import apply_apple_window_corners


class ToastManager:
    """全局无抢占焦点桌面轻提示 HUD (线程安全队列，支持四态颜色与自动消失)"""
    _root = None
    _queue = queue.Queue()
    _current_win = None
    _dismiss_after_id = None
    _poll_after_id = None
    _polling = False

    KIND_COLORS = {
        "success": "accent_green",
        "info": "accent_blue",
        "warning": "accent_orange",
        "error": "close_hover_bg",
    }

    KIND_ICONS = {
        "success": "✓",
        "info": "ℹ",
        "warning": "!",
        "error": "✕",
    }

    @classmethod
    def init(cls, root):
        cls._root = root
        if root is not None and not cls._polling:
            cls._polling = True
            try:
                cls._poll_after_id = root.after(40, cls._poll_queue)
            except Exception:
                cls._polling = False

    @classmethod
    def show(cls, message: str, kind: str = "success", duration_ms: int = 2000):
        """任意线程均可安全调用的轻提示入口"""
        if not message:
            return
        cls._queue.put((str(message), str(kind), int(duration_ms)))

    @classmethod
    def _poll_queue(cls):
        cls._poll_after_id = None
        if not cls._polling or cls._root is None:
            cls._polling = False
            return
        try:
            if not cls._root.winfo_exists():
                cls._polling = False
                return
            latest = None
            while not cls._queue.empty():
                latest = cls._queue.get_nowait()
            if latest is not None:
                msg, kind, dur = latest
                cls._render_toast(msg, kind, dur)
            if cls._polling:
                cls._poll_after_id = cls._root.after(40, cls._poll_queue)
        except Exception:
            cls._polling = False

    @classmethod
    def _apply_no_activate(cls, win):
        """设置 WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW 防止抢走当前应用键盘焦点"""
        try:
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_NOACTIVATE = 0x08000000
            win.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        except Exception:
            pass

    @classmethod
    def _render_toast(cls, message: str, kind: str, duration_ms: int):
        cls.close_current()
        if cls._root is None or not cls._root.winfo_exists():
            return

        th = ThemeManager.get_current()
        color_key = cls.KIND_COLORS.get(kind, "accent_blue")
        accent = th.get(color_key, th["accent_blue"])
        icon_txt = cls.KIND_ICONS.get(kind, "ℹ")

        win = tk.Toplevel(cls._root)
        cls._current_win = win
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=th["bg_root"])

        outer = tk.Frame(win, bg=th["bg_outer_border"], padx=1, pady=1)
        outer.pack(fill="both", expand=True)

        inner = tk.Frame(outer, bg=th["bg_root"], padx=14, pady=9)
        inner.pack(fill="both", expand=True)

        badge = tk.Label(
            inner,
            text=icon_txt,
            font=("Microsoft YaHei UI", 9, "bold"),
            fg="#FFFFFF",
            bg=accent,
            width=2,
            padx=2,
        )
        badge.pack(side="left", padx=(0, 8))

        lbl = tk.Label(
            inner,
            text=message,
            font=("Microsoft YaHei UI", 9, "bold"),
            fg=th["text_primary"],
            bg=th["bg_root"],
            wraplength=340,
            justify="left",
        )
        lbl.pack(side="left")

        for w in (win, outer, inner, badge, lbl):
            w.bind("<Button-1>", lambda e: cls.close_current())

        win.update_idletasks()
        w = max(180, inner.winfo_reqwidth() + 4)
        h = max(38, inner.winfo_reqheight() + 4)
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        x = max(16, sw - w - 24)
        y = max(16, sh - h - 68)

        win.geometry(f"{w}x{h}+{x}+{y}")
        cls._apply_no_activate(win)
        apply_apple_window_corners(win, radius=18)

        if duration_ms > 0:
            cls._dismiss_after_id = cls._root.after(duration_ms, cls.close_current)

    @classmethod
    def close_current(cls):
        if cls._dismiss_after_id and cls._root:
            try:
                cls._root.after_cancel(cls._dismiss_after_id)
            except Exception:
                pass
            cls._dismiss_after_id = None
        if cls._current_win is not None:
            try:
                if cls._current_win.winfo_exists():
                    cls._current_win.destroy()
            except Exception:
                pass
            cls._current_win = None

    @classmethod
    def close_all(cls):
        cls._polling = False
        if cls._poll_after_id and cls._root:
            try:
                cls._root.after_cancel(cls._poll_after_id)
            except Exception:
                pass
            cls._poll_after_id = None
        while not cls._queue.empty():
            try:
                cls._queue.get_nowait()
            except Exception:
                break
        cls.close_current()
