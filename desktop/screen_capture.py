import io
import math
import queue
import threading
import tkinter as tk
from PIL import ImageGrab, ImageTk, Image, ImageDraw, ImageFont
from obsidian_writer import ObsidianWriter
from translation_service import TranslationService
from ai_service import AIService
from ui_theme import ThemeManager, make_window_draggable
from apple_widgets import AppleCloseButton, ApplePillButton, apply_apple_window_corners
from context_tracker import set_clipboard_text, set_clipboard_dib
from toast_hud import ToastManager
from pin_window import PinImageWindow


def _load_pil_font(size: int = 16):
    for font_name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(font_name, size)
        except Exception:
            continue
    return ImageFont.load_default()


class TranslationDialog:
    """截图翻译与 AI 深度管理悬浮面板 (右上角关闭、真圆角、自由拖拽、异步安全)"""
    def __init__(self, parent, image: Image.Image, writer: ObsidianWriter):
        self.theme = ThemeManager.load_theme()
        self._closed = False
        self._is_saving = False
        self._ui_queue = queue.Queue()

        self.dialog = tk.Toplevel(parent)
        self.dialog.title("OmniCapture 截图识别、翻译与 AI 深度管理")
        self.dialog.attributes("-topmost", True)
        self.dialog.overrideredirect(True)

        screen_w = self.dialog.winfo_screenwidth()
        screen_h = self.dialog.winfo_screenheight()
        w = min(680, max(540, screen_w - 40))
        h = min(670, max(500, screen_h - 80))
        x = max(20, (screen_w - w) // 2)
        y = max(20, (screen_h - h) // 2 - 20)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")
        self.dialog.lift()
        self.dialog.focus_force()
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
        apply_apple_window_corners(self.dialog, radius=20)

        self.dialog.after(20, self._poll_ui_queue)
        threading.Thread(target=self._async_process, daemon=True).start()

    def _safe_ui(self, fn):
        if not self._closed:
            self._ui_queue.put(fn)

    def _poll_ui_queue(self):
        if self._closed:
            return
        try:
            if not (self.dialog and self.dialog.winfo_exists()):
                self._closed = True
                return
            while not self._ui_queue.empty():
                fn = self._ui_queue.get_nowait()
                if not self._closed:
                    fn()
            if not self._closed and self.dialog.winfo_exists():
                self.dialog.after(20, self._poll_ui_queue)
        except tk.TclError:
            self._closed = True

    def _close(self):
        self._closed = True
        try:
            if self.dialog and self.dialog.winfo_exists():
                self.dialog.destroy()
        except tk.TclError:
            pass

    def _build_ui(self):
        th = self.theme
        self.outer_frame = tk.Frame(self.dialog, padx=1, pady=1)
        self.outer_frame.pack(fill="both", expand=True)

        self.main_frame = tk.Frame(self.outer_frame, padx=18, pady=14)
        self.main_frame.pack(fill="both", expand=True)

        # 1. 顶部标题栏（右上角固定关闭按钮）
        self.top_bar = tk.Frame(self.main_frame)
        self.top_bar.pack(fill="x", pady=(0, 10))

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
            width=105,
            height=28,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            font=("Microsoft YaHei UI", 9),
        )
        self.theme_btn.pack(side="right", padx=(6, 0))

        self.title_lbl = tk.Label(
            self.top_bar,
            text="🌐 截图识别、翻译与 AI 深度洞察 (按住拖动)",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.title_lbl.pack(side="left")

        make_window_draggable(self.dialog, self.top_bar, self.title_lbl)

        # 2. 原文内容卡片
        self.lbl_orig = tk.Label(self.main_frame, text="📝 原文内容 (OCR):", font=("Microsoft YaHei UI", 9, "bold"))
        self.lbl_orig.pack(anchor="w", pady=(0, 2))

        self.card_orig = tk.Frame(self.main_frame, padx=1, pady=1)
        self.card_orig.pack(fill="x", pady=(0, 8))
        self.txt_orig = tk.Text(self.card_orig, font=("Microsoft YaHei UI", 10), height=4, wrap="word", relief="flat", padx=10, pady=6)
        self.txt_orig.pack(fill="x")
        self.txt_orig.insert(tk.END, self.original_text)

        # 3. 中文译文卡片
        self.lbl_trans = tk.Label(self.main_frame, text="🀄 中文译文 (快速双语对照):", font=("Microsoft YaHei UI", 9, "bold"))
        self.lbl_trans.pack(anchor="w", pady=(0, 2))

        self.card_trans = tk.Frame(self.main_frame, padx=1, pady=1)
        self.card_trans.pack(fill="x", pady=(0, 8))
        self.txt_trans = tk.Text(self.card_trans, font=("Microsoft YaHei UI", 10, "bold"), height=4, wrap="word", relief="flat", padx=10, pady=6)
        self.txt_trans.pack(fill="x")
        self.txt_trans.insert(tk.END, self.translated_text)

        # 4. AI 智能提炼卡片
        self.lbl_ai = tk.Label(self.main_frame, text="🤖 AI 核心洞察与双链知识图谱:", font=("Microsoft YaHei UI", 9, "bold"))
        self.lbl_ai.pack(anchor="w", pady=(0, 2))

        self.card_ai = tk.Frame(self.main_frame, padx=1, pady=1)
        self.card_ai.pack(fill="both", expand=True, pady=(0, 10))
        self.txt_ai = tk.Text(self.card_ai, font=("Microsoft YaHei UI", 9), height=7, wrap="word", relief="flat", padx=10, pady=8)
        self.txt_ai.pack(fill="both", expand=True)
        self.txt_ai.insert(tk.END, "AI 正在分析核心观点与关联主题...")

        # 5. 底部操作药丸栏
        self.btn_bar = tk.Frame(self.main_frame)
        self.btn_bar.pack(fill="x", pady=(2, 0))

        self.status_lbl = tk.Label(self.btn_bar, text="正在处理...", font=("Microsoft YaHei UI", 9))
        self.status_lbl.pack(side="left")

        self.btn_save = ApplePillButton(
            self.btn_bar,
            text="存入 Obsidian",
            command=self.save_to_obsidian,
            width=130,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_save.pack(side="right", padx=(4, 0))

        self.btn_copy = ApplePillButton(
            self.btn_bar,
            text="复制译文",
            command=self.copy_trans,
            width=100,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_primary_bg"],
            hover_color=th["btn_primary_hover"],
            text_color=th["btn_primary_fg"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_copy.pack(side="right", padx=4)

        self.btn_clear = ApplePillButton(
            self.btn_bar,
            text="清空洞察",
            command=self._clear_ai_text,
            width=84,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_clear.pack(side="right", padx=4)

    def _clear_ai_text(self):
        self.txt_ai.delete("1.0", tk.END)

    def apply_theme(self):
        th = self.theme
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
            parent_bg=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            text=th["theme_toggle_icon"],
        )

        self.lbl_orig.configure(fg=th["accent_blue"], bg=th["bg_root"])
        self.card_orig.configure(bg=th["input_border"])
        self.txt_orig.configure(bg=th["bg_input"], fg=th["text_body"], insertbackground=th["accent_blue"])

        self.lbl_trans.configure(fg=th["accent_green"], bg=th["bg_root"])
        self.card_trans.configure(bg=th["input_border"])
        self.txt_trans.configure(bg=th["bg_input"], fg=th["text_primary"], insertbackground=th["accent_green"])

        self.lbl_ai.configure(fg=th["accent_orange"], bg=th["bg_root"])
        self.card_ai.configure(bg=th["input_border"])
        self.txt_ai.configure(bg=th["bg_input"], fg=th["text_body"], insertbackground=th["accent_orange"])

        self.btn_bar.configure(bg=th["bg_root"])
        self.status_lbl.configure(fg=th["text_muted"], bg=th["bg_root"])

        self.btn_clear.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"])
        self.btn_copy.update_colors(th["bg_root"], th["btn_primary_bg"], th["btn_primary_hover"], th["btn_primary_fg"])
        self.btn_save.update_colors(th["bg_root"], th["btn_pill_bg"], th["btn_pill_hover"], th["btn_pill_fg"])

    def toggle_theme(self):
        self.theme = ThemeManager.toggle_theme()
        self.apply_theme()

    def _async_process(self):
        res = TranslationService.ocr_and_translate(self.image)
        if self._closed:
            return
        self.original_text = res.get("original", "")
        self.translated_text = res.get("translated", "")

        def update_trans_ui():
            self.txt_orig.delete("1.0", tk.END)
            self.txt_orig.insert(tk.END, self.original_text)
            self.txt_trans.delete("1.0", tk.END)
            self.txt_trans.insert(tk.END, self.translated_text)
            self.status_lbl.config(text="✓ 翻译完毕，正在进行 AI 深度解析...", fg=self.theme["accent_blue"])

        self._safe_ui(update_trans_ui)

        ai_res = self.ai_service.analyze_content(self.translated_text or self.original_text, is_translation=True)
        if self._closed:
            return
        self.ai_data = ai_res

        def update_ai_ui():
            self.txt_ai.delete("1.0", tk.END)
            summary = self.ai_data.get("summary", "")
            key_pts = "\n".join([f"• {p}" for p in self.ai_data.get("key_points", [])])
            links = " | ".join([f"[[{w}]]" for w in self.ai_data.get("wikilinks", [])])
            tags = " ".join([f"#{t}" for t in self.ai_data.get("tags", [])])

            ai_display = f"💡 核心要点：{summary}\n\n📌 价值提炼：\n{key_pts}\n\n🔗 推荐双链与标签：{links}  {tags}"
            self.txt_ai.insert(tk.END, ai_display)
            self.status_lbl.config(text="✓ 翻译与 AI 洞察分析全部就绪", fg=self.theme["accent_green"])

        self._safe_ui(update_ai_ui)

    def copy_trans(self):
        content = self.txt_trans.get("1.0", tk.END).strip()
        if set_clipboard_text(content):
            self.status_lbl.config(text="✓ 译文已复制到系统剪贴板！", fg=self.theme["accent_blue"])
        else:
            self.dialog.clipboard_clear()
            self.dialog.clipboard_append(content)
            self.status_lbl.config(text="✓ 译文已复制！", fg=self.theme["accent_blue"])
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

        def worker():
            try:
                self.writer.save_translation(img, orig, trans, ai_data=ai_data)
                self._safe_ui(self._on_save_done)
            except Exception as e:
                self._safe_ui(lambda err=e: self._on_save_err(str(err)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_done(self):
        self.status_lbl.config(text="✓ 已结构化存入今日 Obsidian 日记！", fg=self.theme["accent_green"])
        ToastManager.show("✓ 翻译与 AI 洞察已存入 Obsidian", "success")
        self.dialog.after(900, self._close)

    def _on_save_err(self, err_msg: str):
        self._is_saving = False
        self.btn_save.set_text("存入 Obsidian")
        self.btn_save.set_enabled(True)
        self.status_lbl.config(text=f"⚠ 保存失败：{err_msg[:36]}", fg=self.theme["close_hover_bg"])


class OCRExtractDialog:
    """截图文字提取专属悬浮面板 (右上角关闭、真圆角、自由拖拽、异步安全)"""
    def __init__(self, parent, image: Image.Image, writer: ObsidianWriter):
        self.theme = ThemeManager.load_theme()
        self._closed = False
        self._is_saving = False
        self._ui_queue = queue.Queue()

        self.dialog = tk.Toplevel(parent)
        self.dialog.title("OmniCapture 截图文字提取 (OCR)")
        self.dialog.attributes("-topmost", True)
        self.dialog.overrideredirect(True)

        screen_w = self.dialog.winfo_screenwidth()
        screen_h = self.dialog.winfo_screenheight()
        w = min(620, max(500, screen_w - 40))
        h = min(500, max(400, screen_h - 80))
        x = max(20, (screen_w - w) // 2)
        y = max(20, (screen_h - h) // 2 - 20)
        self.dialog.geometry(f"{w}x{h}+{x}+{y}")
        self.dialog.lift()
        self.dialog.focus_force()
        self.dialog.bind("<Escape>", lambda e: self._close())

        self.image = image
        self.writer = writer
        self.extracted_text = "正在识别中..."

        self._build_ui()
        self.apply_theme()

        self.dialog.update_idletasks()
        apply_apple_window_corners(self.dialog, radius=20)
        self.dialog.after(20, self._poll_ui_queue)
        threading.Thread(target=self._async_ocr, daemon=True).start()

    def _safe_ui(self, fn):
        if not self._closed:
            self._ui_queue.put(fn)

    def _poll_ui_queue(self):
        if self._closed:
            return
        try:
            if not (self.dialog and self.dialog.winfo_exists()):
                self._closed = True
                return
            while not self._ui_queue.empty():
                fn = self._ui_queue.get_nowait()
                if not self._closed:
                    fn()
            if not self._closed and self.dialog.winfo_exists():
                self.dialog.after(20, self._poll_ui_queue)
        except tk.TclError:
            self._closed = True

    def _close(self):
        self._closed = True
        try:
            if self.dialog and self.dialog.winfo_exists():
                self.dialog.destroy()
        except tk.TclError:
            pass

    def _build_ui(self):
        th = self.theme
        self.outer_frame = tk.Frame(self.dialog, padx=1, pady=1)
        self.outer_frame.pack(fill="both", expand=True)

        self.main_frame = tk.Frame(self.outer_frame, padx=18, pady=14)
        self.main_frame.pack(fill="both", expand=True)

        # 1. 顶部标题栏（右上角固定关闭按钮）
        self.top_bar = tk.Frame(self.main_frame)
        self.top_bar.pack(fill="x", pady=(0, 10))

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
            width=105,
            height=28,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            font=("Microsoft YaHei UI", 9),
        )
        self.theme_btn.pack(side="right", padx=(6, 0))

        self.title_lbl = tk.Label(
            self.top_bar,
            text="📝 截图文字提取 (OCR) (按住拖动)",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.title_lbl.pack(side="left")

        make_window_draggable(self.dialog, self.top_bar, self.title_lbl)

        # 2. 文本卡片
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

        # 3. 底部胶囊操作栏
        self.btn_bar = tk.Frame(self.main_frame)
        self.btn_bar.pack(fill="x")

        self.status_lbl = tk.Label(self.btn_bar, text="正在高精度识别...", font=("Microsoft YaHei UI", 9))
        self.status_lbl.pack(side="left")

        self.btn_save = ApplePillButton(
            self.btn_bar,
            text="存入 Obsidian",
            command=self.save_to_obsidian,
            width=130,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.btn_save.pack(side="right", padx=(4, 0))

        self.btn_copy = ApplePillButton(
            self.btn_bar,
            text="复制全部文字",
            command=self.copy_text,
            width=120,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_primary_bg"],
            hover_color=th["btn_primary_hover"],
            text_color=th["btn_primary_fg"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_copy.pack(side="right", padx=4)

        self.btn_clear = ApplePillButton(
            self.btn_bar,
            text="清空文本",
            command=lambda: self.txt_content.delete("1.0", tk.END),
            width=84,
            height=32,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_clear.pack(side="right", padx=4)

    def apply_theme(self):
        th = self.theme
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
            parent_bg=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            text=th["theme_toggle_icon"],
        )

        self.card_content.configure(bg=th["input_border"])
        self.txt_content.configure(
            bg=th["bg_input"],
            fg=th["text_body"],
            insertbackground=th["accent_blue"],
        )

        self.btn_bar.configure(bg=th["bg_root"])
        self.status_lbl.configure(fg=th["text_muted"], bg=th["bg_root"])

        self.btn_clear.update_colors(th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"])
        self.btn_copy.update_colors(th["bg_root"], th["btn_primary_bg"], th["btn_primary_hover"], th["btn_primary_fg"])
        self.btn_save.update_colors(th["bg_root"], th["btn_pill_bg"], th["btn_pill_hover"], th["btn_pill_fg"])

    def toggle_theme(self):
        self.theme = ThemeManager.toggle_theme()
        self.apply_theme()

    def _async_ocr(self):
        text = TranslationService.ocr_image(self.image)
        if self._closed:
            return
        self.extracted_text = text if text else "(未能识别到清晰文字，请尝试框选文字更密集的区域)"

        def update_ui():
            self.txt_content.delete("1.0", tk.END)
            self.txt_content.insert(tk.END, self.extracted_text)
            char_count = len(self.extracted_text)
            if self.extracted_text and not self.extracted_text.startswith("("):
                set_clipboard_text(self.extracted_text)
                self.status_lbl.config(text=f"✓ 识别完成 ({char_count}字)，已自动复制！", fg=self.theme["accent_green"])
                ToastManager.show(f"📝 已识别 {char_count} 字并自动复制", "success")
            else:
                self.status_lbl.config(text=f"✓ 识别完成，共 {char_count} 字", fg=self.theme["accent_green"])

        self._safe_ui(update_ui)

    def copy_text(self):
        content = self.txt_content.get("1.0", tk.END).strip()
        if set_clipboard_text(content):
            self.status_lbl.config(text="✓ 已复制全部文字到剪贴板！", fg=self.theme["accent_blue"])
        else:
            self.dialog.clipboard_clear()
            self.dialog.clipboard_append(content)
            self.status_lbl.config(text="✓ 已复制全部文字！", fg=self.theme["accent_blue"])
        ToastManager.show("📋 已复制提取文字", "info")

    def save_to_obsidian(self):
        if self._is_saving:
            return
        self._is_saving = True
        self.btn_save.set_text("保存中...")
        self.btn_save.set_enabled(False)

        content = self.txt_content.get("1.0", tk.END).strip()
        img = self.image

        def worker():
            try:
                self.writer.save_ocr_text(img, content)
                self._safe_ui(self._on_save_done)
            except Exception as e:
                self._safe_ui(lambda err=e: self._on_save_err(str(err)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_done(self):
        self.status_lbl.config(text="✓ 已存入今日 Obsidian 日记！", fg=self.theme["accent_green"])
        ToastManager.show("✓ 提取文字已存入 Obsidian 日记", "success")
        self.dialog.after(900, self._close)

    def _on_save_err(self, err_msg: str):
        self._is_saving = False
        self.btn_save.set_text("存入 Obsidian")
        self.btn_save.set_enabled(True)
        self.status_lbl.config(text=f"⚠ 保存失败：{err_msg[:36]}", fg=self.theme["close_hover_bg"])


class ScreenCaptureTool:
    PALETTE_COLORS = ["#FF453A", "#0A84FF", "#FFD60A", "#34C759"]

    def __init__(self, root=None, on_finish_callback=None, writer=None):
        self.root = root
        self.on_finish_callback = on_finish_callback
        self.writer = writer or ObsidianWriter()
        self.window = None
        self.canvas = None
        self.toolbar_frame = None
        self.toolbar_window_id = None
        self.exit_pill_frame = None
        self.crop_box = None
        self.drawing_layers = []
        self._mosaic_refs = []
        self._is_drawing = False
        self._drag_mode = None  # None | "move" | "nw"|"n"|"ne"|"e"|"se"|"s"|"sw"|"w"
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

    def _grab_screen(self) -> Image.Image | None:
        """优先用 mss 极速抓屏 (~18ms)，失败回退 PIL.ImageGrab"""
        try:
            import mss
            with mss.MSS() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(monitor)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            pass

        try:
            return ImageGrab.grab()
        except Exception as e:
            print(f"[ScreenCapture] 截图捕获失败: {e}")
            return None

    def start(self, test_image: Image.Image = None):
        if self.window and self.window.winfo_exists():
            self.close()

        self.full_screenshot = test_image if test_image is not None else self._grab_screen()
        if self.full_screenshot is None:
            ToastManager.show("⚠ 当前会话无法捕获屏幕图像", "warning")
            return

        self.screen_w, self.screen_h = self.full_screenshot.size

        self.window = tk.Toplevel(self.root) if self.root else tk.Tk()
        self.window.title("OmniCapture 屏幕截图")
        self.window.overrideredirect(True)
        self.window.geometry(f"{self.screen_w}x{self.screen_h}+0+0")
        self.window.attributes("-topmost", True)
        self.window.config(cursor="cross")

        self.canvas = tk.Canvas(
            self.window,
            width=self.screen_w,
            height=self.screen_h,
            highlightthickness=0,
        )
        self.canvas.pack(fill="both", expand=True)

        # 单张原图 + 4 个增量暗化遮罩矩形：实现零分配 60fps 流畅选区拖拽与缩放
        self.full_tk = ImageTk.PhotoImage(self.full_screenshot)
        self.canvas.create_image(0, 0, anchor="nw", image=self.full_tk)

        self.shade_top = self.canvas.create_rectangle(0, 0, self.screen_w, self.screen_h, fill="#000000", stipple="gray50", outline="")
        self.shade_bottom = self.canvas.create_rectangle(0, 0, 0, 0, fill="#000000", stipple="gray50", outline="")
        self.shade_left = self.canvas.create_rectangle(0, 0, 0, 0, fill="#000000", stipple="gray50", outline="")
        self.shade_right = self.canvas.create_rectangle(0, 0, 0, 0, fill="#000000", stipple="gray50", outline="")

        self.sel_border = self.canvas.create_rectangle(0, 0, 0, 0, outline="#0A84FF", width=2, state="hidden")
        self.size_bg = self.canvas.create_rectangle(0, 0, 0, 0, fill="#1E2028", outline="#363948", state="hidden")
        self.size_lbl = self.canvas.create_text(0, 0, text="", fill="#FFFFFF", font=("Microsoft YaHei UI", 8, "bold"), state="hidden")

        # 8 个选区微调手柄 (4角 + 4边中点)
        self.handles = {}
        for hname in ("nw", "n", "ne", "e", "se", "s", "sw", "w"):
            self.handles[hname] = self.canvas.create_rectangle(
                0, 0, 0, 0, fill="#FFFFFF", outline="#0A84FF", width=1, state="hidden"
            )

        self.start_x = None
        self.start_y = None
        self.crop_box = None
        self.current_tool = None
        self.drawing_layers = []
        self._mosaic_refs = []
        self.current_pen_points = []
        self.last_pen_point = None
        self._is_drawing = False
        self._drag_mode = None
        self._step_counter = 1
        self.current_color = self.PALETTE_COLORS[0]
        self.toolbar_frame = None
        self.toolbar_window_id = None

        self._create_fullscreen_exit_button()

        self.canvas.bind("<ButtonPress-1>", self.on_mouse_down)
        self.canvas.bind("<B1-Motion>", self.on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_mouse_up)
        self.canvas.bind("<Double-Button-1>", self.on_double_click)
        self.canvas.bind("<Button-3>", lambda e: self.close())
        self.window.bind("<Escape>", self._on_escape_key)
        self.window.bind("<Control-z>", lambda e: self.undo())
        self.window.bind("<Return>", self._on_return_key)
        self.window.bind("<Control-s>", lambda e: self.save_to_obsidian())
        self.window.bind("<KeyPress-p>", self._on_pin_shortcut)
        self.window.bind("<KeyPress-P>", self._on_pin_shortcut)

        self.window.lift()
        self.window.focus_force()
        self.canvas.focus_set()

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

    def _on_pin_shortcut(self, event=None):
        if self._text_entry is not None:
            return None
        if self.crop_box:
            self.pin_to_screen()

    def _create_fullscreen_exit_button(self):
        self.exit_pill_frame = tk.Frame(
            self.canvas,
            bg="#1E2028",
            padx=2,
            pady=2,
            highlightthickness=1,
            highlightbackground="#363948",
            cursor="hand2",
        )
        self.exit_pill_btn = tk.Label(
            self.exit_pill_frame,
            text="✕ 退出截图 [Esc / 右键]",
            font=("Microsoft YaHei UI", 9, "bold"),
            fg="#FFFFFF",
            bg="#1E2028",
            padx=10,
            pady=4,
            cursor="hand2",
        )
        self.exit_pill_btn.pack()
        for w in (self.exit_pill_frame, self.exit_pill_btn):
            w.bind("<Enter>", lambda e: (self.exit_pill_frame.configure(bg="#FF453A"), self.exit_pill_btn.configure(bg="#FF453A")))
            w.bind("<Leave>", lambda e: (self.exit_pill_frame.configure(bg="#1E2028"), self.exit_pill_btn.configure(bg="#1E2028")))
            w.bind("<Button-1>", lambda e: (self.close(), "break")[1])

        self.exit_win_id = self.canvas.create_window(
            self.screen_w - 18,
            16,
            anchor="ne",
            window=self.exit_pill_frame,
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
            bg="#1E2028",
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
        x, y = event.x, event.y
        if self.crop_box is None:
            self.start_x = x
            self.start_y = y
            self._is_drawing = False
            self._drag_mode = None
            return

        # 若未选中任何标注工具，支持 8 向微调手柄和整体选区拖拽
        if self.current_tool is None:
            hit = self._hit_test_handle(x, y)
            x1, y1, x2, y2 = self.crop_box
            if hit:
                self._drag_mode = hit
                self._orig_crop_box = (x1, y1, x2, y2)
                self._drag_ref_x = x
                self._drag_ref_y = y
                return
            if x1 <= x <= x2 and y1 <= y <= y2:
                self._drag_mode = "move"
                self._orig_crop_box = (x1, y1, x2, y2)
                self._drag_ref_x = x
                self._drag_ref_y = y
                return

        x1, y1, x2, y2 = self.crop_box
        if self.current_tool and x1 <= x <= x2 and y1 <= y <= y2:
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
        x = max(0, min(self.screen_w, event.x))
        y = max(0, min(self.screen_h, event.y))
        if self.crop_box is None and self.start_x is not None:
            self.redraw_selection(self.start_x, self.start_y, x, y)
        elif self._drag_mode and self._orig_crop_box:
            ox1, oy1, ox2, oy2 = self._orig_crop_box
            dx = x - self._drag_ref_x
            dy = y - self._drag_ref_y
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
            self._drag_mode = None
            x1, y1, x2, y2 = self.crop_box
            self.cropped_img = self.full_screenshot.crop(self.crop_box).copy()
            self._reposition_toolbar(x1, y1, x2, y2)
        elif self._is_drawing and self.current_tool and self.crop_box:
            self.canvas.delete("preview")
            col = self.current_color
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
        if self.current_tool is not None:
            return
        x, y = event.x, event.y
        if self.crop_box:
            x1, y1, x2, y2 = self.crop_box
            if x1 <= x <= x2 and y1 <= y <= y2:
                self.copy_to_clipboard_and_close()

    def redraw_selection(self, x1, y1, x2, y2):
        """零对象分配更新选区"""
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
        label_y = ry1 - 14 if ry1 >= 26 else ry1 + 14
        label_x = min(self.screen_w - 60, rx1 + 48)
        self.canvas.itemconfigure(self.size_bg, state="normal")
        self.canvas.itemconfigure(self.size_lbl, state="normal", text=f"{w} × {h}")
        self.canvas.coords(self.size_bg, label_x - 42, label_y - 10, label_x + 42, label_y + 10)
        self.canvas.coords(self.size_lbl, label_x, label_y)

    def preview_rect(self, x1, y1, x2, y2, color="#FF453A"):
        self.canvas.delete("preview")
        self.canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=3, tags="preview")

    def preview_arrow(self, x1, y1, x2, y2, color="#FF453A"):
        self.canvas.delete("preview")
        self.canvas.create_line(x1, y1, x2, y2, fill=color, width=3, arrow=tk.LAST, tags="preview")

    def preview_mosaic(self, x1, y1, x2, y2):
        self.canvas.delete("preview")
        self.canvas.create_rectangle(x1, y1, x2, y2, outline="#0A84FF", dash=(4, 4), width=2, tags="preview")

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
        self.toolbar_frame.update_idletasks()
        tb_w = max(960, self.toolbar_frame.winfo_reqwidth())
        tb_h = max(42, self.toolbar_frame.winfo_reqheight())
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
                c_canvas.create_oval(2, 2, 16, 16, outline="#FFFFFF", width=2, tags="ring")

    def show_toolbar(self, x1, y1, x2, y2):
        if self.toolbar_frame:
            self.toolbar_frame.destroy()
            self.toolbar_frame = None

        th = ThemeManager.load_theme()

        self.toolbar_frame = tk.Frame(
            self.canvas,
            bg=th["bg_root"],
            padx=8,
            pady=4,
            highlightthickness=1,
            highlightbackground=th["bg_outer_border"],
            cursor="arrow",
        )

        # 4 色色板切换
        self.color_swatches = {}
        for col in self.PALETTE_COLORS:
            sw = tk.Canvas(self.toolbar_frame, width=18, height=18, bg=th["bg_root"], highlightthickness=0, cursor="hand2")
            sw.create_oval(4, 4, 14, 14, fill=col, outline=col)
            if col == self.current_color:
                sw.create_oval(2, 2, 16, 16, outline="#FFFFFF", width=2, tags="ring")
            sw.pack(side="left", padx=1)
            sw.bind("<Button-1>", lambda e, c=col: self.select_color(c))
            self.color_swatches[col] = sw

        tk.Label(self.toolbar_frame, text="|", fg=th["bg_outer_border"], bg=th["bg_root"]).pack(side="left", padx=2)

        tools = [
            ("🟥 矩形", "rect"),
            ("➡️ 箭头", "arrow"),
            ("✏️ 画笔", "pen"),
            ("① 序号", "step"),
            ("T 文字", "text"),
            ("🔲 马赛克", "mosaic"),
        ]

        self.tool_btns = {}
        for text, tool_id in tools:
            btn = tk.Label(
                self.toolbar_frame,
                text=text,
                font=("Microsoft YaHei UI", 9),
                fg=th["text_body"],
                bg=th["bg_root"],
                padx=4,
                pady=2,
                cursor="hand2",
            )
            btn.pack(side="left", padx=1)
            btn.bind("<Button-1>", lambda e, tid=tool_id: self.select_tool(tid))
            self.tool_btns[tool_id] = btn

        undo_btn = tk.Label(
            self.toolbar_frame,
            text="↩️",
            font=("Microsoft YaHei UI", 10),
            fg=th["text_body"],
            bg=th["bg_root"],
            padx=4,
            pady=2,
            cursor="hand2",
        )
        undo_btn.pack(side="left", padx=1)
        undo_btn.bind("<Button-1>", lambda e: self.undo())

        tk.Label(self.toolbar_frame, text="|", fg=th["bg_outer_border"], bg=th["bg_root"]).pack(side="left", padx=2)

        pin_btn = ApplePillButton(
            self.toolbar_frame,
            text="📌 贴图",
            command=self.pin_to_screen,
            width=66,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_orange"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        pin_btn.pack(side="left", padx=2)

        ocr_btn = ApplePillButton(
            self.toolbar_frame,
            text="📝 提取文字",
            command=self.trigger_ocr_extraction,
            width=84,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_blue"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        ocr_btn.pack(side="left", padx=2)

        trans_btn = ApplePillButton(
            self.toolbar_frame,
            text="🌐 翻译",
            command=self.trigger_translation,
            width=64,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["accent_blue"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        trans_btn.pack(side="left", padx=2)

        tk.Label(self.toolbar_frame, text="|", fg=th["bg_outer_border"], bg=th["bg_root"]).pack(side="left", padx=2)

        copy_btn = ApplePillButton(
            self.toolbar_frame,
            text="📋 复制(Enter)",
            command=self.copy_to_clipboard_and_close,
            width=98,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_primary_bg"],
            hover_color=th["btn_primary_hover"],
            text_color=th["btn_primary_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        copy_btn.pack(side="left", padx=2)

        save_btn = ApplePillButton(
            self.toolbar_frame,
            text="💾 存入Obsidian",
            command=self.save_to_obsidian,
            width=108,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        save_btn.pack(side="left", padx=2)

        close_btn = AppleCloseButton(
            self.toolbar_frame,
            command=self.close,
            size=24,
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        close_btn.pack(side="left", padx=(6, 0))

        tb_x, tb_y = self._compute_toolbar_pos(x1, y1, x2, y2)
        self.toolbar_window_id = self.canvas.create_window(tb_x, tb_y, anchor="nw", window=self.toolbar_frame)

    def select_tool(self, tool_id):
        # 再次点击已选工具可切换回“选区微调”态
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
                    col = item[5] if len(item) > 5 else "#FF453A"
                    self.canvas.create_rectangle(item[1], item[2], item[3], item[4], outline=col, width=3, tags="annotation")
                elif t == "arrow":
                    col = item[5] if len(item) > 5 else "#FF453A"
                    self.canvas.create_line(
                        item[1], item[2], item[3], item[4],
                        fill=col, width=3, arrow=tk.LAST, arrowshape=(12, 15, 6), tags="annotation",
                    )
                elif t == "pen":
                    pts = item[1]
                    col = item[2] if len(item) > 2 else "#FF453A"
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
                col = item[5] if len(item) > 5 else "#FF453A"
                draw.rectangle([item[1] - x1, item[2] - y1, item[3] - x1, item[4] - y1], outline=col, width=3)
            elif t == "arrow":
                col = item[5] if len(item) > 5 else "#FF453A"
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
                col = item[2] if len(item) > 2 else "#FF453A"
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
        final_img = self.get_annotated_image()
        writer = self.writer
        root = self.root
        self.close()
        pin = PinImageWindow(root, final_img, writer=writer, x=x1, y=y1)
        ToastManager.show("📌 已钉在屏幕顶层（滚轮缩放 / Esc 关闭）", "info")
        return pin

    def trigger_ocr_extraction(self):
        if not self.crop_box:
            return
        final_img = self.get_annotated_image()
        self.close()
        OCRExtractDialog(self.root, final_img, self.writer)

    def trigger_translation(self):
        if not self.crop_box:
            return
        final_img = self.get_annotated_image()
        self.close()
        TranslationDialog(self.root, final_img, self.writer)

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
        self._cancel_text_entry()
        try:
            if self.window and self.window.winfo_exists():
                self.window.destroy()
        except tk.TclError:
            pass
        self.window = None
        self.canvas = None
        self.toolbar_frame = None
        self.toolbar_window_id = None
        self.exit_pill_frame = None
        self.crop_box = None
        self._is_drawing = False
        self._drag_mode = None
        self.drawing_layers.clear()
        self._mosaic_refs.clear()
        self.full_screenshot = None
        self.full_tk = None
        self.cropped_img = None
        if self.on_finish_callback:
            self.on_finish_callback()


if __name__ == "__main__":
    tool = ScreenCaptureTool()
    tool.start()
    tk.mainloop()
