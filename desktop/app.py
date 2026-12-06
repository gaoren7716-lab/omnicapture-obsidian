import os
import sys
import time
import queue
import threading
import ctypes
from ctypes import wintypes
import tkinter as tk
from pathlib import Path
from PIL import Image, ImageDraw
import pystray
from pystray import MenuItem as item
import uvicorn

# 确保在 pythonw 无控制台环境下 print 不会因 NoneType 报错
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# 确保本目录模块优先加载
CURRENT_DIR = Path(__file__).resolve().parent
if str(CURRENT_DIR) not in sys.path:
    sys.path.insert(0, str(CURRENT_DIR))

# 开启 Windows 高分屏 DPI 适配
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

from obsidian_writer import ObsidianWriter
from quick_jot import QuickJotWindow
from screen_capture import ScreenCaptureTool
from context_tracker import get_foreground_context, capture_selected_text
from toast_hud import ToastManager
from pin_window import PinImageWindow
from settings_dialog import SettingsDialog


def acquire_single_instance_mutex(name: str = "Local\\OmniCapture_Obsidian_Singleton"):
    """确保桌面端仅运行一个实例，避免热键冲突或 27123 端口占用"""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    ERROR_ALREADY_EXISTS = 183
    if not handle or kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


class NativeWindowsHotkeys:
    """Windows 原生系统级快捷键注册器 (基于 RegisterHotKey，支持优雅退出)"""
    def __init__(self, on_jot, on_capture):
        self.on_jot = on_jot
        self.on_capture = on_capture
        self.running = False
        self.thread = None
        self.thread_id = None

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread_id:
            WM_QUIT = 0x0012
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)

    def _run_loop(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self.thread_id = kernel32.GetCurrentThreadId()

        MOD_ALT = 0x0001
        MOD_NOREPEAT = 0x4000
        WM_HOTKEY = 0x0312
        HOTKEY_ID_JOT = 1
        HOTKEY_ID_CAPTURE = 2

        r1 = user32.RegisterHotKey(None, HOTKEY_ID_JOT, MOD_ALT | MOD_NOREPEAT, ord('J'))
        r2 = user32.RegisterHotKey(None, HOTKEY_ID_CAPTURE, MOD_ALT | MOD_NOREPEAT, ord('X'))
        print(f"[OmniCapture] Windows 原生全局热键注册结果: Alt+J: {bool(r1)}, Alt+X: {bool(r2)}")

        msg = wintypes.MSG()
        while self.running:
            res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if res <= 0:
                break
            if msg.message == WM_HOTKEY:
                if msg.wParam == HOTKEY_ID_JOT:
                    self.on_jot()
                elif msg.wParam == HOTKEY_ID_CAPTURE:
                    self.on_capture()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnregisterHotKey(None, HOTKEY_ID_JOT)
        user32.UnregisterHotKey(None, HOTKEY_ID_CAPTURE)


class OmniCaptureApp:
    def __init__(self, mutex_handle=None):
        self.mutex_handle = mutex_handle
        self.base_dir = CURRENT_DIR.parent
        self.config_path = self.base_dir / "config.json"
        self.writer = ObsidianWriter(self.config_path)

        # 跨线程操作队列（保证 GUI 必在 Tkinter 主线程执行）
        self.action_queue = queue.Queue()
        self._last_jot_ts = 0.0
        self._last_capture_ts = 0.0
        self._api_server = None
        self.hotkey_listener = None
        self.tray = None

        # Tk 主线程与隐藏宿主窗口
        self.root = tk.Tk()
        self.root.withdraw()
        ToastManager.init(self.root)

        self.jot_window = QuickJotWindow(self.root, writer=self.writer)
        self.capture_tool = ScreenCaptureTool(self.root, writer=self.writer)
        self.settings_dialog = None

        # 启动主线程心跳轮询队列 (30ms)
        self.root.after(30, self._process_queue)

    def _process_queue(self):
        try:
            while not self.action_queue.empty():
                item = self.action_queue.get_nowait()
                if isinstance(item, tuple):
                    action = item[0]
                    if action == "jot":
                        quote = item[1] if len(item) > 1 else ""
                        context = item[2] if len(item) > 2 else {}
                        self.jot_window.show(quote=quote, context=context)
                    elif action == "jot_focus":
                        self.jot_window.focus()
                    elif action == "capture":
                        self.capture_tool.start()
                elif item == "jot":
                    self.jot_window.show()
                elif item == "jot_focus":
                    self.jot_window.focus()
                elif item == "capture":
                    self.capture_tool.start()
                elif item == "settings":
                    self._open_settings_on_main()
                elif item == "close_pins":
                    PinImageWindow.close_all()
                    ToastManager.show("📌 已清除所有屏幕贴图", "info")
                elif item == "quit":
                    self._shutdown_on_main_thread()
                    return
        except Exception as e:
            print(f"[Queue Error] {e}")
        self.root.after(30, self._process_queue)

    def start_api_server(self):
        cfg = self.writer.config
        host = cfg.get("server_host", "127.0.0.1")
        port = cfg.get("server_port", 27123)

        def run_uvicorn():
            from api_server import app
            config = uvicorn.Config(app, host=host, port=port, log_level="warning")
            self._api_server = uvicorn.Server(config)
            self._api_server.run()

        server_thread = threading.Thread(target=run_uvicorn, daemon=True)
        server_thread.start()
        print(f"[OmniCapture] 本地核心服务已启动: http://{host}:{port}")

    def trigger_quick_jot(self):
        now = time.monotonic()
        if now - self._last_jot_ts < 0.25:
            return
        self._last_jot_ts = now

        # 将上下文嗅探和模拟 Ctrl+C 放入轻量后台线程，绝不阻塞热键消息循环
        def _collect_and_dispatch():
            ctx = get_foreground_context()
            my_pid = os.getpid()
            if ctx.get("pid") == my_pid and self.jot_window.is_visible():
                self.action_queue.put("jot_focus")
                return
            quote = capture_selected_text(exclude_pid=my_pid)
            self.action_queue.put(("jot", quote, ctx))

        threading.Thread(target=_collect_and_dispatch, daemon=True).start()

    def trigger_screen_capture(self):
        now = time.monotonic()
        if now - self._last_capture_ts < 0.30:
            return
        self._last_capture_ts = now
        self.action_queue.put("capture")

    def trigger_settings(self):
        self.action_queue.put("settings")

    def trigger_close_pins(self):
        self.action_queue.put("close_pins")

    def _open_settings_on_main(self):
        if self.settings_dialog and self.settings_dialog.is_visible():
            self.settings_dialog.focus()
        else:
            self.settings_dialog = SettingsDialog(self.root, self.writer)

    def open_obsidian_daily(self):
        try:
            daily_file = self.writer._get_today_daily_file()
            if daily_file.exists():
                os.startfile(str(daily_file))
        except Exception as e:
            print(f"[Open Daily Error] {e}")

    def open_config(self):
        try:
            if self.config_path.exists():
                os.startfile(str(self.config_path))
        except Exception as e:
            print(f"[Open Config Error] {e}")

    def start_global_hotkeys(self):
        self.hotkey_listener = NativeWindowsHotkeys(
            on_jot=self.trigger_quick_jot,
            on_capture=self.trigger_screen_capture,
        )
        self.hotkey_listener.start()

    def create_tray_icon(self):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse([4, 4, 60, 60], fill="#7C3AED")
        draw.polygon([(36, 12), (20, 36), (32, 36), (28, 52), (46, 28), (34, 28)], fill="#FDE047")

        menu = pystray.Menu(
            item("💡 闪念速记 (Alt+J)", lambda: self.trigger_quick_jot()),
            item("📸 截图标注 (Alt+X)", lambda: self.trigger_screen_capture()),
            item("📌 关闭所有屏幕贴图", lambda: self.trigger_close_pins()),
            pystray.Menu.SEPARATOR,
            item("📅 打开今日 Obsidian 日记", lambda: self.open_obsidian_daily()),
            item("📂 打开知识库目录", lambda: os.startfile(str(self.writer.vault_path))),
            item("⚙️ 偏好设置与开机自启...", lambda: self.trigger_settings()),
            item("📝 手动编辑 config.json", lambda: self.open_config()),
            pystray.Menu.SEPARATOR,
            item("❌ 退出程序", lambda: self.quit_app()),
        )

        self.tray = pystray.Icon("OmniCapture", img, "OmniCapture for Obsidian", menu)

        def run_tray():
            self.tray.run()

        tray_thread = threading.Thread(target=run_tray, daemon=True)
        tray_thread.start()

    def quit_app(self):
        # 托盘线程触发退出时投递给主线程，防止跨线程操作 Tk 崩溃
        self.action_queue.put("quit")

    def _shutdown_on_main_thread(self):
        if self.hotkey_listener:
            self.hotkey_listener.stop()
        if self._api_server:
            self._api_server.should_exit = True
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        if self.jot_window.is_visible():
            self.jot_window.hide(save_draft=False)
        if self.capture_tool.window:
            self.capture_tool.close()
        if self.settings_dialog and self.settings_dialog.is_visible():
            self.settings_dialog.close()
        PinImageWindow.close_all()
        ToastManager.close_all()
        if self.mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self.mutex_handle)
            except Exception:
                pass
            self.mutex_handle = None
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.start_api_server()
        self.start_global_hotkeys()
        self.create_tray_icon()
        print("\n========================================================")
        print("  OmniCapture for Obsidian 已常驻后台运行！")
        print("  - 快捷键 闪念速记: Alt + J (Windows 原生内核级无冲突)")
        print("  - 快捷键 截图标注: Alt + X (Windows 原生内核级无冲突)")
        print(f"  - Obsidian 库路径: {self.writer.vault_path}")
        print("========================================================\n")
        self.root.mainloop()


if __name__ == "__main__":
    mutex = acquire_single_instance_mutex()
    if mutex is None:
        print("[OmniCapture] 检测到已在后台运行实例，本次启动自动退出。")
        sys.exit(0)
    app = OmniCaptureApp(mutex_handle=mutex)
    app.run()
