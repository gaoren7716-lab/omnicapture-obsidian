import os
import time
import ctypes
from ctypes import wintypes
from PIL import ImageGrab, Image

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


def _open_clipboard_with_retry(retries: int = 3, delay: float = 0.015) -> bool:
    """带短重试的安全打开系统剪贴板，防止其他应用短暂占用导致异常"""
    import win32clipboard

    for i in range(retries):
        try:
            win32clipboard.OpenClipboard()
            return True
        except Exception:
            if i < retries - 1:
                time.sleep(delay)
    return False


def get_clipboard_text() -> str | None:
    """安全读取剪贴板中的纯文本；无文本或读取失败返回 None"""
    try:
        import win32clipboard
    except ImportError:
        return None

    if not _open_clipboard_with_retry():
        return None
    try:
        if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            data = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
            return data if isinstance(data, str) else None
    except Exception:
        pass
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass
    return None


def set_clipboard_text(text: str) -> bool:
    """安全写入纯文本到系统剪贴板（保证 CloseClipboard 必然执行）"""
    try:
        import win32clipboard
    except ImportError:
        return False

    if not _open_clipboard_with_retry():
        return False
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text or "")
        return True
    except Exception:
        return False
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass


def set_clipboard_dib(dib_bytes: bytes) -> bool:
    """安全写入 DIB 位图字节流到系统剪贴板（保证 CloseClipboard 必然执行）"""
    try:
        import win32clipboard
    except ImportError:
        return False

    if not _open_clipboard_with_retry():
        return False
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib_bytes)
        return True
    except Exception:
        return False
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass


def has_clipboard_image() -> bool:
    """毫秒级判断当前剪贴板是否包含位图格式 (<0.1ms，绝不阻塞主线程)"""
    try:
        import win32clipboard
        return bool(win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_DIB))
    except Exception:
        return False


def check_clipboard_image() -> Image.Image | None:
    """仅当剪贴板确有图像格式时才抓取图像，避免大文本/文件列表卡顿主线程"""
    if not has_clipboard_image():
        return None
    try:
        im = ImageGrab.grabclipboard()
        if isinstance(im, Image.Image):
            return im
    except Exception:
        pass
    return None


def get_process_name_by_pid(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h_proc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        res = kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size))
        if res:
            return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(h_proc)
    return ""


def get_foreground_context() -> dict:
    """获取当前处于焦点的窗口标题、应用程序名称与 PID"""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return {"app": "系统桌面", "title": "", "raw": "", "hwnd": 0, "pid": 0}

    length = user32.GetWindowTextLengthW(hwnd)
    if length > 0:
        buff = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buff, length + 1)
        raw_title = buff.value.strip()
    else:
        raw_title = ""

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = get_process_name_by_pid(pid.value).lower()

    # 应用别名与标题智能清洗
    app_map = {
        "chrome.exe": "Google Chrome",
        "msedge.exe": "Microsoft Edge",
        "brave.exe": "Brave",
        "firefox.exe": "Firefox",
        "code.exe": "VS Code",
        "cursor.exe": "Cursor",
        "antigravity.exe": "Antigravity",
        "obsidian.exe": "Obsidian",
        "wechat.exe": "微信",
        "weixin.exe": "微信",
        "qq.exe": "QQ",
        "feishu.exe": "飞书",
        "lark.exe": "Lark",
        "dingtalk.exe": "钉钉",
        "wps.exe": "WPS Office",
        "winword.exe": "Microsoft Word",
        "excel.exe": "Microsoft Excel",
        "powerpnt.exe": "PowerPoint",
        "notion.exe": "Notion",
        "typora.exe": "Typora",
        "acrobat.exe": "Adobe Acrobat",
        "foxitreader.exe": "福昕阅读器",
        "windowsterminal.exe": "Windows 终端",
        "notepad.exe": "记事本",
        "explorer.exe": "文件资源管理器",
    }

    app_name = app_map.get(proc_name, proc_name.replace(".exe", "").capitalize() if proc_name else "应用程序")
    clean_title = raw_title

    for suffix in [
        " - Google Chrome",
        " - 个人 - Microsoft Edge",
        " - Microsoft Edge",
        " - Brave",
        " - Mozilla Firefox",
        " - Visual Studio Code",
        " - Cursor",
        " - Antigravity",
        " - 微信",
        " - WPS Office",
        " - 记事本",
    ]:
        if clean_title.endswith(suffix):
            clean_title = clean_title[:-len(suffix)].strip()
            break

    return {
        "app": app_name,
        "title": clean_title,
        "raw": raw_title,
        "hwnd": hwnd,
        "pid": pid.value,
        "proc": proc_name,
    }


def _get_window_class_name(hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(128)
        if user32.GetClassNameW(hwnd, buf, 128) > 0:
            return buf.value
    except Exception:
        pass
    return ""


def capture_selected_text(exclude_pid: int = None, fg_context: dict = None) -> str:
    """
    通过剪贴板序列号感知机制，极速零侵入探测前台选区文本。
    若前台为桌面/任务栏/空窗口/自身进程则 0ms 跳过；有选区约 13ms 命中即返，无选区最多等待 ~30ms。
    """
    try:
        import win32clipboard  # noqa: F401
    except ImportError:
        return ""

    if fg_context is not None:
        hwnd = fg_context.get("hwnd", 0)
        fg_pid_val = fg_context.get("pid", 0)
        proc = fg_context.get("proc", "")
        title = fg_context.get("raw", "")
        if not hwnd or (exclude_pid is not None and fg_pid_val == exclude_pid):
            return ""
        if proc == "explorer.exe" and title in ("", "Program Manager"):
            return ""
    else:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        if exclude_pid is not None:
            fg_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
            if fg_pid.value == exclude_pid:
                return ""

    # 桌面和任务栏类名直接 0ms 跳过，绝不发送 Ctrl+C
    cls_name = _get_window_class_name(hwnd)
    if cls_name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        return ""

    # 仅在剪贴板当前没有位图时备份纯文本，避免破坏图片或开销过大
    prev_text = None
    if not has_clipboard_image():
        prev_text = get_clipboard_text()

    seq_before = user32.GetClipboardSequenceNumber()

    VK_MENU = 0x12
    VK_LMENU = 0xA4
    VK_RMENU = 0xA5
    VK_CONTROL = 0x11
    VK_C = 0x43
    KEYEVENTF_KEYUP = 0x0002

    ctrl_pressed = False
    c_pressed = False
    try:
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_LMENU, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_RMENU, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.005)

        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        ctrl_pressed = True
        user32.keybd_event(VK_C, 0, 0, 0)
        c_pressed = True
        time.sleep(0.003)
    finally:
        if c_pressed:
            user32.keybd_event(VK_C, 0, KEYEVENTF_KEYUP, 0)
        if ctrl_pressed:
            user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)

    # 增量轮询剪贴板序列号变化（5ms 步进最多 ~25ms，命中立即返回）
    seq_changed = False
    for _ in range(5):
        time.sleep(0.005)
        if user32.GetClipboardSequenceNumber() != seq_before:
            seq_changed = True
            break

    if not seq_changed:
        return ""

    selected = get_clipboard_text()
    if prev_text is not None:
        set_clipboard_text(prev_text)

    if selected and selected.strip():
        return selected.strip()
    return ""
