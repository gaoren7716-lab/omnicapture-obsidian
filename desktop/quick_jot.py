import os
import queue
import threading
import tkinter as tk
from obsidian_writer import ObsidianWriter
from ai_service import AIService
from ui_theme import ThemeManager, make_window_draggable
from apple_widgets import AppleCloseButton, ApplePillButton, apply_apple_window_corners
from context_tracker import check_clipboard_image, has_clipboard_image, set_clipboard_text
from toast_hud import ToastManager


class QuickJotWindow:
    def __init__(self, root=None, on_close_callback=None, writer=None):
        self.writer = writer or ObsidianWriter()
        self.on_close_callback = on_close_callback
        self.root = root
        self.window = None
        self._built = False
        self._visible = False
        self._applied_theme_name = None

        self.selected_tags = set()
        self.pasted_images = []
        self.theme = ThemeManager.load_theme()
        self.quote = ""
        self.context = {}
        self.has_clipboard_img = False
        self._is_submitting = False
        self._ui_queue = queue.Queue()
        self._poll_after_id = None
        self._focus_after_id = None

        # 2.0 模式状态与防丢草稿箱
        self.save_target = "daily"
        self.use_ai = False
        self.history_visible = False
        self._draft = None

        # 动态可选控件句柄
        self.meta_bar = None
        self.src_pill = None
        self.clip_pill = None
        self.quote_frame = None
        self.quote_inner = None
        self.quote_bar = None
        self.quote_lbl = None
        self.quote_remove_btn = None
        self.history_frame = None

    @property
    def pasted_image(self):
        return self.pasted_images[0] if self.pasted_images else None

    @pasted_image.setter
    def pasted_image(self, val):
        if val is None:
            self.pasted_images = []
        else:
            self.pasted_images = [val]

    def is_visible(self) -> bool:
        try:
            return bool(self._visible and self.window and self.window.winfo_exists())
        except Exception:
            return False

    def focus(self):
        if self.is_visible():
            try:
                self.window.deiconify()
                self.window.lift()
                self.window.focus_force()
                self.text_input.focus_set()
            except Exception:
                pass

    def prewarm(self):
        """在启动期静默预创建隐藏胶囊窗体，消除首次呼出建窗卡顿"""
        if not self._ensure_window_built():
            return
        try:
            self.window.withdraw()
            self._visible = False
        except Exception:
            pass

    def _ensure_window_built(self) -> bool:
        try:
            if self._built and self.window and self.window.winfo_exists():
                return True
        except Exception:
            pass

        self.theme = ThemeManager.load_theme()
        self.window = tk.Toplevel(self.root) if self.root else tk.Tk()
        self.window.title("OmniCapture 闪念速记")
        self.window.attributes("-topmost", True)
        self.window.overrideredirect(True)

        self._build_static_ui()
        self.apply_theme()

        self.window.bind("<Control-Return>", lambda e: self.submit())
        self.window.bind("<Escape>", lambda e: self.hide())
        self.text_input.bind("<Control-v>", self._on_manual_paste)
        self.text_input.bind("<Control-V>", self._on_manual_paste)

        self._built = True
        return True

    def show(self, quote: str = "", context: dict = None):
        """极速呼出闪记 2.0 胶囊（常驻窗口复用 + 瞬间 deiconify，<15ms 显屏）"""
        self._ensure_window_built()

        self.selected_tags.clear()
        self.pasted_images = []
        self._is_submitting = False
        self.history_visible = False
        while not self._ui_queue.empty():
            try:
                self._ui_queue.get_nowait()
            except Exception:
                break

        restored_draft = False
        draft_text = ""
        if self._draft:
            draft_text = self._draft.get("text", "")
            self.selected_tags = set(self._draft.get("tags", set()))
            self.pasted_images = list(self._draft.get("images", []))
            self.save_target = self._draft.get("save_target", "daily")
            self.use_ai = bool(self._draft.get("use_ai", False))
            if not quote and self._draft.get("quote"):
                quote = self._draft.get("quote", "")
            restored_draft = bool(draft_text or self.pasted_images)
        else:
            self.save_target = "daily"
            self.use_ai = False

        self.quote = (quote or "").strip()
        self.context = context or {}

        if has_clipboard_image():
            clip_img = check_clipboard_image()
            if clip_img and not self.pasted_images:
                self.pasted_images.append(clip_img)

        self.has_clipboard_img = bool(self.pasted_images)

        # 加载当前主题，仅当主题变化时全量重绘固定组件
        new_theme = ThemeManager.load_theme()
        theme_changed = (self._applied_theme_name != new_theme["name"])
        self.theme = new_theme

        # 刷新标题、动态来源条、引文卡片、历史抽屉、文本框与按钮态
        title_text = "闪念胶囊 · 划词直录" if self.quote else "闪念胶囊"
        self.title_lbl.configure(text=title_text)

        self._rebuild_dynamic_sections()
        self.text_input.configure(height=4 if self.quote else 5)
        self.text_input.delete("1.0", tk.END)
        if draft_text:
            self.text_input.insert("1.0", draft_text)

        self.save_btn.set_text("存入 Obsidian ↵")
        self.save_btn.set_enabled(True)

        if theme_changed:
            self.apply_theme()
        else:
            self._refresh_dynamic_theme()
            self._refresh_tag_buttons()
            self._refresh_mode_buttons()

        if restored_draft:
            self.status_lbl.configure(
                text="💾 已恢复上次未提交草稿（点击「清空」可舍弃）",
                fg=self.theme["accent_blue"],
            )
        else:
            self.status_lbl.configure(
                text="支持内联 #标签、/todo 指令、Ctrl+V 连贴多图 · Esc 自动存草稿",
                fg=self.theme["text_muted"],
            )

        self._visible = True
        self._relayout_window(center_initial=True)
        self.window.deiconify()
        self.window.lift()
        self.text_input.focus_set()

        if self._focus_after_id:
            try:
                self.window.after_cancel(self._focus_after_id)
            except Exception:
                pass
        if self._poll_after_id:
            try:
                self.window.after_cancel(self._poll_after_id)
            except Exception:
                pass
        self._focus_after_id = self.window.after(30, self._safe_focus_input)
        self._poll_after_id = self.window.after(15, self._poll_ui_queue)

    def _safe_focus_input(self):
        self._focus_after_id = None
        try:
            if self.is_visible():
                self.window.focus_force()
                self.text_input.focus_set()
        except Exception:
            pass

    def _build_static_ui(self):
        th = self.theme
        self.outer_frame = tk.Frame(self.window, padx=1, pady=1)
        self.outer_frame.pack(fill="both", expand=True)

        self.main_frame = tk.Frame(self.outer_frame, padx=18, pady=12)
        self.main_frame.pack(fill="both", expand=True)

        # 1. 顶部苹果风格标题栏（最右侧第一个 pack 固定放关闭按钮，绝不被挤压）
        self.top_bar = tk.Frame(self.main_frame)
        self.top_bar.pack(fill="x", pady=(0, 6))

        self.close_btn = AppleCloseButton(
            self.top_bar,
            command=self.hide,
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

        self.history_btn = ApplePillButton(
            self.top_bar,
            text="今日",
            command=self.toggle_history_drawer,
            width=54,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.history_btn.pack(side="right", padx=(4, 0))

        self.clear_btn = ApplePillButton(
            self.top_bar,
            text="清空",
            command=self._clear_input,
            width=50,
            height=26,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            font=("Microsoft YaHei UI", 8),
        )
        self.clear_btn.pack(side="right", padx=(4, 0))

        self.title_lbl = tk.Label(
            self.top_bar,
            text="闪念胶囊",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.title_lbl.pack(side="left")

        make_window_draggable(self.window, self.top_bar, self.title_lbl)

        # 2. 预创建独立元信息条（来源与多图附着胶囊，零销毁复用）
        self.meta_bar = tk.Frame(self.main_frame, bg=th["bg_root"])
        self.src_pill = tk.Label(
            self.meta_bar,
            text="",
            font=("Microsoft YaHei UI", 8),
            padx=8,
            pady=2,
        )
        self.clip_pill = ApplePillButton(
            self.meta_bar,
            text="📎 不附带截图",
            command=self._toggle_clip_img,
            width=164,
            height=24,
            bg_color=th["bg_root"],
            pill_color=th["accent_blue"],
            hover_color=th["accent_blue_hover"],
            text_color="#FFFFFF",
            font=("Microsoft YaHei UI", 8, "bold"),
        )

        # 3. 预创建划词摘录引用条 + 可移除按钮（按需 pack/pack_forget）
        self.quote_frame = tk.Frame(self.main_frame, padx=1, pady=1)
        self.quote_inner = tk.Frame(self.quote_frame, padx=10, pady=6)
        self.quote_inner.pack(fill="x")
        self.quote_bar = tk.Frame(self.quote_inner, width=3)
        self.quote_bar.pack(side="left", fill="y", padx=(0, 8))
        self.quote_lbl = tk.Label(
            self.quote_inner,
            text="",
            font=("Microsoft YaHei UI", 9),
            wraplength=560,
            justify="left",
            anchor="w",
        )
        self.quote_lbl.pack(side="left", fill="x", expand=True)
        self.quote_remove_btn = tk.Label(
            self.quote_inner,
            text="✕ 移除",
            font=("Microsoft YaHei UI", 8),
            padx=6,
            pady=2,
            cursor="hand2",
        )
        self.quote_remove_btn._is_interactive = True
        self.quote_remove_btn.pack(side="right", anchor="n", padx=(6, 0))
        self.quote_remove_btn.bind("<Button-1>", lambda e: self._remove_quote())

        # 4. 核心思考输入框
        self.input_card = tk.Frame(self.main_frame, padx=1, pady=1)
        self.input_card.pack(fill="both", expand=True, pady=(0, 8))

        self.text_input = tk.Text(
            self.input_card,
            font=("Microsoft YaHei UI", 11),
            relief="flat",
            wrap="word",
            padx=12,
            pady=8,
            height=5,
        )
        self.text_input.pack(fill="both", expand=True)

        # 5. 快捷标签栏
        self.tags_bar = tk.Frame(self.main_frame)
        self.tags_bar.pack(fill="x", pady=(0, 6))

        preset_tags = [
            ("自媒体素材", 92),
            ("灵感", 56),
            ("待办", 56),
            ("深度学习", 78),
            ("认知", 56),
        ]
        self.tag_buttons = {}
        for tag, btn_w in preset_tags:
            btn = ApplePillButton(
                self.tags_bar,
                text=f"#{tag}",
                command=lambda t=tag: self.toggle_tag(t),
                width=btn_w,
                height=26,
                bg_color=th["bg_root"],
                pill_color=th["tag_bg"],
                hover_color=th["tag_hover"],
                text_color=th["tag_fg"],
                font=("Microsoft YaHei UI", 9),
            )
            btn.pack(side="left", padx=2)
            self.tag_buttons[tag] = btn

        # 6. 控制开关与提交栏
        self.bottom_bar = tk.Frame(self.main_frame)
        self.bottom_bar.pack(fill="x")

        self.target_btn = ApplePillButton(
            self.bottom_bar,
            text="📅 日记模式",
            command=self.toggle_save_target,
            width=96,
            height=28,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        self.target_btn.pack(side="left", padx=(0, 6))

        self.ai_btn = ApplePillButton(
            self.bottom_bar,
            text="🤖 AI提炼",
            command=self.toggle_ai_mode,
            width=82,
            height=28,
            bg_color=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        self.ai_btn.pack(side="left", padx=(0, 6))

        self.save_btn = ApplePillButton(
            self.bottom_bar,
            text="存入 Obsidian ↵",
            command=self.submit,
            width=136,
            height=30,
            bg_color=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.save_btn.pack(side="right")

        # 7. 底部状态提示行
        self.status_bar = tk.Frame(self.main_frame)
        self.status_bar.pack(fill="x", pady=(6, 0))
        self.status_lbl = tk.Label(
            self.status_bar,
            text="支持内联 #标签、/todo 指令、Ctrl+V 连贴多图 · Esc 自动存草稿",
            font=("Microsoft YaHei UI", 8),
            anchor="w",
        )
        self.status_lbl.pack(side="left")

    def _destroy_dynamic_sections(self):
        # 仅隐藏动态区与清理历史抽屉，不销毁预创建的 meta_bar 和 quote_frame
        for w in (self.src_pill, self.clip_pill, self.meta_bar, self.quote_frame):
            if w is not None:
                try:
                    if w.winfo_exists() and w.winfo_ismapped():
                        w.pack_forget()
                except Exception:
                    pass
        if self.history_frame is not None:
            try:
                if self.history_frame.winfo_exists():
                    self.history_frame.destroy()
            except Exception:
                pass
            self.history_frame = None

    def _rebuild_dynamic_sections(self):
        self._destroy_dynamic_sections()

        app_name = self.context.get("app", "")
        doc_title = self.context.get("title", "")
        has_source = bool(app_name or doc_title)

        if has_source or self.has_clipboard_img:
            self._ensure_meta_bar()
            if has_source:
                short_title = doc_title[:36] + ("..." if len(doc_title) > 36 else "")
                src_display = f"来源: {app_name} · {short_title}" if short_title else f"来源: {app_name}"
                self.src_pill.configure(text=src_display)
                self.src_pill.pack(side="left")

            if self.has_clipboard_img:
                self._ensure_clip_pill()

        if self.quote:
            quote_text_disp = " ".join(self.quote.split())
            if len(quote_text_disp) > 140:
                quote_text_disp = quote_text_disp[:140] + "..."
            self.quote_lbl.configure(text=f"“{quote_text_disp}”")
            self.quote_frame.pack(fill="x", before=self.input_card, pady=(0, 8))

    def _ensure_meta_bar(self):
        if self.meta_bar is not None and self.meta_bar.winfo_exists():
            if not self.meta_bar.winfo_ismapped():
                self.meta_bar.pack(fill="x", after=self.top_bar, pady=(0, 6))

    def _clip_pill_text(self) -> str:
        count = len(self.pasted_images)
        if count == 0:
            return "📎 不附带截图"
        return f"📎 附带 {count} 张截图 (点击清空)"

    def _ensure_clip_pill(self):
        th = self.theme
        self._ensure_meta_bar()
        if self.clip_pill is not None and self.clip_pill.winfo_exists():
            if not self.clip_pill.winfo_ismapped():
                self.clip_pill.pack(side="right")
            self.clip_pill.update_colors(
                th["bg_root"],
                th["accent_blue"] if self.pasted_images else th["btn_neutral_bg"],
                th["accent_blue_hover"] if self.pasted_images else th["btn_neutral_hover"],
                "#FFFFFF" if self.pasted_images else th["text_muted"],
                text=self._clip_pill_text(),
            )

    def _relayout_window(self, center_initial: bool = False):
        if not (self.window and self.window.winfo_exists()):
            return
        self.window.update_idletasks()
        screen_w = self.window.winfo_screenwidth()
        screen_h = self.window.winfo_screenheight()

        req_w = self.main_frame.winfo_reqwidth() + 4
        req_h = self.main_frame.winfo_reqheight() + 4
        base_h = 380 if self.quote else 285
        w = min(screen_w - 40, max(700, req_w))
        h = min(screen_h - 80, max(base_h, req_h))

        if center_initial:
            x = max(20, (screen_w - w) // 2)
            y = max(20, int(screen_h * 0.20))
        else:
            x = max(-w + 80, min(screen_w - 80, self.window.winfo_x()))
            y = max(0, min(screen_h - 48, self.window.winfo_y()))

        prev_size = getattr(self, "_last_window_size", None)
        self.window.geometry(f"{w}x{h}+{x}+{y}")
        if prev_size != (w, h):
            self._last_window_size = (w, h)
            apply_apple_window_corners(self.window, radius=20)

    def _remove_quote(self):
        self.quote = ""
        if self.quote_frame and self.quote_frame.winfo_exists() and self.quote_frame.winfo_ismapped():
            self.quote_frame.pack_forget()
        self.title_lbl.configure(text="⚡ 灵感闪记 · 随手胶囊 2.0")
        self.text_input.configure(height=5)
        self._relayout_window(center_initial=False)
        self.text_input.focus_set()

    def _toggle_clip_img(self):
        th = self.theme
        if self.pasted_images:
            self.pasted_images = []
            if self.clip_pill:
                self.clip_pill.update_colors(
                    th["bg_root"],
                    th["btn_neutral_bg"],
                    th["btn_neutral_hover"],
                    th["text_muted"],
                    text="📎 不附带截图",
                )
        else:
            clip_img = check_clipboard_image()
            if clip_img:
                self.pasted_images = [clip_img]
                self._ensure_clip_pill()
            else:
                self.status_lbl.configure(text="⚠ 剪贴板当前没有图片", fg=th["accent_orange"])

    def toggle_save_target(self):
        if self._is_submitting:
            return
        self.save_target = "card" if self.save_target == "daily" else "daily"
        self._refresh_mode_buttons()

    def toggle_ai_mode(self):
        if self._is_submitting:
            return
        self.use_ai = not self.use_ai
        self._refresh_mode_buttons()

    def _refresh_mode_buttons(self):
        th = self.theme
        if self.save_target == "card":
            self.target_btn.update_colors(
                th["bg_root"], th["accent_blue"], th["accent_blue_hover"], "#FFFFFF", text="📥 独立卡片"
            )
        else:
            self.target_btn.update_colors(
                th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"], text="📅 日记模式"
            )

        if self.use_ai:
            self.ai_btn.update_colors(
                th["bg_root"], th["accent_orange"], th["accent_orange"], "#FFFFFF"
            )
        else:
            self.ai_btn.update_colors(
                th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["btn_neutral_fg"]
            )

    def toggle_history_drawer(self):
        if self.history_visible:
            self.history_visible = False
            if self.history_frame and self.history_frame.winfo_exists():
                self.history_frame.destroy()
            self.history_frame = None
            self._relayout_window(center_initial=False)
            return

        self.history_visible = True
        self._build_history_drawer()
        self._relayout_window(center_initial=False)

    def _build_history_drawer(self):
        th = self.theme
        if self.history_frame and self.history_frame.winfo_exists():
            self.history_frame.destroy()

        self.history_frame = tk.Frame(self.main_frame, bg=th["bg_card"], padx=10, pady=8)
        self.history_frame.pack(fill="x", pady=(8, 0))

        hdr = tk.Frame(self.history_frame, bg=th["bg_card"])
        hdr.pack(fill="x", pady=(0, 4))

        tk.Label(
            hdr,
            text="🕒 今日最近捕捉（点击复制）",
            font=("Microsoft YaHei UI", 8, "bold"),
            fg=th["text_primary"],
            bg=th["bg_card"],
        ).pack(side="left")

        open_daily_lbl = tk.Label(
            hdr,
            text="📂 打开今日日记",
            font=("Microsoft YaHei UI", 8, "bold"),
            fg=th["accent_blue"],
            bg=th["bg_card"],
            cursor="hand2",
        )
        open_daily_lbl.pack(side="right")
        open_daily_lbl.bind("<Button-1>", lambda e: self._open_today_daily())

        entries = self.writer.get_recent_today_entries(limit=5)
        if not entries:
            tk.Label(
                self.history_frame,
                text="今天还没有捕捉记录，写下第一条灵感吧！",
                font=("Microsoft YaHei UI", 8),
                fg=th["text_muted"],
                bg=th["bg_card"],
                anchor="w",
            ).pack(fill="x", pady=2)
            return

        for item in entries:
            row = tk.Frame(self.history_frame, bg=th["bg_input"], padx=8, pady=4, cursor="hand2")
            row.pack(fill="x", pady=2)
            lbl = tk.Label(
                row,
                text=f"{item['time']}  {item['preview']}",
                font=("Microsoft YaHei UI", 8),
                fg=th["text_body"],
                bg=th["bg_input"],
                anchor="w",
            )
            lbl.pack(fill="x")
            for w in (row, lbl):
                w.bind("<Button-1>", lambda e, raw=item["raw"]: self._copy_history_item(raw))

    def _copy_history_item(self, raw_text: str):
        set_clipboard_text(raw_text)
        self.status_lbl.configure(text="✓ 已复制该条记录到剪贴板", fg=self.theme["accent_green"])
        ToastManager.show("📋 已复制历史记录到剪贴板", "info")

    def _open_today_daily(self):
        try:
            daily = self.writer._get_today_daily_file()
            if daily.exists():
                os.startfile(str(daily))
        except Exception:
            pass

    def _refresh_dynamic_theme(self):
        th = self.theme
        if self.meta_bar and self.meta_bar.winfo_exists():
            self.meta_bar.configure(bg=th["bg_root"])
        if self.src_pill and self.src_pill.winfo_exists():
            self.src_pill.configure(bg=th["btn_neutral_bg"], fg=th["accent_blue"])
        if self.clip_pill and self.clip_pill.winfo_exists():
            if self.pasted_images:
                self.clip_pill.update_colors(
                    th["bg_root"], th["accent_blue"], th["accent_blue_hover"], "#FFFFFF", text=self._clip_pill_text()
                )
            else:
                self.clip_pill.update_colors(
                    th["bg_root"], th["btn_neutral_bg"], th["btn_neutral_hover"], th["text_muted"], text=self._clip_pill_text()
                )

        if self.quote_frame and self.quote_frame.winfo_exists():
            self.quote_frame.configure(bg=th["input_border"])
            self.quote_inner.configure(bg=th["bg_card"])
            self.quote_bar.configure(bg=th["accent_blue"])
            self.quote_lbl.configure(bg=th["bg_card"], fg=th["text_secondary"])
            if self.quote_remove_btn and self.quote_remove_btn.winfo_exists():
                self.quote_remove_btn.configure(bg=th["btn_neutral_bg"], fg=th["text_secondary"])

    def apply_theme(self):
        th = self.theme
        self._applied_theme_name = th["name"]
        self.window.configure(bg=th["bg_root"])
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
        self.theme_btn.update_colors(
            parent_bg=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
            text=th["theme_toggle_icon"],
        )
        self.history_btn.update_colors(
            parent_bg=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
        )
        self.clear_btn.update_colors(
            parent_bg=th["bg_root"],
            pill_color=th["btn_neutral_bg"],
            hover_color=th["btn_neutral_hover"],
            text_color=th["btn_neutral_fg"],
            outline_color=th["btn_neutral_border"],
        )
        self.title_lbl.configure(fg=th["text_primary"], bg=th["bg_root"])

        self._refresh_dynamic_theme()

        self.input_card.configure(bg=th["input_border"])
        self.text_input.configure(
            bg=th["bg_input"],
            fg=th["text_body"],
            insertbackground=th["accent_blue"],
            selectbackground=th["accent_blue"],
            selectforeground="#FFFFFF",
        )

        self.tags_bar.configure(bg=th["bg_root"])
        self._refresh_tag_buttons()

        self.bottom_bar.configure(bg=th["bg_root"])
        self._refresh_mode_buttons()

        self.save_btn.update_colors(
            parent_bg=th["bg_root"],
            pill_color=th["btn_pill_bg"],
            hover_color=th["btn_pill_hover"],
            text_color=th["btn_pill_fg"],
        )

        self.status_bar.configure(bg=th["bg_root"])
        self.status_lbl.configure(bg=th["bg_root"], fg=th["text_muted"])

        if self.history_visible and self.history_frame and self.history_frame.winfo_exists():
            self._build_history_drawer()

    def _refresh_tag_buttons(self):
        th = self.theme
        for tag, btn in self.tag_buttons.items():
            if tag in self.selected_tags:
                btn.update_colors(
                    parent_bg=th["bg_root"],
                    pill_color=th["tag_active_bg"],
                    hover_color=th["tag_active_hover"],
                    text_color=th["tag_active_fg"],
                )
            else:
                btn.update_colors(
                    parent_bg=th["bg_root"],
                    pill_color=th["tag_bg"],
                    hover_color=th["tag_hover"],
                    text_color=th["tag_fg"],
                )

    def toggle_theme(self):
        self.theme = ThemeManager.toggle_theme()
        self.apply_theme()

    def _clear_input(self):
        if self._is_submitting:
            return
        self._draft = None
        self.text_input.delete("1.0", tk.END)
        self.pasted_images = []
        self.selected_tags.clear()
        self._refresh_tag_buttons()
        if self.clip_pill and self.clip_pill.winfo_exists():
            self.clip_pill.update_colors(
                self.theme["bg_root"],
                self.theme["btn_neutral_bg"],
                self.theme["btn_neutral_hover"],
                self.theme["text_muted"],
                text=self._clip_pill_text(),
            )
        self.status_lbl.configure(text="已清空正文、截图与草稿", fg=self.theme["text_muted"])
        self.text_input.focus_set()

    def toggle_tag(self, tag):
        if self._is_submitting:
            return
        if tag in self.selected_tags:
            self.selected_tags.remove(tag)
        else:
            self.selected_tags.add(tag)
        self._refresh_tag_buttons()

    def _on_manual_paste(self, event=None):
        """Ctrl+V 智能分流：若剪贴板为图片则追加到多图列表，不污染正文文本框"""
        if not has_clipboard_image():
            return None

        clip_img = check_clipboard_image()
        if clip_img:
            self.pasted_images.append(clip_img)
            self.has_clipboard_img = True
            was_missing = self.clip_pill is None or not self.clip_pill.winfo_exists()
            self._ensure_clip_pill()
            self.status_lbl.configure(
                text=f"✓ 已添加第 {len(self.pasted_images)} 张剪贴板图片（保存时自动归档）",
                fg=self.theme["accent_green"],
            )
            if was_missing:
                self._relayout_window(center_initial=False)
            return "break"
        return None

    def submit(self):
        if self._is_submitting:
            return
        text = self.text_input.get("1.0", tk.END).strip()
        if not text and not self.quote and not self.pasted_images:
            self._draft = None
            self.hide(save_draft=False)
            return

        self._is_submitting = True
        self.save_btn.set_text("保存中...")
        self.save_btn.set_enabled(False)
        status_msg = "正在 AI 提炼并存入 Obsidian..." if self.use_ai else "正在同步存入 Obsidian..."
        self.status_lbl.configure(text=status_msg, fg=self.theme["accent_blue"])

        imgs_snapshot = list(self.pasted_images)
        tags_list = list(self.selected_tags)
        quote_snapshot = self.quote
        ctx_snapshot = dict(self.context)
        target_mode = self.save_target
        use_ai = self.use_ai

        def worker():
            try:
                images = []
                for img in imgs_snapshot:
                    img_res = self.writer.save_image_attachment(img, prefix="jot")
                    if "wikilink_target" in img_res:
                        images.append(img_res["wikilink_target"])

                ai_data = None
                if use_ai:
                    ai_src = "\n".join([p for p in (text, quote_snapshot) if p]).strip()
                    if ai_src:
                        ai_service = AIService(config_path=getattr(self.writer, "config_path", None))
                        ai_data = ai_service.analyze_content(ai_src, is_translation=False)

                if target_mode == "card":
                    self.writer.save_quick_jot_as_card(
                        text=text,
                        tags=tags_list,
                        images=images,
                        quote=quote_snapshot,
                        context=ctx_snapshot,
                        ai_data=ai_data,
                    )
                    toast_msg = "✓ 已生成 Obsidian 收件箱独立卡片"
                else:
                    self.writer.save_quick_jot(
                        text=text,
                        tags=tags_list,
                        images=images,
                        quote=quote_snapshot,
                        context=ctx_snapshot,
                        ai_data=ai_data,
                    )
                    toast_msg = "✓ 已存入今日 Obsidian 日记"

                self._dispatch_ui(lambda msg=toast_msg: self._on_submit_success(msg))
            except Exception as err:
                self._dispatch_ui(lambda e=err: self._on_submit_error(str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _dispatch_ui(self, callback):
        self._ui_queue.put(callback)

    def _poll_ui_queue(self):
        self._poll_after_id = None
        if not self.is_visible():
            return
        try:
            while not self._ui_queue.empty():
                cb = self._ui_queue.get_nowait()
                cb()
        except Exception as e:
            print(f"[QuickJot UI Queue Error] {e}")
        if self.is_visible():
            try:
                self._poll_after_id = self.window.after(15, self._poll_ui_queue)
            except Exception:
                pass

    def _on_submit_success(self, toast_msg: str):
        self._is_submitting = False
        self._draft = None
        self.pasted_images = []
        self.hide(save_draft=False)
        ToastManager.show(toast_msg, "success")

    def _on_submit_error(self, err_msg: str):
        self._is_submitting = False
        if self.is_visible():
            self.save_btn.set_text("存入 Obsidian ↵")
            self.save_btn.set_enabled(True)
            self.status_lbl.configure(
                text=f"⚠ 保存失败：{err_msg[:45]}",
                fg=self.theme["close_hover_bg"],
            )

    def hide(self, save_draft: bool = True):
        if save_draft and not self._is_submitting and self.is_visible():
            try:
                cur_text = self.text_input.get("1.0", tk.END).strip()
            except Exception:
                cur_text = ""
            if cur_text or self.pasted_images:
                self._draft = {
                    "text": cur_text,
                    "tags": set(self.selected_tags),
                    "quote": self.quote,
                    "images": list(self.pasted_images),
                    "save_target": self.save_target,
                    "use_ai": self.use_ai,
                }
            else:
                self._draft = None

        self._is_submitting = False
        self._visible = False
        if self.window and self.window.winfo_exists():
            for aid in (self._poll_after_id, self._focus_after_id):
                if aid:
                    try:
                        self.window.after_cancel(aid)
                    except Exception:
                        pass
            try:
                self.window.withdraw()
            except Exception:
                pass
        self._poll_after_id = None
        self._focus_after_id = None
        self.selected_tags.clear()
        self.pasted_images = []
        self.has_clipboard_img = False
        self.quote = ""
        self.context = {}
        self.history_visible = False
        self._destroy_dynamic_sections()
        if self.on_close_callback:
            self.on_close_callback()

    def destroy(self):
        """程序退出时彻底销毁底层窗口资源"""
        self._visible = False
        self._built = False
        if self.window and self.window.winfo_exists():
            for aid in (self._poll_after_id, self._focus_after_id):
                if aid:
                    try:
                        self.window.after_cancel(aid)
                    except Exception:
                        pass
            try:
                self.window.destroy()
            except Exception:
                pass
        self.window = None


if __name__ == "__main__":
    app = QuickJotWindow()
    app.show(quote="测试划选引用文本，自动追踪前台来源。", context={"app": "Chrome", "title": "DeepSeek 技术报告"})
    tk.mainloop()
