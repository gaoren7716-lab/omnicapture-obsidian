import json
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.json"

THEMES = {
    "dark": {
        "name": "dark",
        "label": "深曜石",
        "bg_root": "#141519",          # Raycast / Linear 深曜石基底
        "bg_outer_border": "#2A2D38",  # 极细 1px 发丝外描边
        "bg_card": "#1C1E26",          # 微抬浮层卡片
        "bg_input": "#0F1014",         # 深邃内凹输入槽
        "input_border": "#262934",     # 输入框细腻描边
        "divider": "#232630",          # 1px 分割线
        "text_primary": "#F4F5F8",     # 柔和极清主标题
        "text_body": "#E2E4EC",        # 正文高对比度
        "text_secondary": "#9498A8",   # 次级引用/说明
        "text_muted": "#626779",       # 状态栏提示
        "accent_blue": "#3B82F6",      # 克制现代蓝
        "accent_blue_hover": "#2563EB",
        "accent_green": "#22C55E",     # 优雅翡翠绿
        "accent_green_hover": "#16A34A",
        "accent_orange": "#F59E0B",    # 琥珀提示色
        "tag_bg": "#1F222C",           # 标签常态底
        "tag_hover": "#282C3A",
        "tag_fg": "#93C5FD",
        "tag_active_bg": "#3B82F6",    # 激活态
        "tag_active_hover": "#2563EB",
        "tag_active_fg": "#FFFFFF",
        "btn_pill_bg": "#3B82F6",      # 主动作按钮 (现代蓝，比大块荧光绿更高级)
        "btn_pill_hover": "#2563EB",
        "btn_pill_fg": "#FFFFFF",
        "btn_primary_bg": "#2563EB",
        "btn_primary_hover": "#1D4ED8",
        "btn_primary_fg": "#FFFFFF",
        "btn_neutral_bg": "#222530",   # 次级幽灵胶囊
        "btn_neutral_hover": "#2D3140",
        "btn_neutral_border": "#313545",
        "btn_neutral_fg": "#D8DCE8",
        "close_idle_bg": "#222530",
        "close_idle_fg": "#9498A8",
        "close_hover_bg": "#EF4444",
        "close_hover_fg": "#FFFFFF",
        "close_press_bg": "#DC2626",
        "theme_toggle_icon": "☀ 浅色",
    },
    "light": {
        "name": "light",
        "label": "瓷白晨光",
        "bg_root": "#F5F6F8",          # Apple 瓷白晨光基底
        "bg_outer_border": "#D6D9E0",  # 极细浅灰外描边
        "bg_card": "#FFFFFF",          # 纯净白浮层卡
        "bg_input": "#FFFFFF",         # 纯白输入区
        "input_border": "#E1E4EB",     # 细腻框线
        "divider": "#E5E7EE",          # 1px 分割线
        "text_primary": "#111827",     # 深墨标题
        "text_body": "#1F2937",        # 极清正文
        "text_secondary": "#4B5563",   # 次级说明
        "text_muted": "#9CA3AF",       # 状态栏提示
        "accent_blue": "#2563EB",      # 苹果现代蓝
        "accent_blue_hover": "#1D4ED8",
        "accent_green": "#16A34A",
        "accent_green_hover": "#15803D",
        "accent_orange": "#D97706",
        "tag_bg": "#EAECEF",
        "tag_hover": "#DFE2E8",
        "tag_fg": "#1D4ED8",
        "tag_active_bg": "#2563EB",
        "tag_active_hover": "#1D4ED8",
        "tag_active_fg": "#FFFFFF",
        "btn_pill_bg": "#2563EB",
        "btn_pill_hover": "#1D4ED8",
        "btn_pill_fg": "#FFFFFF",
        "btn_primary_bg": "#3B82F6",
        "btn_primary_hover": "#2563EB",
        "btn_primary_fg": "#FFFFFF",
        "btn_neutral_bg": "#EAECEF",
        "btn_neutral_hover": "#DFE2E8",
        "btn_neutral_border": "#D1D5DB",
        "btn_neutral_fg": "#1F2937",
        "close_idle_bg": "#EAECEF",
        "close_idle_fg": "#4B5563",
        "close_hover_bg": "#EF4444",
        "close_hover_fg": "#FFFFFF",
        "close_press_bg": "#DC2626",
        "theme_toggle_icon": "☾ 深色",
    }
}


class ThemeManager:
    _current_theme = "dark"
    _cached_mtime = None

    @classmethod
    def load_theme(cls) -> dict:
        try:
            if CONFIG_PATH.exists():
                mtime = CONFIG_PATH.stat().st_mtime
                if cls._cached_mtime != mtime:
                    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                        cfg = json.load(f)
                        theme_key = cfg.get("theme", "dark")
                        if theme_key in THEMES:
                            cls._current_theme = theme_key
                    cls._cached_mtime = mtime
        except Exception:
            pass
        return THEMES[cls._current_theme]

    @classmethod
    def get_current(cls) -> dict:
        return THEMES.get(cls._current_theme, THEMES["dark"])

    @classmethod
    def toggle_theme(cls) -> dict:
        cls._current_theme = "light" if cls._current_theme == "dark" else "dark"
        cls.save_theme_preference(cls._current_theme)
        return THEMES[cls._current_theme]

    @classmethod
    def save_theme_preference(cls, theme_name: str):
        try:
            cfg = {}
            if CONFIG_PATH.exists():
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            cfg["theme"] = theme_name
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            cls._cached_mtime = CONFIG_PATH.stat().st_mtime
        except Exception:
            pass


def make_window_draggable(window, *handles):
    """
    使任意 Tkinter 窗口可鼠标拖动（支持多个手柄区域和其子组件），
    使用屏幕全局坐标 winfo_pointerx/y 实现丝滑平移，彻底避免抖动与拖出屏幕边界。
    """
    window._drag_active = False

    def start_drag(event):
        if getattr(event.widget, "_is_interactive", False):
            window._drag_active = False
            return
        try:
            window._drag_active = True
            window._drag_start_x = window.winfo_pointerx() - window.winfo_x()
            window._drag_start_y = window.winfo_pointery() - window.winfo_y()
        except Exception:
            window._drag_active = False

    def do_drag(event):
        if not getattr(window, "_drag_active", False):
            return
        if getattr(event.widget, "_is_interactive", False):
            return
        try:
            cur_x = window.winfo_pointerx()
            cur_y = window.winfo_pointery()
            new_x = cur_x - window._drag_start_x
            new_y = cur_y - window._drag_start_y

            w = max(window.winfo_width(), 200)
            screen_w = window.winfo_screenwidth()
            screen_h = window.winfo_screenheight()

            min_x = -w + 80
            max_x = screen_w - 80
            min_y = 0
            max_y = screen_h - 48

            new_x = max(min_x, min(max_x, new_x))
            new_y = max(min_y, min(max_y, new_y))
            window.geometry(f"+{new_x}+{new_y}")
        except Exception:
            pass

    def end_drag(event):
        window._drag_active = False

    for handle in handles:
        if handle is None:
            continue
        handle.bind("<ButtonPress-1>", start_drag, add="+")
        handle.bind("<B1-Motion>", do_drag, add="+")
        handle.bind("<ButtonRelease-1>", end_drag, add="+")
        for child in handle.winfo_children():
            if not getattr(child, "_is_interactive", False):
                child.bind("<ButtonPress-1>", start_drag, add="+")
                child.bind("<B1-Motion>", do_drag, add="+")
                child.bind("<ButtonRelease-1>", end_drag, add="+")
