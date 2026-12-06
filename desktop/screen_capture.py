import io
import math
import time
import queue
import threading
import tkinter as tk
from PIL import ImageGrab, ImageTk, Image, ImageDraw, ImageFont
from obsidian_writer import ObsidianWriter
from translation_service import TranslationService, get_preferred_ollama_model, list_translation_history
from ai_service import AIService
from ui_theme import ThemeManager, make_window_draggable
from apple_widgets import AppleCloseButton, ApplePillButton, apply_apple_window_corners
from context_tracker import set_clipboard_text, set_clipboard_dib
from toast_hud import ToastManager
from pin_window import PinImageWindow
from image_translator import translate_image_in_place


def _load_pil_font(size: int = 16):
    for font_name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(font_name, size)
        except Exception:
            continue
    return ImageFont.load_default()


class TranslationDialog:
    """截图与划词智能翻译弹窗（行业 TOP5 极简 UI、两段式 GPU 流式精译、语种/引擎切换、右上角关闭）"""
    _shared_instance = None

    LANG_MODES = [
        ("zh-CN", "自动 → 中文"),
        ("en", "中文 → 英文"),
        ("ja", "自动 → 日文"),
    ]
    ENGINE_MODES = [
        ("dual", "✨ 双段精译"),
        ("gpu", "🚀 GPU流式"),
        ("auto", "⚡ 极速快译"),
        ("google", "🌐 Google"),
    ]

    @classmethod
    def prewarm(cls, parent, writer: ObsidianWriter):
        try:
            if cls._shared_instance and cls._shared_instance.dialog and cls._shared_instance.dialog.winfo_exists():
                return cls._shared_instance
        except Exception:
            pass
        inst = cls(parent, image=None, writer=writer, _reusable=True, _start_hidden=True)
        cls._shared_instance = inst
        return inst

    @classmethod
    def open_reusable(cls, parent, image: Image.Image, writer: ObsidianWriter):
        inst = cls._shared_instance
        try:
            if inst and inst.dialog and inst.dialog.winfo_exists():
                inst.reopen(image, writer)
                return inst
        except Exception:
            pass
        inst = cls(parent, image=image, writer=writer, _reusable=True, _start_hidden=False)
        cls._shared_instance = inst
        return inst

    @classmethod
    def open_text_reusable(cls, parent, text: str, writer: ObsidianWriter):
        """全局 Alt+T 划词秒翻入口：跳过截图与 OCR，直接进入极速翻译流"""
        inst = cls._shared_instance
        try:
            if inst and inst.dialog and inst.dialog.winfo_exists():
                inst.reopen_text(text, writer)
                return inst
        except Exception:
            pass
        inst = cls(parent, image=None, writer=writer, _reusable=True, _start_hidden=True)
        cls._shared_instance = inst
        inst.reopen_text(text, writer)
        return inst

    @classmethod
    def open_bilingual_reusable(cls, parent, original_text: str, translated_text: str, writer: ObsidianWriter, image: Image.Image = None):
        """从原位译图一键切换至双语文本/Obsidian入库视图（免二次OCR与翻译）"""
        inst = cls._shared_instance
        try:
            if inst and inst.dialog and inst.dialog.winfo_exists():
                inst.reopen_bilingual(original_text, translated_text, writer, image=image)
                return inst
        except Exception:
            pass
        inst = cls(parent, image=None, writer=writer, _reusable=True, _start_hidden=True)
        cls._shared_instance = inst
        inst.reopen_bilingual(original_text, translated_text, writer, image=image)
        return inst

    @classmethod
    def destroy_shared(cls):
        inst = cls._shared_instance
        cls._shared_instance = None
        if inst is not None:
            inst._reusable = False
            inst._closed = True
            try:
                if inst.dialog and inst.dialog.winfo_exists():
                    inst.dialog.destroy()
            except Exception:
                pass

    def __init__(self, parent, image: Image.Image, writer: ObsidianWriter, _reusable: bool = False, _start_hidden: bool = False):
        self.theme = ThemeManager.load_theme()
        self._applied_theme_name = self.theme["name"]
        self._reusable = _reusable
        self._closed = False
        self._is_saving = False
        self._req_id = 0
        self._ui_queue = queue.Queue()
        self._poll_after_id = None
        self._lang_idx = 0
        self._engine_idx = 0
        self._history_visible = False

        self.dialog = tk.Toplevel(parent)
        self.dialog.title("OmniCapture 智能翻译")
        self.dialog.attributes("-topmost", True)
        self.dialog.overrideredirect(True)

        screen_w = self.dialog.winfo_screenwidth()
        screen_h = self.dialog.winfo_screenheight()
        w = min(680, max(540, screen_w - 40))
        h = min(660, max(500, screen_h - 80))
        x = max(20, (screen_w - w) // 2)
        y = max(20, (screen_h - h) // 2 - 20)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")
        self.dialog.bind("<Escape>", lambda e: self._close())

        self.image = image
        self.writer = writer
        self.ai_service = AIService(config_path=getattr(writer, "config_path", None))
        self.original_text = "正在识别中..."
        self.translated_text = "正在翻译中..."
        self.ai_data = None

        self._build_ui()
        self.apply_theme()

        self.dialog.update_idletasks()
        apply_apple_window_corners(self.dialog, radius=18)

        if _start_hidden:
            self._closed = True
            self.dialog.withdraw()
        else:
            self._start_active_session()

    def _current_lang(self) -> str:
        return self.LANG_MODES[self._lang_idx][0]

    def _current_engine(self) -> str:
        return self.ENGINE_MODES[self._engine_idx][0]

    def cycle_lang_mode(self):
        self._lang_idx = (self._lang_idx + 1) % len(self.LANG_MODES)
        self.lang_btn.set_text(self.LANG_MODES[self._lang_idx][1])
        self.retranslate_current()

    def cycle_engine_mode(self):
        self._engine_idx = (self._engine_idx + 1) % len(self.ENGINE_MODES)
        self.engine_btn.set_text(self.ENGINE_MODES[self._engine_idx][1])
        self.retranslate_current()

    def retranslate_current(self):
        cur_orig = self.txt_orig.get("1.0", tk.END).strip()
        if not cur_orig or cur_orig.startswith(("正在识别", "(未能识别", "请输入需要")):
            return
        self.original_text = cur_orig
        self.translated_text = "正在重译..."
        self.txt_trans.delete("1.0", tk.END)
        self.txt_trans.insert(tk.END, self.translated_text)
        self.status_lbl.config(text="正在按当前模式重新翻译...", fg=self.theme["accent_blue"])

        self._closed = False
        self._req_id += 1
        req_id = self._req_id
        if not self._poll_after_id:
            self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
        threading.Thread(target=self._async_translate_only, args=(req_id, cur_orig), daemon=True).start()

    def reopen(self, image: Image.Image, writer: ObsidianWriter = None):
        if writer is not None:
            self.writer = writer
            self.ai_service = AIService(config_path=getattr(writer, "config_path", None))
        self.image = image
        self._is_saving = False
        self.ai_data = None
        self.original_text = "正在极速识别中..."
        self.translated_text = "等待原文..."
        self._reset_ui_for_reopen()
        self.dialog.deiconify()
        self._start_active_session()

    def reopen_text(self, text: str, writer: ObsidianWriter = None):
        """划词直译模式打开"""
        if writer is not None:
            self.writer = writer
            self.ai_service = AIService(config_path=getattr(writer, "config_path", None))
        self.image = None
        self._is_saving = False
        self.ai_data = None
        clean = (text or "").strip()
        if clean:
            self.original_text = clean
            self.translated_text = "正在极速翻译..."
        else:
            self.original_text = ""
            self.translated_text = ""

        self._reset_ui_for_reopen()
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()

        if clean:
            self._closed = False
            self._req_id += 1
            req_id = self._req_id
            if not self._poll_after_id:
                self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
            threading.Thread(target=self._async_translate_only, args=(req_id, clean), daemon=True).start()
        else:
            self._closed = False
            self.status_lbl.config(text="输入或粘贴原文后，按 Ctrl+Enter 立即翻译", fg=self.theme["text_muted"])
            self.txt_orig.focus_set()

    def reopen_bilingual(self, original_text: str, translated_text: str, writer: ObsidianWriter = None, image: Image.Image = None):
        """预填原文与译文直接打开（仅后台毫秒级生成 AI 洞察）"""
        if writer is not None:
            self.writer = writer
            self.ai_service = AIService(config_path=getattr(writer, "config_path", None))
        self.image = image
        self._is_saving = False
        self.ai_data = None
        self.original_text = (original_text or "").strip()
        self.translated_text = (translated_text or "").strip()

        self._reset_ui_for_reopen()
        self._closed = False
        self._req_id += 1
        req_id = self._req_id
        self.status_lbl.config(text="✓ 已同步原位双语文本", fg=self.theme["accent_green"])
        self.dialog.deiconify()
        self.dialog.lift()
        self.dialog.focus_force()

        if not self._poll_after_id:
            self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)

        def _ai_worker():
            src = self.translated_text or self.original_text
            if not src:
                return
            ai_res = self.ai_service.analyze_content(src, is_translation=True)
            if self._closed or req_id != self._req_id:
                return
            self.ai_data = ai_res

            def _apply_ai():
                self.txt_ai.delete("1.0", tk.END)
                summary = self.ai_data.get("summary", "")
                key_pts = "\n".join([f"• {p}" for p in self.ai_data.get("key_points", [])])
                links = " | ".join([f"[[{w}]]" for w in self.ai_data.get("wikilinks", [])])
                tags = " ".join([f"#{t}" for t in self.ai_data.get("tags", [])])
                self.txt_ai.insert(tk.END, f"💡 {summary}\n\n{key_pts}\n\n🔗 {links}  {tags}")

            self._safe_ui(_apply_ai, req_id)

        threading.Thread(target=_ai_worker, daemon=True).start()

    def _reset_ui_for_reopen(self):
        self._hide_history_panel()
        while not self._ui_queue.empty():
            try:
                self._ui_queue.get_nowait()
            except Exception:
                break

        new_theme = ThemeManager.load_theme()
        if new_theme["name"] != self._applied_theme_name:
            self.theme = new_theme
            self.apply_theme()
        else:
            self.btn_save.set_text("存入 Obsidian")
            self.btn_save.set_enabled(True)
            self.status_lbl.config(text="准备就绪...", fg=self.theme["text_muted"])

        self.txt_orig.delete("1.0", tk.END)
        if self.original_text:
            self.txt_orig.insert(tk.END, self.original_text)
        self.txt_trans.delete("1.0", tk.END)
        if self.translated_text:
            self.txt_trans.insert(tk.END, self.translated_text)
        self.txt_ai.delete("1.0", tk.END)

    def _start_active_session(self):
        self._closed = False
        self._req_id += 1
        req_id = self._req_id
        self.dialog.lift()
        self.dialog.focus_force()
        if self._poll_after_id:
            try:
                self.dialog.after_cancel(self._poll_after_id)
            except Exception:
                pass
        self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
        threading.Thread(target=self._async_process, args=(req_id,), daemon=True).start()

    def _safe_ui(self, fn, req_id=None):
        if not self._closed and (req_id is None or req_id == self._req_id):
            self._ui_queue.put((req_id, fn))

    def _poll_ui_queue(self):
        self._poll_after_id = None
        if self._closed:
            return
        try:
            if not (self.dialog and self.dialog.winfo_exists()):
                self._closed = True
                return
            while not self._ui_queue.empty():
                req_id, fn = self._ui_queue.get_nowait()
                if not self._closed and (req_id is None or req_id == self._req_id):
                    fn()
            if not self._closed and self.dialog.winfo_exists():
                self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
        except tk.TclError:
            self._closed = True

    def _close(self):
        self._closed = True
        self._req_id += 1
        if self._poll_after_id and self.dialog:
            try:
                self.dialog.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        try:
            if self.dialog and self.dialog.winfo_exists():
                if self._reusable:
                    self.dialog.withdraw()
                else:
                    self.dialog.destroy()
        except tk.TclError:
            pass

    def _build_ui(self):
        th = self.theme
        self.outer_frame = tk.Frame(self.dialog, padx=1, pady=1)
        self.outer_frame.pack(fill="both", expand=True)

        self.main_frame = tk.Frame(self.outer_frame, padx=20, pady=14)
        self.main_frame.pack(fill="both", expand=True)

        # 1. 极简顶栏（标题 + 语种切换 + 引擎切换 + 主题切换 + 右上角关闭）
        self.top_bar = tk.Frame(self.main_frame)
        self.top_bar.pack(fill="x", pady=(0, 12))

        self.close_btn = AppleCloseButton(
            self.top_bar,
            command=self._close,
            size=28,
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self.close_btn.pack(side="right", padx=(6, 0))

        self.theme_btn = ApplePillButton(
            self.top_bar,
            text=th["theme_toggle_icon"],
            command=self.toggle_theme,
            width=74,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.theme_btn.pack(side="right", padx=(6, 0))

        self.engine_btn = ApplePillButton(
            self.top_bar,
            text=self.ENGINE_MODES[self._engine_idx][1],
            command=self.cycle_engine_mode,
            width=96,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_blue"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        self.engine_btn.pack(side="right", padx=(6, 0))

        self.lang_btn = ApplePillButton(
            self.top_bar,
            text=self.LANG_MODES[self._lang_idx][1],
            command=self.cycle_lang_mode,
            width=94,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.lang_btn.pack(side="right", padx=(6, 0))

        self.history_btn = ApplePillButton(
            self.top_bar,
            text="历史",
            command=self.toggle_history_panel,
            width=50,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.history_btn.pack(side="right", padx=(6, 0))

        self.title_lbl = tk.Label(
            self.top_bar,
            text="智能翻译",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.title_lbl.pack(side="left")

        make_window_draggable(self.dialog, self.top_bar, self.title_lbl)

        # 可折叠翻译历史抽屉（读取本地 SQLite cache，默认隐藏）
        self.history_panel = tk.Frame(self.main_frame, padx=10, pady=8, highlightthickness=1)
        self._history_hdr = tk.Label(
            self.history_panel,
            text="最近翻译历史（点击自动回填）",
            font=("Microsoft YaHei UI", 8, "bold"),
            anchor="w",
        )
        self._history_hdr.pack(fill="x", pady=(0, 6))
        self.history_list_frame = tk.Frame(self.history_panel)
        self.history_list_frame.pack(fill="x")

        # 2. 原文卡（支持编辑后 Ctrl+Enter 立即重译）
        orig_hdr = tk.Frame(self.main_frame, bg=th["bg_root"])
        orig_hdr.pack(fill="x", pady=(0, 3))
        self._orig_hdr = orig_hdr
        self.lbl_orig = tk.Label(orig_hdr, text="原文  (Ctrl+Enter 重译)", font=("Microsoft YaHei UI", 8, "bold"))
        self.lbl_orig.pack(side="left")

        self.card_orig = tk.Frame(self.main_frame, padx=1, pady=1)
        self.card_orig.pack(fill="x", pady=(0, 10))
        self.txt_orig = tk.Text(self.card_orig, font=("Microsoft YaHei UI", 10), height=4, wrap="word", relief="flat", padx=12, pady=8)
        self.txt_orig.pack(fill="x")
        if self.original_text:
            self.txt_orig.insert(tk.END, self.original_text)
        self.txt_orig.bind("<Control-Return>", lambda e: (self.retranslate_current(), "break")[1])

        # 3. 译文卡
        self.lbl_trans = tk.Label(self.main_frame, text="译文", font=("Microsoft YaHei UI", 8, "bold"))
        self.lbl_trans.pack(anchor="w", pady=(0, 3))

        self.card_trans = tk.Frame(self.main_frame, padx=1, pady=1)
        self.card_trans.pack(fill="x", pady=(0, 10))
        self.txt_trans = tk.Text(self.card_trans, font=("Microsoft YaHei UI", 10, "bold"), height=5, wrap="word", relief="flat", padx=12, pady=8)
        self.txt_trans.pack(fill="x")
        if self.translated_text:
            self.txt_trans.insert(tk.END, self.translated_text)

        # 4. AI 洞察卡
        self.lbl_ai = tk.Label(self.main_frame, text="AI 核心洞察与双链", font=("Microsoft YaHei UI", 8, "bold"))
        self.lbl_ai.pack(anchor="w", pady=(0, 3))

        self.card_ai = tk.Frame(self.main_frame, padx=1, pady=1)
        self.card_ai.pack(fill="both", expand=True, pady=(0, 12))
        self.txt_ai = tk.Text(self.card_ai, font=("Microsoft YaHei UI", 9), height=5, wrap="word", relief="flat", padx=12, pady=8)
        self.txt_ai.pack(fill="both", expand=True)

        # 5. 底部精炼操作栏
        self.btn_bar = tk.Frame(self.main_frame)
        self.btn_bar.pack(fill="x")

        self.status_lbl = tk.Label(self.btn_bar, text="正在处理...", font=("Microsoft YaHei UI", 8))
        self.status_lbl.pack(side="left")

        self.btn_save = ApplePillButton(
            self.btn_bar,
            text="存入 Obsidian",
            command=self.save_to_obsidian,
            width=120,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_save.pack(side="right", padx=(6, 0))

        self.btn_copy = ApplePillButton(
            self.btn_bar,
            text="复制译文",
            command=self.copy_trans,
            width=86,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["text_primary"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_copy.pack(side="right", padx=4)

        self.btn_clear = ApplePillButton(
            self.btn_bar,
            text="重译",
            command=self.retranslate_current,
            width=62,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_clear.pack(side="right", padx=4)

    def _clear_ai_text(self):
        self.txt_ai.delete("1.0", tk.END)

    def _hide_history_panel(self):
        if getattr(self, "_history_visible", False):
            self._history_visible = False
            try:
                self.history_panel.pack_forget()
            except Exception:
                pass
            th = self.theme
            self.history_btn.update_colors(
                th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"],
                th["btn_neutral_fg"], th["btn_neutral_border"],
            )

    def toggle_history_panel(self):
        if self._history_visible:
            self._hide_history_panel()
            return
        self._history_visible = True
        self._refresh_history_list()
        self.history_panel.pack(fill="x", after=self.top_bar, pady=(0, 10))
        th = self.theme
        self.history_btn.update_colors(
            th["bg_root"], th["accent_blue"], th["accent_blue_hover"],
            "#FFFFFF", th["accent_blue"],
        )

    def _refresh_history_list(self):
        th = self.theme
        for child in self.history_list_frame.winfo_children():
            child.destroy()

        items = list_translation_history(limit=8)
        if not items:
            empty_lbl = tk.Label(
                self.history_list_frame,
                text="暂无本地翻译记录",
                font=("Microsoft YaHei UI", 8),
                fg=th["text_muted"],
                bg=th["bg_card"],
                anchor="w",
                pady=4,
            )
            empty_lbl.pack(fill="x")
            return

        for item in items:
            src_short = (item.get("source") or "").replace("\n", " ")[:26]
            tr_short = (item.get("translated") or "").replace("\n", " ")[:32]
            badge = f"{item.get('engine', '')}/{item.get('target_lang', '')}"
            row = tk.Label(
                self.history_list_frame,
                text=f"[{badge}] {src_short}  →  {tr_short}",
                font=("Microsoft YaHei UI", 8),
                fg=th["text_body"],
                bg=th["bg_card"],
                anchor="w",
                padx=6,
                pady=3,
                cursor="hand2",
            )
            row.pack(fill="x", pady=1)
            row.bind("<Enter>", lambda e, w=row: w.configure(bg=th["tag_hover"]))
            row.bind("<Leave>", lambda e, w=row: w.configure(bg=th["bg_card"]))
            row.bind("<Button-1>", lambda e, it=item: self._load_history_item(it))

    def _load_history_item(self, item: dict):
        self._req_id += 1
        src = item.get("source", "")
        tr = item.get("translated", "")
        self.original_text = src
        self.translated_text = tr
        self.txt_orig.delete("1.0", tk.END)
        self.txt_orig.insert(tk.END, src)
        self.txt_trans.delete("1.0", tk.END)
        self.txt_trans.insert(tk.END, tr)
        self.status_lbl.config(text="✓ 已加载历史译文", fg=self.theme["accent_green"])
        self._hide_history_panel()

    def apply_theme(self):
        th = self.theme
        self._applied_theme_name = th["name"]
        self.dialog.configure(bg=th["bg_root"])
        self.outer_frame.configure(bg=th["bg_outer_border"])
        self.main_frame.configure(bg=th["bg_root"])
        self.top_bar.configure(bg=th["bg_root"])
        self._orig_hdr.configure(bg=th["bg_root"])

        self.close_btn.update_colors(
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self.title_lbl.configure(fg=th["text_primary"], bg=th["bg_root"])
        self.lang_btn.update_colors(
            th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"], th["btn_neutral_border"]
        )
        self.history_btn.update_colors(
            th["bg_root"],
            th["accent_blue"] if self._history_visible else th["btn_neutral_bg"],
            th["accent_blue_hover"] if self._history_visible else th["btn_neutral_hover"],
            "#FFFFFF" if self._history_visible else th["btn_neutral_fg"],
            th["accent_blue"] if self._history_visible else th["btn_neutral_border"],
        )
        self.history_panel.configure(bg=th["bg_card"], highlightbackground=th["input_border"])
        self._history_hdr.configure(bg=th["bg_card"], fg=th["text_secondary"])
        self.history_list_frame.configure(bg=th["bg_card"])
        if getattr(self, "_history_visible", False):
            self._refresh_history_list()
        self.engine_btn.update_colors(
            th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["accent_blue"], th["btn_neutral_border"]
        )
        self.theme_btn.update_colors(
            th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"],
            th["btn_neutral_border"], text=th["theme_toggle_icon"],
        )

        self.lbl_orig.configure(fg=th["text_secondary"], bg=th["bg_root"])
        self.card_orig.configure(bg=th["input_border"])
        self.txt_orig.configure(bg=th["bg_input"], fg=th["text_body"], insertbackground=th["accent_blue"])

        self.lbl_trans.configure(fg=th["accent_blue"], bg=th["bg_root"])
        self.card_trans.configure(bg=th["input_border"])
        self.txt_trans.configure(bg=th["bg_input"], fg=th["text_primary"], insertbackground=th["accent_blue"])

        self.lbl_ai.configure(fg=th["text_secondary"], bg=th["bg_root"])
        self.card_ai.configure(bg=th["input_border"])
        self.txt_ai.configure(bg=th["bg_input"], fg=th["text_body"], insertbackground=th["accent_orange"])

        self.btn_bar.configure(bg=th["bg_root"])
        self.status_lbl.configure(fg=th["text_muted"], bg=th["bg_root"])

        self.btn_clear.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"], th["btn_neutral_border"])
        self.btn_copy.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["text_primary"], th["btn_neutral_border"])
        self.btn_save.update_colors(th["bg_root"], th["btn_pill_bg"], th["btn_pill_hover"], th["btn_pill_fg"])

    def toggle_theme(self):
        self.theme = ThemeManager.toggle_theme()
        self.apply_theme()

    def _async_process(self, req_id: int):
        img_snap = self.image
        if img_snap is None:
            return
        original = TranslationService.ocr_image_fast(img_snap)
        if self._closed or req_id != self._req_id:
            return

        if not original:
            self.original_text = "(未能识别到清晰文本，请尝试框选字迹对比度更高、更密集的区域)"
            self.translated_text = ""

            def show_empty():
                self.txt_orig.delete("1.0", tk.END)
                self.txt_orig.insert(tk.END, self.original_text)
                self.txt_trans.delete("1.0", tk.END)
                self.txt_ai.delete("1.0", tk.END)
                self.status_lbl.config(text="未检测到清晰文本", fg=self.theme["accent_orange"])

            self._safe_ui(show_empty, req_id)
            return

        self.original_text = original

        def update_orig_ui():
            self.txt_orig.delete("1.0", tk.END)
            self.txt_orig.insert(tk.END, self.original_text)
            self.status_lbl.config(text="原文已就绪，正在极速翻译...", fg=self.theme["accent_blue"])

        self._safe_ui(update_orig_ui, req_id)
        self._async_translate_only(req_id, original)

    def _async_translate_only(self, req_id: int, source_text: str):
        target_lang = self._current_lang()
        engine = self._current_engine()

        if engine == "gpu":
            # 纯 GPU 流式模式
            self._run_gpu_stream_phase(req_id, source_text, target_lang)
        elif engine == "dual":
            # 阶段 1：~50-120ms 在线快译抢先上屏
            fast_trans = TranslationService.translate_text(source_text, target_lang=target_lang, engine="auto")
            if self._closed or req_id != self._req_id:
                return
            self.translated_text = fast_trans

            def update_fast():
                self.txt_trans.delete("1.0", tk.END)
                self.txt_trans.insert(tk.END, self.translated_text)
                self.status_lbl.config(text="⚡ 快译已就绪 · 正在 RTX 4070 精译...", fg=self.theme["accent_blue"])

            self._safe_ui(update_fast, req_id)

            # 阶段 2：若本地显卡翻译模型可用，后台流式精译无缝覆写
            model = get_preferred_ollama_model()
            if model:
                self._run_gpu_stream_phase(req_id, source_text, target_lang, model=model)
            else:
                self._safe_ui(lambda: self.status_lbl.config(text="✓ 翻译就绪", fg=self.theme["accent_green"]), req_id)
        else:
            trans = TranslationService.translate_text(source_text, target_lang=target_lang, engine=engine)
            if self._closed or req_id != self._req_id:
                return
            self.translated_text = trans

            def update_direct():
                self.txt_trans.delete("1.0", tk.END)
                self.txt_trans.insert(tk.END, self.translated_text)
                self.status_lbl.config(text="✓ 翻译就绪", fg=self.theme["accent_green"])

            self._safe_ui(update_direct, req_id)

        # 生成 AI 洞察（默认走 <0.2ms 启发式，绝不阻塞）
        ai_res = self.ai_service.analyze_content(self.translated_text or source_text, is_translation=True)
        if self._closed or req_id != self._req_id:
            return
        self.ai_data = ai_res

        def update_ai_ui():
            self.txt_ai.delete("1.0", tk.END)
            summary = self.ai_data.get("summary", "")
            key_pts = "\n".join([f"• {p}" for p in self.ai_data.get("key_points", [])])
            links = " | ".join([f"[[{w}]]" for w in self.ai_data.get("wikilinks", [])])
            tags = " ".join([f"#{t}" for t in self.ai_data.get("tags", [])])
            ai_display = f"💡 {summary}\n\n{key_pts}\n\n🔗 {links}  {tags}"
            self.txt_ai.insert(tk.END, ai_display)

        self._safe_ui(update_ai_ui, req_id)

    def _run_gpu_stream_phase(self, req_id: int, source_text: str, target_lang: str, model: str = None):
        import time as _time
        last_push = [0.0]

        def on_chunk(partial: str):
            if self._closed or req_id != self._req_id:
                return
            now = _time.monotonic()
            # 节流 35ms 刷新 UI，既流式丝滑又零 UI 负担
            if now - last_push[0] < 0.035:
                return
            last_push[0] = now

            def _push(txt=partial):
                self.txt_trans.delete("1.0", tk.END)
                self.txt_trans.insert(tk.END, txt)

            self._safe_ui(_push, req_id)

        refined = TranslationService.translate_stream_gpu(
            source_text, target_lang=target_lang, on_chunk=on_chunk, model=model
        )
        if self._closed or req_id != self._req_id:
            return
        if refined:
            self.translated_text = refined

            def _final(txt=refined):
                self.txt_trans.delete("1.0", tk.END)
                self.txt_trans.insert(tk.END, txt)
                self.status_lbl.config(text="✓ RTX 4070 精译完成", fg=self.theme["accent_green"])

            self._safe_ui(_final, req_id)
        else:
            def _fallback_status():
                self.status_lbl.config(text="✓ 极速翻译就绪", fg=self.theme["accent_green"])

            self._safe_ui(_fallback_status, req_id)

    def copy_trans(self):
        content = self.txt_trans.get("1.0", tk.END).strip()
        if set_clipboard_text(content):
            self.status_lbl.config(text="✓ 译文已复制到剪贴板", fg=self.theme["accent_blue"])
        else:
            self.dialog.clipboard_clear()
            self.dialog.clipboard_append(content)
            self.status_lbl.config(text="✓ 译文已复制", fg=self.theme["accent_blue"])
        ToastManager.show("📋 译文已复制到剪贴板", "info")

    def save_to_obsidian(self):
        if self._is_saving:
            return
        self._is_saving = True
        self.btn_save.set_text("保存中...")
        self.btn_save.set_enabled(False)

        orig = self.txt_orig.get("1.0", tk.END).strip()
        trans = self.txt_trans.get("1.0", tk.END).strip()
        img = self.image
        ai_data = self.ai_data
        req_id = self._req_id

        def worker():
            try:
                if img is not None:
                    self.writer.save_translation(img, orig, trans, ai_data=ai_data)
                else:
                    # 划词直译入库今日日记
                    self.writer.save_quick_jot(text=trans, tags=["划词翻译"], quote=orig, ai_data=ai_data)
                self._safe_ui(self._on_save_done, req_id)
            except Exception as e:
                self._safe_ui(lambda err=e: self._on_save_err(str(err)), req_id)

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_done(self):
        self.status_lbl.config(text="✓ 已存入 Obsidian", fg=self.theme["accent_green"])
        ToastManager.show("✓ 翻译内容已存入 Obsidian", "success")
        self.dialog.after(800, self._close)

    def _on_save_err(self, err_msg: str):
        self._is_saving = False
        self.btn_save.set_text("存入 Obsidian")
        self.btn_save.set_enabled(True)
        self.status_lbl.config(text=f"保存失败：{err_msg[:36]}", fg=self.theme["close_hover_bg"])


class OCRExtractDialog:
    """截图文字提取极简悬浮面板（预热复用秒开、右上角关闭、WinOCR+GPU双引擎精校）"""
    _shared_instance = None

    @classmethod
    def prewarm(cls, parent, writer: ObsidianWriter):
        try:
            if cls._shared_instance and cls._shared_instance.dialog and cls._shared_instance.dialog.winfo_exists():
                return cls._shared_instance
        except Exception:
            pass
        inst = cls(parent, image=None, writer=writer, _reusable=True, _start_hidden=True)
        cls._shared_instance = inst
        return inst

    @classmethod
    def open_reusable(cls, parent, image: Image.Image, writer: ObsidianWriter):
        inst = cls._shared_instance
        try:
            if inst and inst.dialog and inst.dialog.winfo_exists():
                inst.reopen(image, writer)
                return inst
        except Exception:
            pass
        inst = cls(parent, image=image, writer=writer, _reusable=True, _start_hidden=False)
        cls._shared_instance = inst
        return inst

    @classmethod
    def destroy_shared(cls):
        inst = cls._shared_instance
        cls._shared_instance = None
        if inst is not None:
            inst._reusable = False
            inst._closed = True
            try:
                if inst.dialog and inst.dialog.winfo_exists():
                    inst.dialog.destroy()
            except Exception:
                pass

    def __init__(self, parent, image: Image.Image, writer: ObsidianWriter, _reusable: bool = False, _start_hidden: bool = False):
        self.theme = ThemeManager.load_theme()
        self._applied_theme_name = self.theme["name"]
        self._reusable = _reusable
        self._closed = False
        self._is_saving = False
        self._req_id = 0
        self._ui_queue = queue.Queue()
        self._poll_after_id = None

        self.dialog = tk.Toplevel(parent)
        self.dialog.title("OmniCapture 文字提取")
        self.dialog.attributes("-topmost", True)
        self.dialog.overrideredirect(True)

        screen_w = self.dialog.winfo_screenwidth()
        screen_h = self.dialog.winfo_screenheight()
        w = min(620, max(500, screen_w - 40))
        h = min(480, max(380, screen_h - 80))
        x = max(20, (screen_w - w) // 2)
        y = max(20, (screen_h - h) // 2 - 20)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")
        self.dialog.bind("<Escape>", lambda e: self._close())

        self.image = image
        self.writer = writer
        self.extracted_text = "正在识别中..."

        self._build_ui()
        self.apply_theme()

        self.dialog.update_idletasks()
        apply_apple_window_corners(self.dialog, radius=18)

        if _start_hidden:
            self._closed = True
            self.dialog.withdraw()
        else:
            self._start_active_session()

    def reopen(self, image: Image.Image, writer: ObsidianWriter = None):
        if writer is not None:
            self.writer = writer
        self.image = image
        self._is_saving = False
        self.extracted_text = "正在极速识别中..."

        while not self._ui_queue.empty():
            try:
                self._ui_queue.get_nowait()
            except Exception:
                break

        new_theme = ThemeManager.load_theme()
        if new_theme["name"] != self._applied_theme_name:
            self.theme = new_theme
            self.apply_theme()
        else:
            self.btn_save.set_text("存入 Obsidian")
            self.btn_save.set_enabled(True)
            self.status_lbl.config(text="正在极速识别...", fg=self.theme["text_muted"])

        self.txt_content.delete("1.0", tk.END)
        self.txt_content.insert(tk.END, self.extracted_text)

        self._closed = False
        self.dialog.deiconify()
        self._start_active_session()

    def _start_active_session(self):
        self._closed = False
        self._req_id += 1
        req_id = self._req_id
        self.dialog.lift()
        self.dialog.focus_force()
        if self._poll_after_id:
            try:
                self.dialog.after_cancel(self._poll_after_id)
            except Exception:
                pass
        self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
        threading.Thread(target=self._async_ocr, args=(req_id,), daemon=True).start()

    def _safe_ui(self, fn, req_id=None):
        if not self._closed and (req_id is None or req_id == self._req_id):
            self._ui_queue.put((req_id, fn))

    def _poll_ui_queue(self):
        self._poll_after_id = None
        if self._closed:
            return
        try:
            if not (self.dialog and self.dialog.winfo_exists()):
                self._closed = True
                return
            while not self._ui_queue.empty():
                req_id, fn = self._ui_queue.get_nowait()
                if not self._closed and (req_id is None or req_id == self._req_id):
                    fn()
            if not self._closed and self.dialog.winfo_exists():
                self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
        except tk.TclError:
            self._closed = True

    def _close(self):
        self._closed = True
        self._req_id += 1
        if self._poll_after_id and self.dialog:
            try:
                self.dialog.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        try:
            if self.dialog and self.dialog.winfo_exists():
                if self._reusable:
                    self.dialog.withdraw()
                else:
                    self.dialog.destroy()
        except tk.TclError:
            pass

    def _build_ui(self):
        th = self.theme
        self.outer_frame = tk.Frame(self.dialog, padx=1, pady=1)
        self.outer_frame.pack(fill="both", expand=True)

        self.main_frame = tk.Frame(self.outer_frame, padx=20, pady=14)
        self.main_frame.pack(fill="both", expand=True)

        self.top_bar = tk.Frame(self.main_frame)
        self.top_bar.pack(fill="x", pady=(0, 12))

        self.close_btn = AppleCloseButton(
            self.top_bar,
            command=self._close,
            size=28,
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self.close_btn.pack(side="right", padx=(6, 0))

        self.theme_btn = ApplePillButton(
            self.top_bar,
            text=th["theme_toggle_icon"],
            command=self.toggle_theme,
            width=74,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.theme_btn.pack(side="right", padx=(6, 0))

        self.title_lbl = tk.Label(
            self.top_bar,
            text="文字提取",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.title_lbl.pack(side="left")

        make_window_draggable(self.dialog, self.top_bar, self.title_lbl)

        self.card_content = tk.Frame(self.main_frame, padx=1, pady=1)
        self.card_content.pack(fill="both", expand=True, pady=(0, 12))

        self.txt_content = tk.Text(
            self.card_content,
            font=("Microsoft YaHei UI", 10),
            wrap="word",
            relief="flat",
            padx=12,
            pady=10,
        )
        self.txt_content.pack(fill="both", expand=True)
        self.txt_content.insert(tk.END, self.extracted_text)

        self.btn_bar = tk.Frame(self.main_frame)
        self.btn_bar.pack(fill="x")

        self.status_lbl = tk.Label(self.btn_bar, text="正在极速识别...", font=("Microsoft YaHei UI", 8))
        self.status_lbl.pack(side="left")

        self.btn_save = ApplePillButton(
            self.btn_bar,
            text="存入 Obsidian",
            command=self.save_to_obsidian,
            width=120,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_save.pack(side="right", padx=(6, 0))

        self.btn_copy = ApplePillButton(
            self.btn_bar,
            text="复制全文",
            command=self.copy_text,
            width=86,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["text_primary"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_copy.pack(side="right", padx=4)

        self.btn_clear = ApplePillButton(
            self.btn_bar,
            text="清空",
            command=lambda: self.txt_content.delete("1.0", tk.END),
            width=58,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_clear.pack(side="right", padx=4)

        self.btn_precise = ApplePillButton(
            self.btn_bar,
            text="🎯 精校",
            command=self.run_precise_ocr,
            width=72,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_blue"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_precise.pack(side="right", padx=4)

    def apply_theme(self):
        th = self.theme
        self._applied_theme_name = th["name"]
        self.dialog.configure(bg=th["bg_root"])
        self.outer_frame.configure(bg=th["bg_outer_border"])
        self.main_frame.configure(bg=th["bg_root"])
        self.top_bar.configure(bg=th["bg_root"])

        self.close_btn.update_colors(
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self.title_lbl.configure(fg=th["text_primary"], bg=th["bg_root"])

        self.theme_btn.update_colors(
            th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"],
            th["btn_neutral_border"], text=th["theme_toggle_icon"],
        )

        self.card_content.configure(bg=th["input_border"])
        self.txt_content.configure(
            bg=th["bg_input"],
            fg=th["text_body"],
            insertbackground=th["accent_blue"],
        )

        self.btn_bar.configure(bg=th["bg_root"])
        self.status_lbl.configure(fg=th["text_muted"], bg=th["bg_root"])

        self.btn_precise.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["accent_blue"], th["btn_neutral_border"])
        self.btn_clear.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"], th["btn_neutral_border"])
        self.btn_copy.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["text_primary"], th["btn_neutral_border"])
        self.btn_save.update_colors(th["bg_root"], th["btn_pill_bg"], th["btn_pill_hover"], th["btn_pill_fg"])

    def toggle_theme(self):
        self.theme = ThemeManager.toggle_theme()
        self.apply_theme()

    def _async_ocr(self, req_id: int):
        img_snap = self.image
        if img_snap is None:
            return
        text = TranslationService.ocr_image_fast(img_snap)
        if self._closed or req_id != self._req_id:
            return
        self.extracted_text = text if text else "(未能识别到清晰文字，请尝试框选文字更密集的区域)"
        fast_snapshot = self.extracted_text

        def update_ui():
            self.txt_content.delete("1.0", tk.END)
            self.txt_content.insert(tk.END, self.extracted_text)
            char_count = len(self.extracted_text)
            if self.extracted_text and not self.extracted_text.startswith("("):
                set_clipboard_text(self.extracted_text)
                self.status_lbl.config(text=f"✓ 识别完成 ({char_count}字)，已自动复制", fg=self.theme["accent_green"])
                ToastManager.show(f"📝 已识别 {char_count} 字并自动复制", "success")
            else:
                self.status_lbl.config(text=f"识别完成，共 {char_count} 字", fg=self.theme["accent_green"])

        self._safe_ui(update_ui, req_id)

        if text and TranslationService.needs_latin_refinement(text):
            precise = TranslationService.ocr_image_precise(img_snap)
            if self._closed or req_id != self._req_id or not precise or precise == fast_snapshot:
                return

            def apply_refined():
                cur = self.txt_content.get("1.0", tk.END).strip()
                if cur == fast_snapshot.strip():
                    self.extracted_text = precise
                    self.txt_content.delete("1.0", tk.END)
                    self.txt_content.insert(tk.END, precise)
                    set_clipboard_text(precise)
                    self.status_lbl.config(
                        text=f"✓ GPU 精校完成 ({len(precise)}字)",
                        fg=self.theme["accent_green"],
                    )

            self._safe_ui(apply_refined, req_id)

    def run_precise_ocr(self):
        img_snap = self.image
        if img_snap is None:
            return
        req_id = self._req_id
        self.status_lbl.config(text="正在执行 GPU 高精度精校...", fg=self.theme["accent_blue"])

        def worker():
            precise = TranslationService.ocr_image_precise(img_snap)
            if self._closed or req_id != self._req_id:
                return

            def done():
                if precise:
                    self.extracted_text = precise
                    self.txt_content.delete("1.0", tk.END)
                    self.txt_content.insert(tk.END, precise)
                    set_clipboard_text(precise)
                    self.status_lbl.config(text=f"✓ GPU 精校完成 ({len(precise)}字)", fg=self.theme["accent_green"])
                    ToastManager.show("🎯 高精度精校完成并已复制", "success")
                else:
                    self.status_lbl.config(text="未提取到更多有效文字", fg=self.theme["accent_orange"])

            self._safe_ui(done, req_id)

        threading.Thread(target=worker, daemon=True).start()

    def copy_text(self):
        content = self.txt_content.get("1.0", tk.END).strip()
        if set_clipboard_text(content):
            self.status_lbl.config(text="✓ 已复制到剪贴板", fg=self.theme["accent_blue"])
        else:
            self.dialog.clipboard_clear()
            self.dialog.clipboard_append(content)
            self.status_lbl.config(text="✓ 已复制", fg=self.theme["accent_blue"])
        ToastManager.show("📋 已复制提取文字", "info")

    def save_to_obsidian(self):
        if self._is_saving:
            return
        self._is_saving = True
        self.btn_save.set_text("保存中...")
        self.btn_save.set_enabled(False)

        content = self.txt_content.get("1.0", tk.END).strip()
        img = self.image
        req_id = self._req_id

        def worker():
            try:
                self.writer.save_ocr_text(img, content)
                self._safe_ui(self._on_save_done, req_id)
            except Exception as e:
                self._safe_ui(lambda err=e: self._on_save_err(str(err)), req_id)

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_done(self):
        self.status_lbl.config(text="✓ 已存入 Obsidian", fg=self.theme["accent_green"])
        ToastManager.show("✓ 提取文字已存入 Obsidian 日记", "success")
        self.dialog.after(800, self._close)

    def _on_save_err(self, err_msg: str):
        self._is_saving = False
        self.btn_save.set_text("存入 Obsidian")
        self.btn_save.set_enabled(True)
        self.status_lbl.config(text=f"保存失败：{err_msg[:36]}", fg=self.theme["close_hover_bg"])


class ImageTranslationOverlayWindow:
    """方案 B：原位图片视觉翻译浮窗（默认原位汉化 -> 按住 Space 透视原图 -> 一键置顶贴图 / 一键切双语存库）"""
    _shared_instance = None

    LANG_MODES = [
        ("zh-CN", "→ 中文"),
        ("en", "→ 英文"),
        ("ja", "→ 日文"),
    ]

    @classmethod
    def prewarm(cls, parent, writer: ObsidianWriter):
        try:
            if cls._shared_instance and cls._shared_instance.dialog and cls._shared_instance.dialog.winfo_exists():
                return cls._shared_instance
        except Exception:
            pass
        inst = cls(parent, image=None, writer=writer, _reusable=True, _start_hidden=True)
        cls._shared_instance = inst
        return inst

    @classmethod
    def open_reusable(cls, parent, image: Image.Image, writer: ObsidianWriter, anchor_pos: tuple[int, int] = None):
        inst = cls._shared_instance
        try:
            if inst and inst.dialog and inst.dialog.winfo_exists():
                inst.reopen(image, writer, anchor_pos=anchor_pos)
                return inst
        except Exception:
            pass
        inst = cls(parent, image=image, writer=writer, _reusable=True, _start_hidden=False, anchor_pos=anchor_pos)
        cls._shared_instance = inst
        return inst

    @classmethod
    def destroy_shared(cls):
        inst = cls._shared_instance
        cls._shared_instance = None
        if inst is not None:
            inst._reusable = False
            inst._closed = True
            try:
                if inst.dialog and inst.dialog.winfo_exists():
                    inst.dialog.destroy()
            except Exception:
                pass

    def __init__(self, parent, image: Image.Image, writer: ObsidianWriter, _reusable: bool = False, _start_hidden: bool = False, anchor_pos: tuple[int, int] = None):
        self.parent = parent
        self.writer = writer
        self.theme = ThemeManager.load_theme()
        self._applied_theme_name = self.theme["name"]
        self._reusable = _reusable
        self._closed = False
        self._req_id = 0
        self._ui_queue = queue.Queue()
        self._poll_after_id = None
        self._lang_idx = 0
        self._showing_orig = False
        self._photo_tk = None
        self._anchor_pos = anchor_pos

        self.original_image = image.convert("RGB") if image is not None else None
        self.translated_image = None
        self.original_text = ""
        self.translated_text = ""

        self.dialog = tk.Toplevel(parent)
        self.dialog.title("OmniCapture 原位译图")
        self.dialog.attributes("-topmost", True)
        self.dialog.overrideredirect(True)

        self._build_ui()
        self.apply_theme()

        self.dialog.bind("<Escape>", lambda e: self._close())
        self.dialog.bind("<KeyPress-space>", self._on_space_press)
        self.dialog.bind("<KeyRelease-space>", self._on_space_release)

        if _start_hidden:
            self._closed = True
            self.dialog.withdraw()
        else:
            self._fit_and_position_window(self.original_image)
            self._display_current_image()
            self._start_active_session()

    def _build_ui(self):
        th = self.theme
        self.outer_frame = tk.Frame(self.dialog, padx=1, pady=1)
        self.outer_frame.pack(fill="both", expand=True)

        self.main_frame = tk.Frame(self.outer_frame, padx=10, pady=8)
        self.main_frame.pack(fill="both", expand=True)

        # 顶栏：状态提示 + 原图/译图 | 语种 | 📌 贴图 | 📝 双语/存库 | 📋 复制译图 | ✕
        self.top_bar = tk.Frame(self.main_frame)
        self.top_bar.pack(fill="x", pady=(0, 8))

        self.close_btn = AppleCloseButton(
            self.top_bar,
            command=self._close,
            size=26,
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self.close_btn.pack(side="right", padx=(6, 0))

        self.btn_copy = ApplePillButton(
            self.top_bar,
            text="📋 复制译图",
            command=self.copy_translated_image,
            width=92,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        self.btn_copy.pack(side="right", padx=(6, 0))

        self.btn_bilingual = ApplePillButton(
            self.top_bar,
            text="📝 双语/存库",
            command=self.open_bilingual,
            width=96,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.btn_bilingual.pack(side="right", padx=(5, 0))

        self.btn_pin = ApplePillButton(
            self.top_bar,
            text="📌 贴图",
            command=self.pin_translated,
            width=68,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_orange"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        self.btn_pin.pack(side="right", padx=(5, 0))

        self.lang_btn = ApplePillButton(
            self.top_bar,
            text=self.LANG_MODES[self._lang_idx][1],
            command=self.cycle_lang_mode,
            width=64,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_blue"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        self.lang_btn.pack(side="right", padx=(5, 0))

        self.peek_btn = ApplePillButton(
            self.top_bar,
            text="原图",
            command=self.toggle_peek,
            width=50,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.peek_btn.pack(side="right", padx=(5, 0))

        self.status_lbl = tk.Label(
            self.top_bar,
            text="⚡ 原位翻译中...",
            font=("Microsoft YaHei UI", 9, "bold"),
            anchor="w",
        )
        self.status_lbl.pack(side="left", padx=(4, 8))

        make_window_draggable(self.dialog, self.top_bar, self.status_lbl)

        self.img_card = tk.Frame(self.main_frame, padx=1, pady=1)
        self.img_card.pack(fill="both", expand=True)
        self.img_lbl = tk.Label(self.img_card, bd=0, highlightthickness=0)
        self.img_lbl.pack(fill="both", expand=True)

    def apply_theme(self):
        th = self.theme
        self._applied_theme_name = th["name"]
        self.dialog.configure(bg=th["bg_root"])
        self.outer_frame.configure(bg=th["bg_outer_border"])
        self.main_frame.configure(bg=th["bg_root"])
        self.top_bar.configure(bg=th["bg_root"])
        self.status_lbl.configure(fg=th["text_primary"], bg=th["bg_root"])
        self.img_card.configure(bg=th["input_border"])
        self.img_lbl.configure(bg=th["bg_input"])

        self.close_btn.update_colors(
            th["bg_root"], th["close_idle_bg"], th["close_idle_fg"],
            th["close_hover_bg"], th["close_hover_fg"], th["close_press_bg"],
        )
        self.btn_copy.update_colors(th["bg_root"], th["btn_pill_bg"], th["btn_pill_hover"], th["btn_pill_fg"])
        self.btn_bilingual.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"], th["btn_neutral_border"])
        self.btn_pin.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["accent_orange"], th["btn_neutral_border"])
        self.lang_btn.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["accent_blue"], th["btn_neutral_border"])
        self._sync_peek_btn_style()

    def _sync_peek_btn_style(self):
        th = self.theme
        if self._showing_orig:
            self.peek_btn.update_colors(th["bg_root"], th["accent_blue"], th["accent_blue_hover"], "#FFFFFF", th["accent_blue"], text="译图")
        else:
            self.peek_btn.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"], th["btn_neutral_border"], text="原图")

    def _fit_and_position_window(self, pil_img: Image.Image = None):
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        iw, ih = pil_img.size if pil_img is not None else (640, 360)

        max_w = max(560, int(sw * 0.85))
        max_h = max(320, int(sh * 0.82))
        scale = min(1.0, max_w / max(1, iw), (max_h - 64) / max(1, ih))
        disp_w = max(540, int(round(iw * scale)) + 24)
        disp_h = max(140, int(round(ih * scale)) + 60)

        if self._anchor_pos is not None:
            ax, ay = self._anchor_pos
            x = max(12, min(sw - disp_w - 12, ax - 10))
            y = max(12, min(sh - disp_h - 12, ay - 46))
        else:
            x = max(12, (sw - disp_w) // 2)
            y = max(12, (sh - disp_h) // 2 - 20)

        self.dialog.geometry(f"{disp_w}x{disp_h}+{x}+{y}")
        self.dialog.update_idletasks()
        apply_apple_window_corners(self.dialog, radius=16)

    def _display_current_image(self):
        target = self.original_image if (self._showing_orig or self.translated_image is None) else self.translated_image
        if target is None:
            return
        sw = self.dialog.winfo_screenwidth()
        sh = self.dialog.winfo_screenheight()
        iw, ih = target.size
        max_w = max(520, int(sw * 0.84))
        max_h = max(240, int(sh * 0.78))
        scale = min(1.0, max_w / max(1, iw), max_h / max(1, ih))
        shown = target.resize((max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))), Image.Resampling.LANCZOS) if scale < 0.999 else target
        self._photo_tk = ImageTk.PhotoImage(shown)
        self.img_lbl.configure(image=self._photo_tk)

    def reopen(self, image: Image.Image, writer: ObsidianWriter = None, anchor_pos: tuple[int, int] = None):
        if writer is not None:
            self.writer = writer
        while not self._ui_queue.empty():
            try:
                self._ui_queue.get_nowait()
            except Exception:
                break

        new_theme = ThemeManager.load_theme()
        if new_theme["name"] != self._applied_theme_name:
            self.theme = new_theme
            self.apply_theme()

        self.original_image = image.convert("RGB") if image is not None else None
        self.translated_image = None
        self.original_text = ""
        self.translated_text = ""
        self._showing_orig = False
        self._anchor_pos = anchor_pos
        self._sync_peek_btn_style()
        self.status_lbl.config(text="⚡ 正在识别排版并原位翻译...", fg=self.theme["accent_blue"])

        self._fit_and_position_window(self.original_image)
        self._display_current_image()
        self.dialog.deiconify()
        self._start_active_session()

    def _start_active_session(self):
        self._closed = False
        self._req_id += 1
        req_id = self._req_id
        self.dialog.lift()
        self.dialog.focus_force()
        if self._poll_after_id:
            try:
                self.dialog.after_cancel(self._poll_after_id)
            except Exception:
                pass
        self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
        threading.Thread(target=self._async_render, args=(req_id,), daemon=True).start()

    def _safe_ui(self, fn, req_id=None):
        if not self._closed and (req_id is None or req_id == self._req_id):
            self._ui_queue.put((req_id, fn))

    def _poll_ui_queue(self):
        self._poll_after_id = None
        if self._closed:
            return
        try:
            while not self._ui_queue.empty():
                rid, fn = self._ui_queue.get_nowait()
                if rid is None or rid == self._req_id:
                    fn()
        except Exception:
            pass
        if not self._closed:
            try:
                if self.dialog and self.dialog.winfo_exists():
                    self._poll_after_id = self.dialog.after(15, self._poll_ui_queue)
            except Exception:
                pass

    def _async_render(self, req_id: int):
        img_snap = self.original_image
        if img_snap is None:
            return
        lang = self.LANG_MODES[self._lang_idx][0]
        res = translate_image_in_place(img_snap, target_lang=lang, engine="gpu")
        if self._closed or req_id != self._req_id:
            return

        self.translated_image = res.get("translated_image") or img_snap
        self.original_text = res.get("original_text", "")
        self.translated_text = res.get("translated_text", "")
        cnt = int(res.get("block_count", 0))
        ms = float(res.get("elapsed_ms", 0.0))

        def _apply():
            self._display_current_image()
            if cnt > 0:
                self.status_lbl.config(
                    text=f"✓ 原位译图 ({cnt}块 · {ms:.0f}ms) · 按住 Space 看原图",
                    fg=self.theme["accent_green"],
                )
            else:
                self.status_lbl.config(text="未检测到可翻译文字", fg=self.theme["accent_orange"])

        self._safe_ui(_apply, req_id)

    def _on_space_press(self, event=None):
        if not self._showing_orig:
            self._showing_orig = True
            self._sync_peek_btn_style()
            self._display_current_image()
            self.status_lbl.config(text="👁 原图对比（松手恢复译图）", fg=self.theme["accent_blue"])

    def _on_space_release(self, event=None):
        if self._showing_orig:
            self._showing_orig = False
            self._sync_peek_btn_style()
            self._display_current_image()
            self.status_lbl.config(text="✓ 已切回原位译图 · 按住 Space 看原图", fg=self.theme["accent_green"])

    def toggle_peek(self):
        self._showing_orig = not self._showing_orig
        self._sync_peek_btn_style()
        self._display_current_image()

    def cycle_lang_mode(self):
        self._lang_idx = (self._lang_idx + 1) % len(self.LANG_MODES)
        self.lang_btn.set_text(self.LANG_MODES[self._lang_idx][1])
        self._showing_orig = False
        self._sync_peek_btn_style()
        self.status_lbl.config(text="⚡ 切换语种，正在重新渲染...", fg=self.theme["accent_blue"])
        self._start_active_session()

    def copy_translated_image(self):
        img = self.translated_image or self.original_image
        if img is None:
            return
        try:
            output = io.BytesIO()
            img.convert("RGB").save(output, "BMP")
            data = output.getvalue()[14:]
            output.close()
            set_clipboard_dib(data)
            ToastManager.show("📋 原位译图已复制到剪贴板", "success")
            self._close()
        except Exception as e:
            ToastManager.show(f"⚠ 复制失败: {str(e)[:24]}", "error")

    def pin_translated(self):
        img = self.translated_image or self.original_image
        if img is None:
            return
        try:
            px = self.dialog.winfo_x()
            py = self.dialog.winfo_y() + 42
        except Exception:
            px, py = 120, 120
        writer = self.writer
        parent = self.parent
        self._close()
        pin = PinImageWindow(parent, img, writer=writer, x=px, y=py)
        ToastManager.show("📌 已将译图钉在屏幕（滚轮缩放 / Esc 关闭）", "info")
        return pin

    def open_bilingual(self):
        orig = self.original_text
        tr = self.translated_text
        img = self.original_image
        writer = self.writer
        parent = self.parent
        self._close()
        if orig and tr:
            return TranslationDialog.open_bilingual_reusable(parent, orig, tr, writer, image=img)
        if img is not None:
            return TranslationDialog.open_reusable(parent, img, writer)
        return None

    def _close(self):
        self._closed = True
        self._req_id += 1
        if self._poll_after_id:
            try:
                self.dialog.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        if self._reusable:
            try:
                if self.dialog and self.dialog.winfo_exists():
                    self.dialog.withdraw()
            except Exception:
                pass
            self.original_image = None
            self.translated_image = None
            self._photo_tk = None
        else:
            try:
                self.dialog.destroy()
            except Exception:
                pass


class ScreenCaptureTool:
    PALETTE_COLORS = ["#EF4444", "#3B82F6", "#F59E0B", "#22C55E"]

    def __init__(self, root=None, on_finish_callback=None, writer=None):
        self.root = root
        self.on_finish_callback = on_finish_callback
        self.writer = writer or ObsidianWriter()
        self._window = None
        self._built = False
        self._active = False
        self.canvas = None
        self.toolbar_frame = None
        self.toolbar_window_id = None
        self._toolbar_theme_name = None
        self.exit_pill_frame = None
        self.exit_win_id = None
        self.bg_image_id = None
        self.crop_box = None
        self.drawing_layers = []
        self._mosaic_refs = []
        self._is_drawing = False
        self._drag_mode = None
        self._orig_crop_box = None
        self._drag_ref_x = 0
        self._drag_ref_y = 0
        self.current_color = self.PALETTE_COLORS[0]
        self._step_counter = 1
        self._text_entry = None
        self._text_entry_win_id = None
        self.full_screenshot = None
        self.full_tk = None
        self.cropped_img = None
        self.screen_w = 0
        self.screen_h = 0
        self._vscreen_left = 0
        self._vscreen_top = 0
        self.mag_frame = None
        self.mag_canvas = None
        self.mag_lbl = None
        self.mag_win_id = None
        self._mag_last_ts = 0.0
        self._mag_photo = None
        self._mag_hex = "#000000"
        self._mag_visible = False
        self._last_click_info = None
        self._move_drag_started = False

    @property
    def window(self):
        try:
            if self._active and self._window and self._window.winfo_exists():
                return self._window
        except Exception:
            pass
        return None

    @window.setter
    def window(self, val):
        if val is None:
            self._active = False
        else:
            self._window = val

    def _grab_screen(self) -> Image.Image | None:
        try:
            import mss
            with mss.MSS() as sct:
                # monitors[0] 为覆盖全显示器的虚拟桌面；单屏与 monitors[1] 等价
                monitor = sct.monitors[0]
                self._vscreen_left = int(monitor.get("left", 0))
                self._vscreen_top = int(monitor.get("top", 0))
                raw = sct.grab(monitor)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            pass

        try:
            self._vscreen_left = 0
            self._vscreen_top = 0
            return ImageGrab.grab()
        except Exception as e:
            print(f"[ScreenCapture] 截图捕获失败: {e}")
            return None

    def prewarm(self):
        if self._built and self._window and self._window.winfo_exists():
            return
        sw = self.root.winfo_screenwidth() if self.root else 1920
        sh = self.root.winfo_screenheight() if self.root else 1080
        self._ensure_built(sw, sh)
        try:
            self._window.withdraw()
            self._active = False
        except Exception:
            pass

    def _ensure_built(self, sw: int, sh: int):
        vx = getattr(self, "_vscreen_left", 0)
        vy = getattr(self, "_vscreen_top", 0)
        try:
            if self._built and self._window and self._window.winfo_exists():
                self._window.geometry(f"{sw}x{sh}+{vx}+{vy}")
                if (sw, sh) != (self.screen_w, self.screen_h):
                    self.screen_w, self.screen_h = sw, sh
                    self.canvas.configure(width=sw, height=sh)
                    if self.exit_win_id is not None:
                        self.canvas.coords(self.exit_win_id, sw - 18, 16)
                return
        except Exception:
            pass

        self.screen_w, self.screen_h = sw, sh
        self._window = tk.Toplevel(self.root) if self.root else tk.Tk()
        self._window.title("OmniCapture 屏幕截图")
        self._window.overrideredirect(True)
        self._window.geometry(f"{sw}x{sh}+{vx}+{vy}")
        self._window.attributes("-topmost", True)
        self._window.config(cursor="cross")

        self.canvas = tk.Canvas(self._window, width=sw, height=sh, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)

        self.bg_image_id = self.canvas.create_image(0, 0, anchor="nw")
        self.shade_top = self.canvas.create_rectangle(0, 0, sw, sh, fill="#000000", stipple="gray50", outline="")
        self.shade_bottom = self.canvas.create_rectangle(0, 0, 0, 0, fill="#000000", stipple="gray50", outline="")
        self.shade_left = self.canvas.create_rectangle(0, 0, 0, 0, fill="#000000", stipple="gray50", outline="")
        self.shade_right = self.canvas.create_rectangle(0, 0, 0, 0, fill="#000000", stipple="gray50", outline="")

        self.sel_border = self.canvas.create_rectangle(0, 0, 0, 0, outline="#3B82F6", width=2, state="hidden")
        self.size_bg = self.canvas.create_rectangle(0, 0, 0, 0, fill="#141519", outline="#2A2D38", state="hidden")
        self.size_lbl = self.canvas.create_text(0, 0, text="", fill="#FFFFFF", font=("Microsoft YaHei UI", 10, "bold"), state="hidden")

        self.handles = {}
        for hname in ("nw", "n", "ne", "e", "se", "s", "sw", "w"):
            self.handles[hname] = self.canvas.create_rectangle(
                0, 0, 0, 0, fill="#FFFFFF", outline="#3B82F6", width=1, state="hidden"
            )

        self._build_magnifier()
        self._create_fullscreen_exit_button()
        self._build_reusable_toolbar()

        self.canvas.bind("<Motion>", self.on_mouse_move)
        self.canvas.bind("<ButtonPress-1>", self.on_mouse_down)
        self.canvas.bind("<B1-Motion>", self.on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_mouse_up)
        self.canvas.bind("<Double-Button-1>", self.on_double_click)
        self.canvas.bind("<Button-3>", lambda e: self.close())
        self._window.bind("<Escape>", self._on_escape_key)
        self._window.bind("<Control-z>", lambda e: self.undo())
        self._window.bind("<Return>", self._on_return_key)
        self._window.bind("<Control-s>", lambda e: self.save_to_obsidian())
        self._window.bind("<KeyPress-p>", self._on_pin_shortcut)
        self._window.bind("<KeyPress-P>", self._on_pin_shortcut)
        self._window.bind("<KeyPress-c>", self._on_copy_color_shortcut)
        self._window.bind("<KeyPress-C>", self._on_copy_color_shortcut)

        self._built = True

    def start(self, test_image: Image.Image = None):
        if self._active and self._window and self._window.winfo_exists():
            self.close()

        if test_image is not None:
            self._vscreen_left = 0
            self._vscreen_top = 0
            self.full_screenshot = test_image
        else:
            self.full_screenshot = self._grab_screen()
        if self.full_screenshot is None:
            ToastManager.show("当前会话无法捕获屏幕图像", "warning")
            return

        sw, sh = self.full_screenshot.size
        self._ensure_built(sw, sh)

        self.full_tk = ImageTk.PhotoImage(self.full_screenshot)
        self.canvas.itemconfigure(self.bg_image_id, image=self.full_tk)

        self._reset_overlay_state()

        self._active = True
        self._window.deiconify()
        self._window.lift()
        self._window.focus_force()
        self.canvas.focus_set()

    def _reset_overlay_state(self):
        self.canvas.delete("annotation")
        self.canvas.delete("preview")
        self._cancel_text_entry()
        self.start_x = None
        self.start_y = None
        self.crop_box = None
        self.cropped_img = None
        self.current_tool = None
        self.drawing_layers.clear()
        self._mosaic_refs.clear()
        self.current_pen_points = []
        self.last_pen_point = None
        self._is_drawing = False
        self._drag_mode = None
        self._move_drag_started = False
        self._last_click_info = None
        self._step_counter = 1
        self.select_color(self.PALETTE_COLORS[0])

        self.canvas.coords(self.shade_top, 0, 0, self.screen_w, self.screen_h)
        self.canvas.coords(self.shade_bottom, 0, 0, 0, 0)
        self.canvas.coords(self.shade_left, 0, 0, 0, 0)
        self.canvas.coords(self.shade_right, 0, 0, 0, 0)
        self.canvas.itemconfigure(self.sel_border, state="hidden")
        self.canvas.itemconfigure(self.size_bg, state="hidden")
        self.canvas.itemconfigure(self.size_lbl, state="hidden")
        for hid in self.handles.values():
            self.canvas.itemconfigure(hid, state="hidden")

        if self.toolbar_window_id is not None:
            self.canvas.itemconfigure(self.toolbar_window_id, state="hidden")

        th = ThemeManager.load_theme()
        for btn in self.tool_btns.values():
            btn.configure(bg=th["bg_root"], fg=th["text_body"])

    def _on_escape_key(self, event=None):
        if self._text_entry is not None:
            self._cancel_text_entry()
            return "break"
        self.close()

    def _on_return_key(self, event=None):
        if self._text_entry is not None:
            self._commit_text_entry()
            return "break"
        self.copy_to_clipboard_and_close()

    def _build_magnifier(self):
        """Snipaste 级 4× 像素放大镜与 HEX 取色悬浮盒"""
        self.mag_frame = tk.Frame(
            self.canvas,
            bg="#141519",
            padx=4,
            pady=4,
            highlightthickness=1,
            highlightbackground="#2A2D38",
        )
        self.mag_canvas = tk.Canvas(
            self.mag_frame,
            width=96,
            height=96,
            bg="#0F1014",
            highlightthickness=1,
            highlightbackground="#262934",
        )
        self.mag_canvas.pack()
        self._mag_img_item = self.mag_canvas.create_image(0, 0, anchor="nw")
        # 中心蓝十字瞄准线
        self.mag_canvas.create_line(48, 0, 48, 96, fill="#3B82F6", width=1, tags="cross")
        self.mag_canvas.create_line(0, 48, 96, 48, fill="#3B82F6", width=1, tags="cross")
        self.mag_canvas.create_rectangle(45, 45, 51, 51, outline="#FFFFFF", width=1, tags="cross")

        self.mag_lbl = tk.Label(
            self.mag_frame,
            text="#000000  [C复制]",
            font=("Consolas", 8, "bold"),
            fg="#E2E4EC",
            bg="#141519",
            pady=2,
        )
        self.mag_lbl.pack(fill="x")
        self.mag_win_id = self.canvas.create_window(0, 0, anchor="nw", window=self.mag_frame, state="hidden")

    def _hide_magnifier(self):
        self._mag_visible = False
        if self.canvas and self.mag_win_id is not None:
            try:
                self.canvas.itemconfigure(self.mag_win_id, state="hidden")
            except Exception:
                pass

    def _update_magnifier(self, x: int, y: int, force: bool = False):
        if not self.full_screenshot or not self.canvas or self.mag_win_id is None:
            return
        now = time.monotonic()
        if not force and (now - self._mag_last_ts) < 0.02:
            return
        self._mag_last_ts = now

        img_w, img_h = self.full_screenshot.size
        px = max(0, min(img_w - 1, int(x)))
        py = max(0, min(img_h - 1, int(y)))
        try:
            rgb = self.full_screenshot.getpixel((px, py))[:3]
            self._mag_hex = f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"
        except Exception:
            self._mag_hex = "#000000"

        # 从全屏原图裁取 24x24 邻域放大 4 倍至 96x96
        half = 12
        sx1, sy1 = px - half, py - half
        sx2, sy2 = px + half, py + half
        cx1, cy1 = max(0, sx1), max(0, sy1)
        cx2, cy2 = min(img_w, sx2), min(img_h, sy2)
        patch = Image.new("RGB", (24, 24), (15, 16, 20))
        if cx2 > cx1 and cy2 > cy1:
            sub = self.full_screenshot.crop((cx1, cy1, cx2, cy2))
            patch.paste(sub, (cx1 - sx1, cy1 - sy1))
        zoomed = patch.resize((96, 96), Image.Resampling.NEAREST)
        self._mag_photo = ImageTk.PhotoImage(zoomed)
        self.mag_canvas.itemconfigure(self._mag_img_item, image=self._mag_photo)
        self.mag_canvas.tag_raise("cross")
        self.mag_lbl.configure(text=f"({px},{py}) {self._mag_hex} [C]")

        mx = x + 22
        my = y + 24
        if mx + 120 > self.screen_w:
            mx = max(8, x - 126)
        if my + 136 > self.screen_h:
            my = max(8, y - 140)
        self.canvas.coords(self.mag_win_id, mx, my)
        self.canvas.itemconfigure(self.mag_win_id, state="normal")
        self.mag_frame.lift()
        self._mag_visible = True

    def on_mouse_move(self, event):
        if self._active and self.crop_box is None and self.full_screenshot is not None:
            self._update_magnifier(event.x, event.y)

    def _on_copy_color_shortcut(self, event=None):
        if self._text_entry is not None:
            return None
        if self._active and self._mag_hex:
            set_clipboard_text(self._mag_hex)
            ToastManager.show(f"🎨 已复制色值 {self._mag_hex}", "info")
            return "break"
        return None

    def _on_pin_shortcut(self, event=None):
        if self._text_entry is not None:
            return None
        if self.crop_box:
            self.pin_to_screen()

    def _create_fullscreen_exit_button(self):
        self.exit_pill_frame = tk.Frame(
            self.canvas,
            bg="#141519",
            padx=2,
            pady=2,
            highlightthickness=1,
            highlightbackground="#2A2D38",
            cursor="hand2",
        )
        self.exit_pill_btn = tk.Label(
            self.exit_pill_frame,
            text="✕ 退出 [Esc]",
            font=("Microsoft YaHei UI", 10, "bold"),
            fg="#F4F5F8",
            bg="#141519",
            padx=12,
            pady=6,
            cursor="hand2",
        )
        self.exit_pill_btn.pack()
        for w in (self.exit_pill_frame, self.exit_pill_btn):
            w.bind("<Enter>", lambda e: (self.exit_pill_frame.configure(bg="#EF4444"), self.exit_pill_btn.configure(bg="#EF4444", fg="#FFFFFF")))
            w.bind("<Leave>", lambda e: (self.exit_pill_frame.configure(bg="#141519"), self.exit_pill_btn.configure(bg="#141519", fg="#F4F5F8")))
            w.bind("<Button-1>", lambda e: (self.close(), "break")[1])

        self.exit_win_id = self.canvas.create_window(
            self.screen_w - 18,
            16,
            anchor="ne",
            window=self.exit_pill_frame,
        )

    def _build_reusable_toolbar(self):
        """上下两行紧凑悬浮 Dock：上行标注+色板，下行核心导出+关闭（宽 ~450px 方便查看与点击）"""
        th = ThemeManager.load_theme()
        self._toolbar_theme_name = th["name"]

        self.toolbar_frame = tk.Frame(
            self.canvas,
            bg=th["bg_root"],
            padx=14,
            pady=9,
            highlightthickness=1,
            highlightbackground=th["bg_outer_border"],
            cursor="arrow",
        )

        # 上行：标注工具 + 4色板 + 撤销
        self.tb_row1 = tk.Frame(self.toolbar_frame, bg=th["bg_root"])
        self.tb_row1.pack(fill="x", pady=(0, 7))

        tools = [
            ("▢ 矩形", "rect"),
            ("↗ 箭头", "arrow"),
            ("✎ 画笔", "pen"),
            ("① 序号", "step"),
            ("T 文字", "text"),
            ("▤ 马赛克", "mosaic"),
        ]

        self.tool_btns = {}
        for text, tool_id in tools:
            btn = tk.Label(
                self.tb_row1,
                text=text,
                font=("Microsoft YaHei UI", 10, "bold"),
                fg=th["text_body"],
                bg=th["bg_root"],
                padx=8,
                pady=4,
                cursor="hand2",
            )
            btn.pack(side="left", padx=2)
            btn.bind("<Button-1>", lambda e, tid=tool_id: self.select_tool(tid))
            self.tool_btns[tool_id] = btn

        self._tb_seps = []
        s1 = tk.Label(self.tb_row1, text="|", font=("Microsoft YaHei UI", 10), fg=th["bg_outer_border"], bg=th["bg_root"])
        s1.pack(side="left", padx=6)
        self._tb_seps.append(s1)

        self.color_swatches = {}
        for col in self.PALETTE_COLORS:
            sw = tk.Canvas(self.tb_row1, width=24, height=24, bg=th["bg_root"], highlightthickness=0, cursor="hand2")
            sw.create_oval(5, 5, 19, 19, fill=col, outline=col)
            if col == self.current_color:
                sw.create_oval(2, 2, 22, 22, outline="#FFFFFF", width=2, tags="ring")
            sw.pack(side="left", padx=2)
            sw.bind("<Button-1>", lambda e, c=col: self.select_color(c))
            self.color_swatches[col] = sw

        self._tb_undo_btn = tk.Label(
            self.tb_row1,
            text="↶ 撤销",
            font=("Microsoft YaHei UI", 10, "bold"),
            fg=th["text_secondary"],
            bg=th["bg_root"],
            padx=8,
            pady=4,
            cursor="hand2",
        )
        self._tb_undo_btn.pack(side="right", padx=(6, 0))
        self._tb_undo_btn.bind("<Button-1>", lambda e: self.undo())

        # 中间 1px 极细发丝分割线
        self.tb_sep_h = tk.Frame(self.toolbar_frame, bg=th["divider"], height=1)
        self.tb_sep_h.pack(fill="x", pady=(0, 7))

        # 下行：贴图 / 识字 / 翻译 | 复制 / 存入 Obsidian / ✕
        self.tb_row2 = tk.Frame(self.toolbar_frame, bg=th["bg_root"])
        self.tb_row2.pack(fill="x")

        self._tb_pin_btn = ApplePillButton(
            self.tb_row2,
            text="📌 贴图",
            command=self.pin_to_screen,
            width=86,
            height=34,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_orange"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self._tb_pin_btn.pack(side="left", padx=(0, 6))

        self._tb_ocr_btn = ApplePillButton(
            self.tb_row2,
            text="识字",
            command=self.trigger_ocr_extraction,
            width=72,
            height=34,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["text_primary"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self._tb_ocr_btn.pack(side="left", padx=(0, 6))

        self._tb_trans_btn = ApplePillButton(
            self.tb_row2,
            text="翻译",
            command=self.trigger_translation,
            width=72,
            height=34,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["text_primary"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self._tb_trans_btn.pack(side="left", padx=(0, 6))

        s2 = tk.Label(self.tb_row2, text="|", font=("Microsoft YaHei UI", 10), fg=th["bg_outer_border"], bg=th["bg_root"])
        s2.pack(side="left", padx=6)
        self._tb_seps.append(s2)

        self._tb_close_btn = AppleCloseButton(
            self.tb_row2,
            command=self.close,
            size=30,
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self._tb_close_btn.pack(side="right", padx=(8, 0))

        self._tb_save_btn = ApplePillButton(
            self.tb_row2,
            text="存入 Obsidian",
            command=self.save_to_obsidian,
            width=136,
            height=34,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self._tb_save_btn.pack(side="right", padx=(6, 0))

        self._tb_copy_btn = ApplePillButton(
            self.tb_row2,
            text="复制",
            command=self.copy_to_clipboard_and_close,
            width=72,
            height=34,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["text_primary"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self._tb_copy_btn.pack(side="right", padx=(0, 4))

        self.toolbar_window_id = self.canvas.create_window(0, 0, anchor="nw", window=self.toolbar_frame, state="hidden")
        self.toolbar_frame.update_idletasks()

    def _sync_toolbar_theme(self):
        th = ThemeManager.load_theme()
        if self._toolbar_theme_name == th["name"]:
            return
        self._toolbar_theme_name = th["name"]
        self.toolbar_frame.configure(bg=th["bg_root"], highlightbackground=th["bg_outer_border"])
        self.tb_row1.configure(bg=th["bg_root"])
        self.tb_row2.configure(bg=th["bg_root"])
        self.tb_sep_h.configure(bg=th["divider"])
        for sw in self.color_swatches.values():
            sw.configure(bg=th["bg_root"])
        for sep in self._tb_seps:
            sep.configure(fg=th["bg_outer_border"], bg=th["bg_root"])
        for tid, btn in self.tool_btns.items():
            if tid == self.current_tool:
                btn.configure(bg=th["accent_blue"], fg="#FFFFFF")
            else:
                btn.configure(bg=th["bg_root"], fg=th["text_body"])
        self._tb_undo_btn.configure(bg=th["bg_root"], fg=th["text_secondary"])
        self._tb_pin_btn.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["accent_orange"], th["btn_neutral_border"])
        self._tb_ocr_btn.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["text_primary"], th["btn_neutral_border"])
        self._tb_trans_btn.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["text_primary"], th["btn_neutral_border"])
        self._tb_copy_btn.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["text_primary"], th["btn_neutral_border"])
        self._tb_save_btn.update_colors(th["bg_root"], th["btn_pill_bg"], th["btn_pill_hover"], th["btn_pill_fg"])
        self._tb_close_btn.update_colors(
            th["bg_root"], th["close_idle_bg"], th["close_idle_fg"],
            th["close_hover_bg"], th["close_hover_fg"], th["close_press_bg"],
        )

    def _hit_test_handle(self, x: int, y: int) -> str | None:
        if not self.crop_box:
            return None
        x1, y1, x2, y2 = self.crop_box
        mx, my = (x1 + x2) // 2, (y1 + y2) // 2
        tol = 8
        pts = {
            "nw": (x1, y1), "n": (mx, y1), "ne": (x2, y1), "e": (x2, my),
            "se": (x2, y2), "s": (mx, y2), "sw": (x1, y2), "w": (x1, my),
        }
        for name, (hx, hy) in pts.items():
            if abs(x - hx) <= tol and abs(y - hy) <= tol:
                return name
        return None

    def _update_handles_coords(self, x1: int, y1: int, x2: int, y2: int, show: bool = True):
        mx, my = (x1 + x2) // 2, (y1 + y2) // 2
        pts = {
            "nw": (x1, y1), "n": (mx, y1), "ne": (x2, y1), "e": (x2, my),
            "se": (x2, y2), "s": (mx, y2), "sw": (x1, y2), "w": (x1, my),
        }
        r = 4
        for name, (hx, hy) in pts.items():
            hid = self.handles[name]
            self.canvas.itemconfigure(hid, state="normal" if show else "hidden")
            if show:
                self.canvas.coords(hid, hx - r, hy - r, hx + r, hy + r)
                self.canvas.tag_raise(hid)

    def _commit_text_entry(self, event=None):
        if self._text_entry is None:
            return "break"
        txt = self._text_entry.get().strip()
        px, py = self._text_entry_pos
        self._cancel_text_entry()
        if txt:
            col = self.current_color
            self.canvas.create_text(
                px, py, anchor="nw", text=txt, fill=col,
                font=("Microsoft YaHei UI", 13, "bold"), tags="annotation",
            )
            self.drawing_layers.append(("text", px, py, txt, col))
        if self.canvas:
            self.canvas.focus_set()
        return "break"

    def _open_text_entry(self, x: int, y: int):
        self._cancel_text_entry()
        self._text_entry = tk.Entry(
            self.canvas,
            font=("Microsoft YaHei UI", 12, "bold"),
            fg=self.current_color,
            bg="#141519",
            insertbackground="#FFFFFF",
            relief="solid",
            bd=1,
            width=22,
        )
        self._text_entry_pos = (x, y)
        self._text_entry_win_id = self.canvas.create_window(x, y, anchor="nw", window=self._text_entry)
        self._text_entry.update_idletasks()
        self._text_entry.focus_set()

        def cancel(e=None):
            self._cancel_text_entry()
            if self.canvas:
                self.canvas.focus_set()
            return "break"

        self._text_entry.bind("<Return>", self._commit_text_entry)
        self._text_entry.bind("<Escape>", cancel)

    def _cancel_text_entry(self):
        if self._text_entry_win_id is not None and self.canvas:
            try:
                self.canvas.delete(self._text_entry_win_id)
            except Exception:
                pass
        if self._text_entry is not None:
            try:
                self._text_entry.destroy()
            except Exception:
                pass
        self._text_entry = None
        self._text_entry_win_id = None

    def on_mouse_down(self, event):
        if not self._active:
            return
        x, y = event.x, event.y
        if self.crop_box is None:
            self.start_x = x
            self.start_y = y
            self._is_drawing = False
            self._drag_mode = None
            self._last_click_info = None
            return

        x1, y1, x2, y2 = self.crop_box
        inside_crop = (x1 <= x <= x2 and y1 <= y <= y2)

        # 高分屏容差双击完成截图（≤420ms 且 ≤12px 移动，任意工具模式下均有效，文本输入中除外）
        if inside_crop and self._text_entry is None and self._last_click_info is not None:
            last_ts, last_x, last_y, added_step = self._last_click_info
            if (time.monotonic() - last_ts) <= 0.42 and abs(x - last_x) <= 12 and abs(y - last_y) <= 12:
                self._last_click_info = None
                self._is_drawing = False
                self._drag_mode = None
                if added_step:
                    self.undo()
                self.copy_to_clipboard_and_close()
                return

        if inside_crop and self._text_entry is None and self.current_tool != "text":
            self._last_click_info = (time.monotonic(), x, y, self.current_tool == "step")
        else:
            self._last_click_info = None

        if self.current_tool is None:
            hit = self._hit_test_handle(x, y)
            if hit:
                self._drag_mode = hit
                self._move_drag_started = True
                self._orig_crop_box = (x1, y1, x2, y2)
                self._drag_ref_x = x
                self._drag_ref_y = y
                self._last_click_info = None
                return
            if inside_crop:
                self._drag_mode = "move"
                self._move_drag_started = False
                self._orig_crop_box = (x1, y1, x2, y2)
                self._drag_ref_x = x
                self._drag_ref_y = y
                return

        if self.current_tool and inside_crop:
            if self.current_tool == "step":
                col = self.current_color
                num = self._step_counter
                self._step_counter += 1
                self._draw_step_badge(x, y, num, col)
                self.drawing_layers.append(("step", x, y, num, col))
                self._is_drawing = False
                return
            if self.current_tool == "text":
                self._open_text_entry(x, y)
                self._is_drawing = False
                return

            self._is_drawing = True
            self.draw_start_x = x
            self.draw_start_y = y
            self.last_pen_point = (x, y)
            if self.current_tool == "pen":
                self.current_pen_points = [(x, y)]
        else:
            self._is_drawing = False

    def _draw_step_badge(self, cx: int, cy: int, num: int, color: str):
        r = 12
        self.canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill=color, outline="#FFFFFF", width=2, tags="annotation",
        )
        self.canvas.create_text(
            cx, cy, text=str(num), fill="#FFFFFF",
            font=("Microsoft YaHei UI", 10, "bold"), tags="annotation",
        )

    def on_mouse_drag(self, event):
        if not self._active:
            return
        x = max(0, min(self.screen_w, event.x))
        y = max(0, min(self.screen_h, event.y))
        if self.crop_box is None and self.start_x is not None:
            self.redraw_selection(self.start_x, self.start_y, x, y)
        elif self._drag_mode and self._orig_crop_box:
            ox1, oy1, ox2, oy2 = self._orig_crop_box
            dx = x - self._drag_ref_x
            dy = y - self._drag_ref_y
            if self._drag_mode == "move" and not self._move_drag_started:
                if abs(dx) <= 4 and abs(dy) <= 4:
                    return
                self._move_drag_started = True
            self._last_click_info = None
            nx1, ny1, nx2, ny2 = ox1, oy1, ox2, oy2

            if self._drag_mode == "move":
                bw, bh = ox2 - ox1, oy2 - oy1
                nx1 = max(0, min(self.screen_w - bw, ox1 + dx))
                ny1 = max(0, min(self.screen_h - bh, oy1 + dy))
                nx2, ny2 = nx1 + bw, ny1 + bh
            else:
                if "w" in self._drag_mode:
                    nx1 = min(ox2 - 24, max(0, ox1 + dx))
                if "e" in self._drag_mode:
                    nx2 = max(ox1 + 24, min(self.screen_w, ox2 + dx))
                if "n" in self._drag_mode:
                    ny1 = min(oy2 - 24, max(0, oy1 + dy))
                if "s" in self._drag_mode:
                    ny2 = max(oy1 + 24, min(self.screen_h, oy2 + dy))

            self.crop_box = (nx1, ny1, nx2, ny2)
            self.redraw_selection(nx1, ny1, nx2, ny2)
            self._update_handles_coords(nx1, ny1, nx2, ny2, show=True)
            self._reposition_toolbar(nx1, ny1, nx2, ny2)
        elif self._is_drawing and self.current_tool and self.crop_box:
            if abs(x - self.draw_start_x) > 4 or abs(y - self.draw_start_y) > 4:
                self._last_click_info = None
            col = self.current_color
            if self.current_tool == "rect":
                self.preview_rect(self.draw_start_x, self.draw_start_y, x, y, col)
            elif self.current_tool == "arrow":
                self.preview_arrow(self.draw_start_x, self.draw_start_y, x, y, col)
            elif self.current_tool == "mosaic":
                self.preview_mosaic(self.draw_start_x, self.draw_start_y, x, y)
            elif self.current_tool == "pen" and self.last_pen_point:
                self.canvas.create_line(
                    self.last_pen_point[0], self.last_pen_point[1], x, y,
                    fill=col, width=3, tags="annotation",
                )
                self.current_pen_points.append((x, y))
                self.last_pen_point = (x, y)

    def on_mouse_up(self, event):
        if not self._active:
            return
        x = max(0, min(self.screen_w, event.x))
        y = max(0, min(self.screen_h, event.y))
        if self.crop_box is None and self.start_x is not None:
            x1, x2 = min(self.start_x, x), max(self.start_x, x)
            y1, y2 = min(self.start_y, y), max(self.start_y, y)
            if x2 - x1 > 20 and y2 - y1 > 20:
                self.crop_box = (x1, y1, x2, y2)
                self.cropped_img = self.full_screenshot.crop(self.crop_box).copy()
                self._update_handles_coords(x1, y1, x2, y2, show=True)
                self.show_toolbar(x1, y1, x2, y2)
            else:
                self.close()
        elif self._drag_mode:
            moved = (self._drag_mode != "move" or self._move_drag_started)
            self._drag_mode = None
            self._move_drag_started = False
            if moved and self.crop_box:
                x1, y1, x2, y2 = self.crop_box
                self.cropped_img = self.full_screenshot.crop(self.crop_box).copy()
                self._reposition_toolbar(x1, y1, x2, y2)
        elif self._is_drawing and self.current_tool and self.crop_box:
            self.canvas.delete("preview")
            col = self.current_color
            has_span = abs(x - self.draw_start_x) > 4 or abs(y - self.draw_start_y) > 4
            if has_span:
                if self.current_tool == "rect":
                    self.canvas.create_rectangle(self.draw_start_x, self.draw_start_y, x, y, outline=col, width=3, tags="annotation")
                    self.drawing_layers.append(("rect", self.draw_start_x, self.draw_start_y, x, y, col))
                elif self.current_tool == "arrow":
                    self.canvas.create_line(
                        self.draw_start_x, self.draw_start_y, x, y,
                        fill=col, width=3, arrow=tk.LAST, arrowshape=(12, 15, 6), tags="annotation",
                    )
                    self.drawing_layers.append(("arrow", self.draw_start_x, self.draw_start_y, x, y, col))
                elif self.current_tool == "pen":
                    if len(self.current_pen_points) > 1:
                        self.drawing_layers.append(("pen", list(self.current_pen_points), col))
                elif self.current_tool == "mosaic":
                    self.apply_mosaic(self.draw_start_x, self.draw_start_y, x, y)
            self._is_drawing = False

    def on_double_click(self, event):
        if not self._active or self._text_entry is not None:
            return
        x, y = event.x, event.y
        if self.crop_box:
            x1, y1, x2, y2 = self.crop_box
            if x1 <= x <= x2 and y1 <= y <= y2:
                if self._last_click_info is not None:
                    _, lx, ly, added_step = self._last_click_info
                    if added_step and abs(x - lx) <= 12 and abs(y - ly) <= 12:
                        self.undo()
                self._last_click_info = None
                self._is_drawing = False
                self._drag_mode = None
                self.copy_to_clipboard_and_close()

    def redraw_selection(self, x1, y1, x2, y2):
        rx1, rx2 = max(0, min(x1, x2)), min(self.screen_w, max(x1, x2))
        ry1, ry2 = max(0, min(y1, y2)), min(self.screen_h, max(y1, y2))

        self.canvas.coords(self.shade_top, 0, 0, self.screen_w, ry1)
        self.canvas.coords(self.shade_bottom, 0, ry2, self.screen_w, self.screen_h)
        self.canvas.coords(self.shade_left, 0, ry1, rx1, ry2)
        self.canvas.coords(self.shade_right, rx2, ry1, self.screen_w, ry2)

        self.canvas.itemconfigure(self.sel_border, state="normal")
        self.canvas.coords(self.sel_border, rx1, ry1, rx2, ry2)

        w = rx2 - rx1
        h = ry2 - ry1
        label_y = ry1 - 18 if ry1 >= 34 else ry1 + 18
        label_x = min(self.screen_w - 64, rx1 + 56)
        self.canvas.itemconfigure(self.size_bg, state="normal")
        self.canvas.itemconfigure(self.size_lbl, state="normal", text=f"{w} × {h}")
        self.canvas.coords(self.size_bg, label_x - 52, label_y - 13, label_x + 52, label_y + 13)
        self.canvas.coords(self.size_lbl, label_x, label_y)

    def preview_rect(self, x1, y1, x2, y2, color="#EF4444"):
        self.canvas.delete("preview")
        self.canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=3, tags="preview")

    def preview_arrow(self, x1, y1, x2, y2, color="#EF4444"):
        self.canvas.delete("preview")
        self.canvas.create_line(x1, y1, x2, y2, fill=color, width=3, arrow=tk.LAST, tags="preview")

    def preview_mosaic(self, x1, y1, x2, y2):
        self.canvas.delete("preview")
        self.canvas.create_rectangle(x1, y1, x2, y2, outline="#3B82F6", dash=(4, 4), width=2, tags="preview")

    def apply_mosaic(self, x1, y1, x2, y2):
        cx1, cy1, cx2, cy2 = self.crop_box
        bx1, bx2 = max(cx1, min(x1, x2)), min(cx2, max(x1, x2))
        by1, by2 = max(cy1, min(y1, y2)), min(cy2, max(y1, y2))
        if bx2 - bx1 > 2 and by2 - by1 > 2:
            part = self.full_screenshot.crop((bx1, by1, bx2, by2))
            small = part.resize((max(1, (bx2 - bx1) // 10), max(1, (by2 - by1) // 10)), Image.Resampling.NEAREST)
            mosaic_part = small.resize((bx2 - bx1, by2 - by1), Image.Resampling.NEAREST)
            mosaic_tk = ImageTk.PhotoImage(mosaic_part)
            self._mosaic_refs.append(mosaic_tk)
            self.canvas.create_image(bx1, by1, anchor="nw", image=mosaic_tk, tags="annotation")
            self.drawing_layers.append(("mosaic", bx1, by1, mosaic_part))

    def _compute_toolbar_pos(self, x1, y1, x2, y2):
        tb_w = max(560, self.toolbar_frame.winfo_reqwidth())
        tb_h = max(96, self.toolbar_frame.winfo_reqheight())
        if tb_w > self.screen_w - 20:
            tb_w = self.screen_w - 20

        tb_x = x2 - tb_w
        if tb_x < 10:
            tb_x = x1
        tb_x = max(10, min(self.screen_w - tb_w - 10, tb_x))

        if y2 + tb_h + 14 <= self.screen_h:
            tb_y = y2 + 8
        elif y1 - tb_h - 10 >= 0:
            tb_y = y1 - tb_h - 8
        else:
            tb_y = max(10, y2 - tb_h - 8)
        return tb_x, tb_y

    def _reposition_toolbar(self, x1, y1, x2, y2):
        if self.toolbar_frame and self.toolbar_window_id is not None:
            tb_x, tb_y = self._compute_toolbar_pos(x1, y1, x2, y2)
            self.canvas.coords(self.toolbar_window_id, tb_x, tb_y)

    def select_color(self, color: str):
        self.current_color = color
        for col, c_canvas in self.color_swatches.items():
            c_canvas.delete("ring")
            if col == color:
                c_canvas.create_oval(2, 2, 22, 22, outline="#FFFFFF", width=2, tags="ring")

    def show_toolbar(self, x1, y1, x2, y2):
        self._hide_magnifier()
        self._sync_toolbar_theme()
        tb_x, tb_y = self._compute_toolbar_pos(x1, y1, x2, y2)
        self.canvas.coords(self.toolbar_window_id, tb_x, tb_y)
        self.canvas.itemconfigure(self.toolbar_window_id, state="normal")
        self.toolbar_frame.lift()

    def select_tool(self, tool_id):
        if self.current_tool == tool_id:
            self.current_tool = None
        else:
            self.current_tool = tool_id

        th = ThemeManager.load_theme()
        for tid, btn in self.tool_btns.items():
            if tid == self.current_tool:
                btn.configure(bg=th["accent_blue"], fg="#FFFFFF")
            else:
                btn.configure(bg=th["bg_root"], fg=th["text_body"])

        if self.crop_box:
            x1, y1, x2, y2 = self.crop_box
            self._update_handles_coords(x1, y1, x2, y2, show=(self.current_tool is None))

    def undo(self):
        if self.drawing_layers:
            removed = self.drawing_layers.pop()
            if removed[0] == "step":
                step_nums = [item[3] for item in self.drawing_layers if item[0] == "step"]
                self._step_counter = (max(step_nums) + 1) if step_nums else 1

            self.canvas.delete("annotation")
            self._mosaic_refs.clear()
            for item in self.drawing_layers:
                t = item[0]
                if t == "rect":
                    col = item[5] if len(item) > 5 else "#EF4444"
                    self.canvas.create_rectangle(item[1], item[2], item[3], item[4], outline=col, width=3, tags="annotation")
                elif t == "arrow":
                    col = item[5] if len(item) > 5 else "#EF4444"
                    self.canvas.create_line(
                        item[1], item[2], item[3], item[4],
                        fill=col, width=3, arrow=tk.LAST, arrowshape=(12, 15, 6), tags="annotation",
                    )
                elif t == "pen":
                    pts = item[1]
                    col = item[2] if len(item) > 2 else "#EF4444"
                    for i in range(len(pts) - 1):
                        self.canvas.create_line(pts[i][0], pts[i][1], pts[i+1][0], pts[i+1][1], fill=col, width=3, tags="annotation")
                elif t == "mosaic":
                    tk_img = ImageTk.PhotoImage(item[3])
                    self._mosaic_refs.append(tk_img)
                    self.canvas.create_image(item[1], item[2], anchor="nw", image=tk_img, tags="annotation")
                elif t == "step":
                    self._draw_step_badge(item[1], item[2], item[3], item[4])
                elif t == "text":
                    self.canvas.create_text(
                        item[1], item[2], anchor="nw", text=item[3], fill=item[4],
                        font=("Microsoft YaHei UI", 13, "bold"), tags="annotation",
                    )

    def get_annotated_image(self):
        x1, y1, x2, y2 = self.crop_box
        final_img = self.full_screenshot.crop((x1, y1, x2, y2)).copy()
        draw = ImageDraw.Draw(final_img)
        step_font = _load_pil_font(14)
        text_font = _load_pil_font(18)

        for item in self.drawing_layers:
            t = item[0]
            if t == "rect":
                col = item[5] if len(item) > 5 else "#EF4444"
                rx1, rx2 = min(item[1] - x1, item[3] - x1), max(item[1] - x1, item[3] - x1)
                ry1, ry2 = min(item[2] - y1, item[4] - y1), max(item[2] - y1, item[4] - y1)
                draw.rectangle([rx1, ry1, rx2, ry2], outline=col, width=3)
            elif t == "arrow":
                col = item[5] if len(item) > 5 else "#EF4444"
                ax1, ay1, ax2, ay2 = item[1] - x1, item[2] - y1, item[3] - x1, item[4] - y1
                draw.line([ax1, ay1, ax2, ay2], fill=col, width=3)
                angle = math.atan2(ay2 - ay1, ax2 - ax1)
                head_len = 14
                wing_angle = math.pi / 6
                p1 = (ax2 - head_len * math.cos(angle - wing_angle), ay2 - head_len * math.sin(angle - wing_angle))
                p2 = (ax2 - head_len * math.cos(angle + wing_angle), ay2 - head_len * math.sin(angle + wing_angle))
                draw.polygon([(ax2, ay2), p1, p2], fill=col)
            elif t == "pen":
                pts = [(p[0] - x1, p[1] - y1) for p in item[1]]
                col = item[2] if len(item) > 2 else "#EF4444"
                if len(pts) > 1:
                    draw.line(pts, fill=col, width=3)
            elif t == "mosaic":
                final_img.paste(item[3], (item[1] - x1, item[2] - y1))
            elif t == "step":
                cx, cy, num, col = item[1] - x1, item[2] - y1, item[3], item[4]
                r = 12
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col, outline="#FFFFFF", width=2)
                draw.text((cx, cy), str(num), fill="#FFFFFF", font=step_font, anchor="mm")
            elif t == "text":
                tx, ty, txt, col = item[1] - x1, item[2] - y1, item[3], item[4]
                draw.text((tx, ty), txt, fill=col, font=text_font)

        return final_img

    def copy_image_to_clipboard(self, img: Image.Image):
        try:
            output = io.BytesIO()
            img.convert("RGB").save(output, "BMP")
            data = output.getvalue()[14:]
            output.close()
            return set_clipboard_dib(data)
        except Exception as e:
            print(f"[Clipboard Error] {e}")
            return False

    def copy_to_clipboard_and_close(self):
        if not self.crop_box:
            self.close()
            return
        final_img = self.get_annotated_image()
        self.copy_image_to_clipboard(final_img)
        self.close()
        ToastManager.show("📋 截图已复制到剪贴板", "info")

    def pin_to_screen(self):
        if not self.crop_box:
            return
        x1, y1, _, _ = self.crop_box
        vx = getattr(self, "_vscreen_left", 0)
        vy = getattr(self, "_vscreen_top", 0)
        final_img = self.get_annotated_image()
        writer = self.writer
        root = self.root
        self.close()
        pin = PinImageWindow(root, final_img, writer=writer, x=x1 + vx, y=y1 + vy)
        ToastManager.show("📌 已钉在屏幕顶层（滚轮缩放 / Esc 关闭）", "info")
        return pin

    def trigger_ocr_extraction(self):
        if not self.crop_box:
            return
        final_img = self.get_annotated_image()
        self.close()
        OCRExtractDialog.open_reusable(self.root, final_img, self.writer)

    def trigger_translation(self):
        if not self.crop_box:
            return
        x1, y1, _, _ = self.crop_box
        vx = getattr(self, "_vscreen_left", 0)
        vy = getattr(self, "_vscreen_top", 0)
        final_img = self.get_annotated_image()
        self.close()
        ImageTranslationOverlayWindow.open_reusable(self.root, final_img, self.writer, anchor_pos=(x1 + vx, y1 + vy))

    def save_to_obsidian(self):
        if not self.crop_box:
            self.close()
            return

        final_img = self.get_annotated_image()
        self.copy_image_to_clipboard(final_img)
        self.close()

        def worker():
            try:
                self.writer.save_screenshot(final_img, note="屏幕截图与标注")
                ToastManager.show("✓ 截图与标注已存入 Obsidian 日记", "success")
            except Exception as err:
                ToastManager.show(f"⚠ 截图保存失败: {str(err)[:30]}", "error")

        threading.Thread(target=worker, daemon=True).start()

    def close(self):
        self._active = False
        self._cancel_text_entry()
        self._hide_magnifier()
        if self.canvas:
            try:
                self.canvas.delete("annotation")
                self.canvas.delete("preview")
                if self.bg_image_id is not None:
                    self.canvas.itemconfigure(self.bg_image_id, image="")
                if self.toolbar_window_id is not None:
                    self.canvas.itemconfigure(self.toolbar_window_id, state="hidden")
            except Exception:
                pass
        if self._window:
            try:
                if self._window.winfo_exists():
                    self._window.withdraw()
            except tk.TclError:
                pass
        self.crop_box = None
        self.start_x = None
        self.start_y = None
        self._is_drawing = False
        self._drag_mode = None
        self._move_drag_started = False
        self._last_click_info = None
        self.drawing_layers.clear()
        self._mosaic_refs.clear()
        self.full_screenshot = None
        self.full_tk = None
        self.cropped_img = None
        if self.on_finish_callback:
            self.on_finish_callback()

    def destroy(self):
        self._active = False
        self._built = False
        self._cancel_text_entry()
        if self._window:
            try:
                if self._window.winfo_exists():
                    self._window.destroy()
            except Exception:
                pass
        self._window = None
        self.canvas = None
        self.toolbar_frame = None
        self.full_screenshot = None
        self.full_tk = None
        self.cropped_img = None


if __name__ == "__main__":
    tool = ScreenCaptureTool()
    tool.start()
    tk.mainloop()
