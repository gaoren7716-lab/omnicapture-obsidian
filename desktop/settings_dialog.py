import json
import sys
import winreg
import tkinter as tk
from tkinter import filedialog
from pathlib import Path
from ui_theme import ThemeManager, make_window_draggable
from apple_widgets import AppleCloseButton, ApplePillButton, apply_apple_window_corners
from toast_hud import ToastManager
from translation_service import get_compute_backend_info, get_winocr_languages, get_preferred_ollama_model
from context_tracker import set_clipboard_text

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_REG_NAME = "OmniCapture"


def is_autostart_enabled() -> bool:
    """检查当前 Windows 注册表是否配置了开机自启"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_REG_NAME)
            return bool(val and str(val).strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart(enabled: bool, app_script_path: Path = None) -> bool:
    """设置或取消 Windows 开机自启 (HKCU Run)"""
    try:
        if enabled:
            script = Path(app_script_path) if app_script_path else (Path(__file__).resolve().parent / "app.py")
            py_exe = Path(sys.executable)
            pyw_exe = py_exe.parent / "pythonw.exe"
            exe = pyw_exe if pyw_exe.exists() else py_exe
            cmd = f'"{exe}" "{script}"'
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as key:
                winreg.SetValueEx(key, APP_REG_NAME, 0, winreg.REG_SZ, cmd)
        else:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, APP_REG_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception as e:
        print(f"[Autostart Error] {e}")
        return False


class SettingsDialog:
    """Apple 风格可视化偏好设置面板（右上角关闭、深浅切换、Obsidian 路径、AI 与开机自启）"""
    def __init__(self, root, writer):
        self.root = root
        self.writer = writer
        self.config_path = Path(writer.config_path)
        self.theme = ThemeManager.load_theme()
        self._closed = False

        self.window = tk.Toplevel(root) if root else tk.Tk()
        self.window.title("OmniCapture 偏好设置")
        self.window.attributes("-topmost", True)
        self.window.overrideredirect(True)

        self._load_values()
        self._build_ui()
        self.apply_theme()

        self.window.update_idletasks()
        sw = self.window.winfo_screenwidth()
        sh = self.window.winfo_screenheight()
        w = min(sw - 40, max(580, self.main_frame.winfo_reqwidth() + 4))
        h = min(sh - 80, max(560, self.main_frame.winfo_reqheight() + 4))
        x = max(20, (sw - w) // 2)
        y = max(20, (sh - h) // 2 - 20)
        self.window.geometry(f"{w}x{h}+{x}+{y}")
        apply_apple_window_corners(self.window, radius=20)

        self.window.bind("<Escape>", lambda e: self.close())
        self.window.lift()
        self.window.focus_force()

    def is_visible(self) -> bool:
        try:
            return not self._closed and bool(self.window and self.window.winfo_exists())
        except Exception:
            return False

    def focus(self):
        if self.is_visible():
            self.window.deiconify()
            self.window.lift()
            self.window.focus_force()

    def _load_values(self):
        self.writer.reload_config()
        cfg = self.writer.config
        self.var_vault = tk.StringVar(value=cfg.get("obsidian_vault_path", ""))
        self.var_daily = tk.StringVar(value=cfg.get("daily_notes_folder", "每日闪记"))
        self.var_attach = tk.StringVar(value=cfg.get("attachments_folder", "attachments"))
        self.var_inbox = tk.StringVar(value=cfg.get("inbox_folder", "收件箱"))
        self.var_anchor = tk.StringVar(value=cfg.get("daily_anchor_heading", "## 📥 每日闪念与素材捕捉"))
        self.var_theme = tk.StringVar(value=cfg.get("theme", "dark"))
        self.var_autostart = tk.BooleanVar(value=is_autostart_enabled())

        ai_cfg = cfg.get("ai", {})
        self.var_ai_enabled = tk.BooleanVar(value=bool(ai_cfg.get("enabled", False)))
        self.var_ai_url = tk.StringVar(value=ai_cfg.get("base_url", "https://generativelanguage.googleapis.com/v1beta"))
        self.var_ai_model = tk.StringVar(value=ai_cfg.get("model", "gemini-1.5-flash"))
        self.var_ai_key = tk.StringVar(value=ai_cfg.get("api_key", ""))

    def _build_ui(self):
        th = self.theme
        self.outer_frame = tk.Frame(self.window, padx=1, pady=1)
        self.outer_frame.pack(fill="both", expand=True)

        self.main_frame = tk.Frame(self.outer_frame, padx=20, pady=14)
        self.main_frame.pack(fill="both", expand=True)

        # 1. 顶部标题栏（右上角固定关闭按钮）
        self.top_bar = tk.Frame(self.main_frame)
        self.top_bar.pack(fill="x", pady=(0, 12))

        self.close_btn = AppleCloseButton(
            self.top_bar,
            command=self.close,
            size=28,
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self.close_btn.pack(side="right", padx=(6, 0))

        self.title_lbl = tk.Label(
            self.top_bar,
            text="⚙️ OmniCapture 偏好设置 (按住拖动)",
            font=("Microsoft YaHei UI", 11, "bold"),
        )
        self.title_lbl.pack(side="left")
        make_window_draggable(self.window, self.top_bar, self.title_lbl)

        self._all_labels = []
        self._all_entries = []
        self._all_cards = []
        self._all_checks = []

        # 分区 1：Obsidian 知识库
        self._add_section_header("📁 Obsidian 知识库与目录归档")
        card1 = self._create_card()
        self._add_path_row(card1, "Vault 库路径:", self.var_vault, browse=True)
        self._add_entry_row(card1, "每日日记目录:", self.var_daily)
        self._add_entry_row(card1, "图片附件目录:", self.var_attach)
        self._add_entry_row(card1, "独立卡片目录:", self.var_inbox)
        self._add_entry_row(card1, "日记章节锚点:", self.var_anchor)

        # 分区 2：外观与系统集成
        self._add_section_header("🎨 外观、快捷键与自启动")
        card2 = self._create_card()
        theme_row = tk.Frame(card2)
        theme_row.pack(fill="x", pady=3)
        self._all_cards.append(theme_row)
        lbl_t = tk.Label(theme_row, text="界面主题色系:", width=14, anchor="w", font=("Microsoft YaHei UI", 9))
        lbl_t.pack(side="left")
        self._all_labels.append(lbl_t)

        rb_dark = tk.Radiobutton(
            theme_row, text="🌙 深色石墨", variable=self.var_theme, value="dark",
            command=self._preview_theme_switch, font=("Microsoft YaHei UI", 9),
        )
        rb_light = tk.Radiobutton(
            theme_row, text="☀️ 纯净白银", variable=self.var_theme, value="light",
            command=self._preview_theme_switch, font=("Microsoft YaHei UI", 9),
        )
        rb_dark.pack(side="left", padx=(0, 12))
        rb_light.pack(side="left")
        self._all_checks.extend([rb_dark, rb_light])

        sys_row = tk.Frame(card2)
        sys_row.pack(fill="x", pady=3)
        self._all_cards.append(sys_row)
        cb_auto = tk.Checkbutton(
            sys_row, text="Windows 开机自动启动后台服务", variable=self.var_autostart,
            font=("Microsoft YaHei UI", 9),
        )
        cb_auto.pack(side="left")
        self._all_checks.append(cb_auto)

        hk_lbl = tk.Label(
            sys_row, text="热键: Alt+J 闪记 · Alt+X 截图 · Alt+T 秒翻",
            font=("Microsoft YaHei UI", 8),
        )
        hk_lbl.pack(side="right")
        self._all_labels.append(hk_lbl)

        gpu_row = tk.Frame(card2)
        gpu_row.pack(fill="x", pady=(4, 1))
        self._all_cards.append(gpu_row)
        backend = get_compute_backend_info()
        ollama_m = get_preferred_ollama_model()
        m_txt = f" · 翻译模型: {ollama_m}" if ollama_m else ""
        accel_icon = "🚀" if backend.get("gpu_accelerated") else "⚙️"
        accel_txt = f"{accel_icon} 推理引擎: {backend['device']}{m_txt}"
        gpu_lbl = tk.Label(gpu_row, text=accel_txt, font=("Microsoft YaHei UI", 8, "bold"), anchor="w")
        gpu_lbl.pack(side="left")
        self._all_labels.append(gpu_lbl)

        ocr_row = tk.Frame(card2)
        ocr_row.pack(fill="x", pady=(3, 1))
        self._all_cards.append(ocr_row)
        langs = get_winocr_languages()
        has_en = "en-US" in langs
        ocr_txt = f"📝 系统 OCR 语言包: {', '.join(langs)}" + (" (英文原生65ms已就绪)" if has_en else " (未装英文包，可补装提效)")
        ocr_lbl = tk.Label(ocr_row, text=ocr_txt, font=("Microsoft YaHei UI", 8), anchor="w")
        ocr_lbl.pack(side="left")
        self._all_labels.append(ocr_lbl)

        if not has_en:
            self.copy_en_cmd_btn = ApplePillButton(
                ocr_row,
                text="复制补装命令",
                command=self._copy_en_ocr_cmd,
                width=92,
                height=22,
                bg_color=self.theme["bg_card"],
                pill_color=self.theme["btn_neutral_bg"],
                hover_color=self.theme["btn_neutral_hover"],
                text_color=self.theme["accent_blue"],
                outline_color=self.theme["btn_neutral_border"],
                font=("Microsoft YaHei UI", 8),
            )
            self.copy_en_cmd_btn.pack(side="right")

        # 分区 3：AI 智能提炼配置
        self._add_section_header("🤖 AI 智能提炼与双链（可选）")
        card3 = self._create_card()
        ai_top = tk.Frame(card3)
        ai_top.pack(fill="x", pady=2)
        self._all_cards.append(ai_top)
        cb_ai = tk.Checkbutton(
            ai_top, text="启用云端大模型提炼（未开启则自动尝试本地 Ollama 或离线启发式）",
            variable=self.var_ai_enabled, font=("Microsoft YaHei UI", 9),
        )
        cb_ai.pack(side="left")
        self._all_checks.append(cb_ai)
        self._add_entry_row(card3, "API 地址:", self.var_ai_url)
        self._add_entry_row(card3, "模型名称:", self.var_ai_model)
        self._add_entry_row(card3, "API Key:", self.var_ai_key, show="*")

        # 底部操作区
        self.btn_bar = tk.Frame(self.main_frame)
        self.btn_bar.pack(fill="x", pady=(10, 0))

        self.status_lbl = tk.Label(self.btn_bar, text="", font=("Microsoft YaHei UI", 8))
        self.status_lbl.pack(side="left")

        self.btn_save = ApplePillButton(
            self.btn_bar,
            text="保存并生效",
            command=self.save_settings,
            width=124,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_save.pack(side="right")

        self.btn_cancel = ApplePillButton(
            self.btn_bar,
            text="取消",
            command=self.close,
            width=80,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_cancel.pack(side="right", padx=(0, 8))

    def _add_section_header(self, title: str):
        lbl = tk.Label(self.main_frame, text=title, font=("Microsoft YaHei UI", 9, "bold"), anchor="w")
        lbl.pack(fill="x", pady=(4, 3))
        self._all_labels.append(lbl)

    def _create_card(self):
        frame = tk.Frame(self.main_frame, padx=12, pady=8)
        frame.pack(fill="x", pady=(0, 8))
        self._all_cards.append(frame)
        return frame

    def _add_path_row(self, parent, label_txt: str, var: tk.StringVar, browse: bool = False):
        row = tk.Frame(parent)
        row.pack(fill="x", pady=3)
        self._all_cards.append(row)
        lbl = tk.Label(row, text=label_txt, width=14, anchor="w", font=("Microsoft YaHei UI", 9))
        lbl.pack(side="left")
        self._all_labels.append(lbl)

        ent = tk.Entry(row, textvariable=var, font=("Microsoft YaHei UI", 9), relief="flat", bd=4)
        ent.pack(side="left", fill="x", expand=True)
        self._all_entries.append(ent)

        if browse:
            self.browse_btn = ApplePillButton(
                row,
                text="浏览...",
                command=self._browse_vault,
                width=68,
                height=24,
                bg_color=self.theme["bg_card"],
                pill_color=self.theme["btn_neutral_bg"],
                hover_color=self.theme["btn_neutral_hover"],
                text_color=self.theme["btn_neutral_fg"],
                font=("Microsoft YaHei UI", 8),
            )
            self.browse_btn.pack(side="right", padx=(6, 0))

    def _add_entry_row(self, parent, label_txt: str, var: tk.StringVar, show: str = ""):
        row = tk.Frame(parent)
        row.pack(fill="x", pady=3)
        self._all_cards.append(row)
        lbl = tk.Label(row, text=label_txt, width=14, anchor="w", font=("Microsoft YaHei UI", 9))
        lbl.pack(side="left")
        self._all_labels.append(lbl)

        ent = tk.Entry(row, textvariable=var, show=show, font=("Microsoft YaHei UI", 9), relief="flat", bd=4)
        ent.pack(side="left", fill="x", expand=True)
        self._all_entries.append(ent)

    def _copy_en_ocr_cmd(self):
        cmd = 'Add-WindowsCapability -Online -Name "Language.OCR~~~en-US~0.0.1.0"'
        set_clipboard_text(cmd)
        ToastManager.show("📋 已复制英文 OCR 语言包安装命令（请以管理员 PowerShell 运行）", "info", duration_ms=3000)

    def _browse_vault(self):
        chosen = filedialog.askdirectory(parent=self.window, title="选择 Obsidian Vault 根目录")
        if chosen:
            self.var_vault.set(chosen.replace("\\", "/"))

    def _preview_theme_switch(self):
        from ui_theme import THEMES
        target = self.var_theme.get()
        if target in THEMES:
            self.theme = THEMES[target]
            self.apply_theme()

    def apply_theme(self):
        th = self.theme
        self.window.configure(bg=th["bg_root"])
        self.outer_frame.configure(bg=th["bg_outer_border"])
        self.main_frame.configure(bg=th["bg_root"])
        self.top_bar.configure(bg=th["bg_root"])
        self.title_lbl.configure(fg=th["text_primary"], bg=th["bg_root"])

        self.close_btn.update_colors(
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )

        for card in self._all_cards:
            card.configure(bg=th["bg_card"])
        for lbl in self._all_labels:
            parent_bg = th["bg_root"] if lbl.master == self.main_frame else th["bg_card"]
            fg_col = th["accent_blue"] if lbl.master == self.main_frame else th["text_body"]
            lbl.configure(bg=parent_bg, fg=fg_col)
        for ent in self._all_entries:
            ent.configure(bg=th["bg_input"], fg=th["text_body"], insertbackground=th["accent_blue"])
        for chk in self._all_checks:
            chk.configure(
                bg=th["bg_card"],
                fg=th["text_body"],
                activebackground=th["bg_card"],
                activeforeground=th["text_primary"],
                selectcolor=th["bg_input"],
            )

        if hasattr(self, "browse_btn"):
            self.browse_btn.update_colors(
                th["bg_card"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"], th["btn_neutral_border"]
            )
        if hasattr(self, "copy_en_cmd_btn"):
            self.copy_en_cmd_btn.update_colors(
                th["bg_card"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["accent_blue"], th["btn_neutral_border"]
            )

        self.btn_bar.configure(bg=th["bg_root"])
        self.status_lbl.configure(bg=th["bg_root"], fg=th["text_muted"])
        self.btn_cancel.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"])
        self.btn_save.update_colors(th["bg_root"], th["btn_pill_bg"], th["btn_pill_hover"], th["btn_pill_fg"])

    def save_settings(self):
        vault = self.var_vault.get().strip()
        if not vault:
            self.status_lbl.configure(text="⚠ Obsidian 库路径不能为空", fg=self.theme["close_hover_bg"])
            return

        self.writer.reload_config()
        cfg = dict(self.writer.config)
        cfg["obsidian_vault_path"] = vault
        cfg["daily_notes_folder"] = self.var_daily.get().strip() or "每日闪记"
        cfg["attachments_folder"] = self.var_attach.get().strip() or "attachments"
        cfg["inbox_folder"] = self.var_inbox.get().strip() or "收件箱"
        cfg["daily_anchor_heading"] = self.var_anchor.get().strip()
        cfg["theme"] = self.var_theme.get() or "dark"

        ai_cfg = dict(cfg.get("ai", {}))
        ai_cfg["enabled"] = bool(self.var_ai_enabled.get())
        ai_cfg["base_url"] = self.var_ai_url.get().strip() or "https://generativelanguage.googleapis.com/v1beta"
        ai_cfg["model"] = self.var_ai_model.get().strip() or "gemini-1.5-flash"
        ai_cfg["api_key"] = self.var_ai_key.get().strip()
        cfg["ai"] = ai_cfg

        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)

        self.writer.reload_config()
        ThemeManager._current_theme = cfg["theme"]
        set_autostart(bool(self.var_autostart.get()))
        ToastManager.show("✓ 设置已保存并即时生效", "success")
        self.close()

    def close(self):
        self._closed = True
        try:
            if self.window and self.window.winfo_exists():
                self.window.destroy()
        except Exception:
            pass
        self.window = None
