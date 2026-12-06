import io
import threading
import tkinter as tk
from PIL import Image, ImageTk
from ui_theme import ThemeManager
from apple_widgets import AppleCloseButton
from context_tracker import set_clipboard_dib
from toast_hud import ToastManager


class PinImageWindow:
    """
    Snipaste / PixPin 级桌面置顶贴图窗：
    - 始终置顶无边框，带细腻高对比度边框
    - 左键任意处拖动（带防出界保护）
    - 鼠标滚轮缩放 (0.3x ~ 3.0x)，Ctrl + 滚轮调透明度 (0.30 ~ 1.00)
    - 双击图片极速复制到剪贴板，Esc 或右键关闭
    - 右上角常驻 AppleCloseButton，鼠标悬停时左侧展开微型快捷动作条
    """
    _active_pins = []

    def __init__(self, root, image: Image.Image, writer=None, x: int = None, y: int = None):
        self.root = root
        self.orig_image = image.copy()
        self.writer = writer
        self.scale = 1.0
        self.alpha = 1.0
        self._closed = False
        self._drag_active = False

        th = ThemeManager.get_current()
        self.theme = th

        self.window = tk.Toplevel(root) if root else tk.Tk()
        self.window.title("OmniCapture 屏幕贴图")
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=th["accent_blue"])

        orig_w, orig_h = self.orig_image.size
        # 最小展示尺寸保证 >= 80px，确保右上角关闭按钮始终清晰可点不被裁切
        self.min_scale = max(0.3, 80.0 / max(1, min(orig_w, orig_h)))
        self.max_scale = 3.0

        self.cur_w = max(80, orig_w)
        self.cur_h = max(80, orig_h)
        if self.cur_w != orig_w or self.cur_h != orig_h:
            self.scale = max(self.cur_w / max(1, orig_w), self.cur_h / max(1, orig_h))

        sw = self.window.winfo_screenwidth()
        sh = self.window.winfo_screenheight()
        init_x = (sw - self.cur_w) // 2 if x is None else x
        init_y = (sh - self.cur_h) // 2 if y is None else y
        init_x = max(0, min(sw - 80, init_x))
        init_y = max(0, min(sh - 48, init_y))

        # 2px 高亮外边框 + 图片画布
        self.border_frame = tk.Frame(self.window, bg=th["accent_blue"], padx=2, pady=2)
        self.border_frame.pack(fill="both", expand=True)

        self.img_label = tk.Label(self.border_frame, bd=0, highlightthickness=0, cursor="fleur")
        self.img_label.pack(fill="both", expand=True)

        # 右上角控制区：常驻关闭按钮 + 悬停展开动作条
        self.overlay_bar = tk.Frame(self.border_frame, bg=th["bg_root"], padx=4, pady=3)
        self.overlay_bar._is_interactive = True
        self.overlay_bar.place(relx=1.0, x=-4, y=4, anchor="ne")

        self.actions_frame = tk.Frame(self.overlay_bar, bg=th["bg_root"])
        self.actions_frame._is_interactive = True

        self._action_btns = []
        for label_txt, cmd in [
            ("📋 复制", self.copy_image),
            ("📝 OCR", self.extract_ocr),
            ("💾 存库", self.save_to_obsidian),
        ]:
            b = tk.Label(
                self.actions_frame,
                text=label_txt,
                font=("Microsoft YaHei UI", 8, "bold"),
                fg=th["text_primary"],
                bg=th["btn_neutral_bg"],
                padx=6,
                pady=2,
                cursor="hand2",
            )
            b._is_interactive = True
            b.pack(side="left", padx=2)
            b.bind("<Enter>", lambda e, w=b: w.configure(bg=self.theme["accent_blue"], fg="#FFFFFF"))
            b.bind("<Leave>", lambda e, w=b: w.configure(bg=self.theme["btn_neutral_bg"], fg=self.theme["text_primary"]))
            b.bind("<ButtonPress-1>", lambda e: "break")
            b.bind("<ButtonRelease-1>", lambda e, c=cmd: (c(), "break")[1])
            self._action_btns.append(b)

        self.close_btn = AppleCloseButton(
            self.overlay_bar,
            command=self.close,
            size=24,
            parent_bg=th["bg_root"],
            idle_bg=th["close_idle_bg"],
            idle_fg=th["close_idle_fg"],
            hover_bg=th["close_hover_bg"],
            hover_fg=th["close_hover_fg"],
            press_bg=th["close_press_bg"],
        )
        self.close_btn.pack(side="right")

        self._render_image(init_x, init_y)

        # 绑定拖动、缩放、透明、双击复制、右键和 Esc 关闭
        self.img_label.bind("<ButtonPress-1>", self._start_drag)
        self.img_label.bind("<B1-Motion>", self._do_drag)
        self.img_label.bind("<ButtonRelease-1>", self._end_drag)
        self.img_label.bind("<Double-Button-1>", lambda e: self.copy_image())
        self.img_label.bind("<Button-3>", lambda e: self.close())
        self.window.bind("<Escape>", lambda e: self.close())
        self.window.bind("<MouseWheel>", self._on_wheel)
        self.window.bind("<Control-MouseWheel>", self._on_ctrl_wheel)

        # 悬停显示左侧动作条，移出隐藏（关闭按钮始终常驻右上角）
        self.window.bind("<Enter>", lambda e: self._set_actions_visible(True))
        self.window.bind("<Leave>", self._on_leave_check)

        PinImageWindow._active_pins.append(self)

    def _set_actions_visible(self, show: bool):
        if self._closed:
            return
        try:
            if show:
                if not self.actions_frame.winfo_ismapped():
                    self.actions_frame.pack(side="left", padx=(0, 4))
                self.overlay_bar.lift()
            else:
                if self.actions_frame.winfo_ismapped():
                    self.actions_frame.pack_forget()
        except Exception:
            pass

    def _on_leave_check(self, event=None):
        if self._closed:
            return
        try:
            px = self.window.winfo_pointerx()
            py = self.window.winfo_pointery()
            wx = self.window.winfo_rootx()
            wy = self.window.winfo_rooty()
            ww = self.window.winfo_width()
            wh = self.window.winfo_height()
            if not (wx <= px <= wx + ww and wy <= py <= wy + wh):
                self._set_actions_visible(False)
        except Exception:
            pass

    def _render_image(self, x: int = None, y: int = None):
        if self._closed:
            return
        orig_w, orig_h = self.orig_image.size
        target_w = max(80, int(round(orig_w * self.scale)))
        target_h = max(80, int(round(orig_h * self.scale)))
        self.cur_w, self.cur_h = target_w, target_h

        if target_w == orig_w and target_h == orig_h:
            disp = self.orig_image
        else:
            disp = self.orig_image.resize((target_w, target_h), Image.Resampling.BILINEAR)

        self.tk_img = ImageTk.PhotoImage(disp)
        self.img_label.configure(image=self.tk_img)

        if x is None:
            x = self.window.winfo_x()
        if y is None:
            y = self.window.winfo_y()
        self.window.geometry(f"{target_w + 4}x{target_h + 4}+{x}+{y}")
        self.overlay_bar.lift()

    def _start_drag(self, event):
        self._drag_active = True
        self._drag_start_x = self.window.winfo_pointerx() - self.window.winfo_x()
        self._drag_start_y = self.window.winfo_pointery() - self.window.winfo_y()

    def _do_drag(self, event):
        if not self._drag_active or self._closed:
            return
        sw = self.window.winfo_screenwidth()
        sh = self.window.winfo_screenheight()
        nx = self.window.winfo_pointerx() - self._drag_start_x
        ny = self.window.winfo_pointery() - self._drag_start_y
        nx = max(-(self.cur_w - 80), min(sw - 80, nx))
        ny = max(0, min(sh - 48, ny))
        self.window.geometry(f"+{nx}+{ny}")

    def _end_drag(self, event):
        self._drag_active = False

    def _on_wheel(self, event):
        # 若同时按下 Ctrl 交由透明度回调处理
        if event.state & 0x0004:
            self._on_ctrl_wheel(event)
            return
        step = 0.1 if event.delta > 0 else -0.1
        self.set_scale(self.scale + step)

    def _on_ctrl_wheel(self, event):
        step = 0.08 if event.delta > 0 else -0.08
        self.set_alpha(self.alpha + step)
        return "break"

    def set_scale(self, new_scale: float):
        clamped = max(self.min_scale, min(self.max_scale, float(new_scale)))
        if abs(clamped - self.scale) < 1e-3:
            return
        self.scale = clamped
        self._render_image()

    def set_alpha(self, new_alpha: float):
        clamped = max(0.30, min(1.0, float(new_alpha)))
        self.alpha = clamped
        try:
            self.window.attributes("-alpha", clamped)
        except Exception:
            pass

    def copy_image(self):
        try:
            output = io.BytesIO()
            self.orig_image.convert("RGB").save(output, "BMP")
            data = output.getvalue()[14:]
            output.close()
            if set_clipboard_dib(data):
                ToastManager.show("📋 贴图已复制到剪贴板", "info")
        except Exception:
            pass

    def extract_ocr(self):
        from screen_capture import OCRExtractDialog
        OCRExtractDialog.open_reusable(self.root or self.window, self.orig_image, self.writer)

    def save_to_obsidian(self):
        if self.writer is None:
            return
        img_copy = self.orig_image.copy()

        def worker():
            try:
                self.writer.save_screenshot(img_copy, note="屏幕贴图归档")
                ToastManager.show("✓ 贴图已存入今日 Obsidian 日记", "success")
            except Exception as err:
                ToastManager.show(f"⚠ 贴图保存失败: {str(err)[:30]}", "error")

        threading.Thread(target=worker, daemon=True).start()

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self.window and self.window.winfo_exists():
                self.window.destroy()
        except Exception:
            pass
        self.window = None
        self.tk_img = None
        if self in PinImageWindow._active_pins:
            PinImageWindow._active_pins.remove(self)

    @classmethod
    def close_all(cls):
        for pin in list(cls._active_pins):
            pin.close()
