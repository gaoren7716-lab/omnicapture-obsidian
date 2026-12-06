import io
import os
import sys
import json
import time
import base64
import shutil
import py_compile
import subprocess
import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
from PIL import Image, ImageDraw
import tkinter as tk

ROOT_DIR = Path(__file__).resolve().parent.parent
DESKTOP_DIR = ROOT_DIR / "desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

from obsidian_writer import ObsidianWriter, extract_inline_tags
import context_tracker
import translation_service
from ui_theme import ThemeManager, THEMES
from quick_jot import QuickJotWindow
from screen_capture import ScreenCaptureTool, OCRExtractDialog, TranslationDialog
from toast_hud import ToastManager
from pin_window import PinImageWindow
import settings_dialog


def make_test_image(w=400, h=200, color=(40, 120, 220)):
    img = Image.new("RGB", (w, h), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, w - 20, h - 20], outline=(255, 255, 255), width=3)
    return img


def make_temp_writer(tmp_dir: Path):
    vault = tmp_dir / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_dir / "config.json"
    cfg = {
        "obsidian_vault_path": str(vault),
        "daily_notes_folder": "每日闪记",
        "attachments_folder": "attachments",
        "inbox_folder": "收件箱",
        "save_mode": "daily_append",
        "daily_anchor_heading": "## 📥 每日闪念与素材捕捉",
        "theme": "dark",
        "server_host": "127.0.0.1",
        "server_port": 27123,
        "ai": {"enabled": False},
    }
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return ObsidianWriter(config_path=cfg_path), cfg_path, vault


class TestOmniCaptureFull(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="omni_test_"))
        self.orig_theme = ThemeManager.load_theme()["name"]

    def tearDown(self):
        # 确保不污染全局主题配置
        ThemeManager._current_theme = self.orig_theme
        ThemeManager.save_theme_preference(self.orig_theme)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # 1. 冷启动与 RapidOCR 懒加载性能测试
    def test_01_cold_start_and_lazy_ocr(self):
        code = (
            "import sys, time; sys.path.insert(0, r'" + str(DESKTOP_DIR) + "');"
            "t0 = time.perf_counter();"
            "import obsidian_writer, context_tracker, quick_jot, screen_capture, translation_service;"
            "dt = (time.perf_counter() - t0) * 1000;"
            "print(f'IMPORT_MS={dt:.2f}|OCR_OBJ={translation_service._rapid_ocr}')"
        )
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        out = res.stdout.strip()
        print("[Perf]", out)
        self.assertIn("OCR_OBJ=None", out)
        ms = float(out.split("IMPORT_MS=")[1].split("|")[0])
        self.assertLess(ms, 1000.0, f"模块冷导入应小于 1000ms，实际 {ms:.1f}ms")

    # 2. ObsidianWriter 全场景与边界测试
    def test_02_obsidian_writer_all_scenarios(self):
        writer, cfg_path, vault = make_temp_writer(self.tmp_dir)
        today_str = datetime.now().strftime("%Y-%m-%d")
        daily_file = vault / "每日闪记" / f"{today_str}.md"

        # A. 预置带 CRLF 与多章节结构的今日日记，验证锚点精准插入
        initial_md = (
            f"# {today_str} 日记\r\n\r\n"
            "## 📥 每日闪念与素材捕捉\r\n"
            "- 已有闪念一条\r\n\r\n"
            "## 🌙 晚间复盘\r\n"
            "- 今天的复盘不能被破坏\r\n"
        )
        daily_file.write_bytes(initial_md.encode("utf-8"))

        # B. 仅保存附件图片（不写日记）
        img = make_test_image(200, 120)
        res_img1 = writer.save_image_attachment(img, prefix="jot")
        res_img2 = writer.save_image_attachment(img, prefix="jot")
        self.assertNotEqual(res_img1["image"], res_img2["image"], "同秒保存应生成不重名文件")
        self.assertTrue(Path(res_img1["image"]).exists())
        self.assertTrue(Path(res_img2["image"]).exists())

        # C. 附带图片 + 划词引用 + 多行思考 + 上下文
        res_jot = writer.save_quick_jot(
            text="第一行想法\n第二行补充说明",
            tags=["灵感", "认知"],
            images=[res_img1["wikilink_target"]],
            quote="这是一段选中的原文\n第二行引用",
            context={"app": "Google Chrome", "title": "测试文章", "url": "https://example.com"},
        )
        self.assertEqual(res_jot["status"], "success")

        content = daily_file.read_text(encoding="utf-8")
        # 验证未发生“屏幕截图”双写
        self.assertEqual(content.count("### 📸"), 0, "闪记附带截图不应额外写入一条屏幕截图日记")
        # 验证锚点位于晚间复盘之前
        pos_jot = content.find("第一行想法")
        pos_review = content.find("## 🌙 晚间复盘")
        self.assertGreater(pos_jot, 0)
        self.assertGreater(pos_review, pos_jot, "新闪记必须插在下一个二级标题之前")
        self.assertIn("- 今天的复盘不能被破坏", content)
        self.assertIn(f"![[{res_img1['wikilink_target']}]]", content)
        self.assertIn("> [!quote] 选中文本摘录", content)

        # D. #待办 标签与 '- ' 开头转 '- [ ]'
        writer.save_quick_jot(text="- 核对本周选题\n整理资料清单", tags=["待办"])
        content2 = daily_file.read_text(encoding="utf-8")
        self.assertIn("- [ ] 核对本周选题", content2)
        self.assertIn("- [ ] 整理资料清单", content2)

        # E. Web clip / Screenshot / OCR / Translation / Full article
        writer.save_web_clip("网页摘录测试", comment="很有启发", url="https://x.com", title="X Post")
        writer.save_screenshot(img, note="测试截屏")
        writer.save_ocr_text(img, "OCR 提取文本测试")
        writer.save_translation(
            img,
            "Hello world",
            "你好世界",
            ai_data={"summary": "问候", "key_points": ["要点1"], "tags": ["双语"], "wikilinks": ["示例主题"]},
        )
        art_res = writer.save_full_article("测试/非法:字符*标题", "https://example.com/a", "正文内容")
        self.assertTrue(Path(art_res["file"]).exists())

        final_md = daily_file.read_text(encoding="utf-8")
        for expected in ["网页摘录测试", "### 📸", "OCR 提取文本测试", "你好世界", "[!tip] 🤖 AI 智能提炼与管理"]:
            self.assertIn(expected, final_md)

    # 3. context_tracker 与系统剪贴板安全性测试
    def test_03_context_tracker_and_clipboard(self):
        ctx = context_tracker.get_foreground_context()
        self.assertIn("app", ctx)
        self.assertIn("pid", ctx)

        # 验证 exclude_pid 命中时不阻塞
        t0 = time.perf_counter()
        res_self = context_tracker.capture_selected_text(exclude_pid=ctx["pid"] if ctx["pid"] else None)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertLess(elapsed_ms, 150.0)
        if ctx["pid"]:
            self.assertEqual(res_self, "")

        # 验证 has_clipboard_image 毫秒级返回
        t1 = time.perf_counter()
        _ = context_tracker.has_clipboard_image()
        self.assertLess((time.perf_counter() - t1) * 1000, 10.0)

        # 保存原剪贴板文本并测试 set/get 往返
        orig_clip = context_tracker.get_clipboard_text()
        try:
            sentinel = "OmniCapture_Clipboard_Roundtrip_Test_123"
            ok = context_tracker.set_clipboard_text(sentinel)
            self.assertTrue(ok)
            self.assertEqual(context_tracker.get_clipboard_text(), sentinel)
        finally:
            if orig_clip is not None:
                context_tracker.set_clipboard_text(orig_clip)

    # 4. QuickJotWindow 真 GUI 全状态 + 右上角关闭按钮位置与交互测试
    def test_04_quick_jot_gui_and_top_right_close(self):
        writer, _, vault = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            jot = QuickJotWindow(root, writer=writer)

            def assert_top_right_close(stage_name: str):
                root.update_idletasks()
                root.update()
                self.assertTrue(jot.is_visible(), f"[{stage_name}] 窗口应可见")
                btn = jot.close_btn
                self.assertEqual(btn.winfo_exists(), 1, f"[{stage_name}] 关闭按钮必须存在")
                self.assertEqual(btn.winfo_ismapped(), 1, f"[{stage_name}] 关闭按钮必须已映射显示")
                self.assertGreaterEqual(btn.winfo_width(), 24, f"[{stage_name}] 关闭按钮宽度过小")
                self.assertGreaterEqual(btn.winfo_height(), 24, f"[{stage_name}] 关闭按钮高度过小")

                win_x = jot.window.winfo_x()
                win_y = jot.window.winfo_y()
                win_w = jot.window.winfo_width()
                btn_x = btn.winfo_rootx()
                btn_y = btn.winfo_rooty()
                btn_right = btn_x + btn.winfo_width()
                theme_right = jot.theme_btn.winfo_rootx() + jot.theme_btn.winfo_width()

                self.assertGreater(btn_x, theme_right - 2, f"[{stage_name}] 关闭按钮必须在主题切换按钮右侧")
                self.assertLessEqual(btn_right, win_x + win_w, f"[{stage_name}] 关闭按钮不可超出窗口右边缘")
                self.assertLess(btn_y - win_y, 50, f"[{stage_name}] 关闭按钮必须位于窗口顶部右上角")

            # 状态 1: 纯打字态
            with patch("quick_jot.has_clipboard_image", return_value=False):
                jot.show()
            assert_top_right_close("纯打字态")

            # 状态 2: 点击右上角关闭按钮销毁
            jot.close_btn.event_generate("<ButtonPress-1>", x=14, y=14)
            jot.close_btn.event_generate("<ButtonRelease-1>", x=14, y=14)
            root.update()
            self.assertFalse(jot.is_visible(), "点击右上角关闭按钮后窗口必须关闭")

            # 状态 3: 超长划词 + 超长来源标题 + 附带剪贴板图片 + 深浅切换
            long_quote = "这是一段超长的划词引用内容，" * 15
            long_title = "非常非常长的网页标题不会被截断或挤掉右上角关闭按钮——2026年深度研究报告完整版"
            fake_img = make_test_image(120, 80)
            with patch("quick_jot.has_clipboard_image", return_value=True), \
                 patch("quick_jot.check_clipboard_image", return_value=fake_img):
                jot.show(quote=long_quote, context={"app": "Google Chrome", "title": long_title})

            assert_top_right_close("超长划词+超长标题+附图态(深色)")
            self.assertIsNotNone(jot.clip_pill)
            self.assertIsNotNone(jot.quote_frame)

            # 切换浅色主题再检关闭按钮
            jot.toggle_theme()
            assert_top_right_close("浅色模式切换后")

            # 状态 4: 点击“移除引用”动态收缩窗口再检关闭按钮
            h_before = jot.window.winfo_height()
            jot._remove_quote()
            assert_top_right_close("移除引用收缩后")
            h_after = jot.window.winfo_height()
            self.assertLess(h_after, h_before, "移除引用后窗口高度应收缩")

            # 状态 4b: 窗口拖拽防出界校验
            jot.window.geometry("+5000+-200")
            root.update_idletasks()
            jot._relayout_window(center_initial=False)
            root.update_idletasks()
            self.assertLessEqual(jot.window.winfo_x(), jot.window.winfo_screenwidth() - 80)
            self.assertGreaterEqual(jot.window.winfo_y(), 0)
            assert_top_right_close("越界回归后")

            # 状态 5: 手动 Ctrl+V 贴图，不得向 text_input 插入伪文字
            jot.pasted_image = None
            with patch("quick_jot.has_clipboard_image", return_value=True), \
                 patch("quick_jot.check_clipboard_image", return_value=fake_img):
                res = jot._on_manual_paste()
            self.assertEqual(res, "break")
            self.assertIsNotNone(jot.pasted_image)
            self.assertEqual(jot.text_input.get("1.0", tk.END).strip(), "", "Ctrl+V贴图不应往输入框写占位文字")

            # 状态 6: 提交保存（含标签、后台写盘、防连点）
            jot.toggle_tag("待办")
            jot.text_input.insert("1.0", "验证右上角关闭和异步保存")
            jot.submit()
            jot.submit()  # 连续第二次调用应被 _is_submitting 拦截
            deadline = time.time() + 3.0
            while jot.is_visible() and time.time() < deadline:
                root.update()
                time.sleep(0.02)
            self.assertFalse(jot.is_visible(), "异步提交完成后窗口应自动关闭")

            today_str = datetime.now().strftime("%Y-%m-%d")
            md_text = (vault / "每日闪记" / f"{today_str}.md").read_text(encoding="utf-8")
            self.assertEqual(md_text.count("验证右上角关闭和异步保存"), 1, "防重入锁应阻止重复写入")
            self.assertEqual(md_text.count("### 📸"), 0, "闪记附带图片不应双写屏幕截图块")
            self.assertIn("- [ ] 验证右上角关闭和异步保存", md_text)
        finally:
            ToastManager.close_all()
            root.destroy()

    # 5. ScreenCaptureTool + OCRExtractDialog + TranslationDialog 性能与边界测试
    def test_05_screen_capture_perf_and_dialogs(self):
        writer, _, vault = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            tool = ScreenCaptureTool(root, writer=writer)
            big_img = make_test_image(1280, 720, (30, 60, 90))

            # A. 重复调用 start() 防重入
            tool.start(test_image=big_img)
            first_win = tool.window
            tool.start(test_image=big_img)
            self.assertNotEqual(tool.window, first_win)
            self.assertEqual(first_win.winfo_exists(), 0, "旧全屏窗必须被销毁")
            root.update()

            # B. 验证全屏右上角常驻退出按钮
            self.assertTrue(tool.exit_pill_frame.winfo_ismapped())
            ex_x = tool.exit_pill_frame.winfo_rootx()
            ex_y = tool.exit_pill_frame.winfo_rooty()
            self.assertGreater(ex_x, 1280 - 260)
            self.assertLess(ex_y, 50)

            # C. 200 次连续框选拖拽压测
            class FakeEvt:
                def __init__(self, x, y):
                    self.x = x
                    self.y = y

            tool.on_mouse_down(FakeEvt(100, 100))
            t0 = time.perf_counter()
            for i in range(1, 201):
                tool.on_mouse_drag(FakeEvt(120 + i * 3, 120 + i * 2))
            root.update_idletasks()
            avg_ms = ((time.perf_counter() - t0) * 1000) / 200.0
            print(f"[Perf] ScreenCapture 200-frame drag avg: {avg_ms:.3f} ms/frame")
            self.assertLess(avg_ms, 10.0, f"框选拖拽单帧耗时过高: {avg_ms:.2f}ms")

            tool.on_mouse_up(FakeEvt(700, 500))
            root.update()
            self.assertEqual(tool.crop_box, (100, 100, 700, 500))
            self.assertIsNotNone(tool.toolbar_frame)
            self.assertTrue(tool.toolbar_frame.winfo_ismapped())

            # 验证工具条位置在屏幕内
            tb_x = tool.toolbar_frame.winfo_rootx()
            tb_y = tool.toolbar_frame.winfo_rooty()
            self.assertGreaterEqual(tb_x, 0)
            self.assertLessEqual(tb_x + tool.toolbar_frame.winfo_width(), 1280)
            self.assertGreaterEqual(tb_y, 0)
            self.assertLessEqual(tb_y + tool.toolbar_frame.winfo_height(), 720)

            # D. 选区外点击不得开始绘制，选区内绘制矩形/箭头/马赛克及 Undo
            tool.select_tool("rect")
            tool.on_mouse_down(FakeEvt(10, 10))  # 选区外
            self.assertFalse(tool._is_drawing)

            tool.on_mouse_down(FakeEvt(150, 150))
            tool.on_mouse_drag(FakeEvt(250, 220))
            tool.on_mouse_up(FakeEvt(250, 220))
            tool.select_tool("arrow")
            tool.on_mouse_down(FakeEvt(200, 200))
            tool.on_mouse_up(FakeEvt(350, 300))
            tool.select_tool("mosaic")
            tool.on_mouse_down(FakeEvt(300, 300))
            tool.on_mouse_up(FakeEvt(380, 360))
            self.assertEqual(len(tool.drawing_layers), 3)

            tool.undo()
            self.assertEqual(len(tool.drawing_layers), 2)
            annotated = tool.get_annotated_image()
            self.assertEqual(annotated.size, (600, 400))

            # E. 点击全屏右上角退出按钮立即关闭
            tool.exit_pill_btn.event_generate("<Button-1>", x=10, y=10)
            root.update()
            self.assertIsNone(tool.window, "点击全屏右上角退出按钮必须关闭遮罩")

            # E2. 极端右下角选区，工具条自动向上翻转且不超出屏幕
            tool.start(test_image=big_img)
            root.update()
            tool.on_mouse_down(FakeEvt(1000, 620))
            tool.on_mouse_drag(FakeEvt(1270, 715))
            tool.on_mouse_up(FakeEvt(1270, 715))
            root.update()
            self.assertIsNotNone(tool.toolbar_frame)
            self.assertLessEqual(
                tool.toolbar_frame.winfo_rooty() + tool.toolbar_frame.winfo_height(),
                720,
                "底部极限选区时工具条必须上翻不溢出",
            )
            tool.close()

            # F. OCRExtractDialog 与 TranslationDialog 完整闭环 + 中途快速关闭安全测试
            def fast_ocr(img):
                return "OCR Completed Text"

            def slow_ocr(img):
                time.sleep(0.12)
                return "Delayed OCR Output"

            def slow_ocr_trans(img):
                time.sleep(0.12)
                return {"original": "Delayed EN", "translated": "延迟中文"}

            with patch.object(translation_service.TranslationService, "ocr_image", side_effect=fast_ocr):
                ocr_full = OCRExtractDialog(root, make_test_image(200, 100), writer)
                deadline = time.time() + 2.0
                while "OCR Completed Text" not in ocr_full.txt_content.get("1.0", tk.END) and time.time() < deadline:
                    root.update()
                    time.sleep(0.02)
                self.assertIn("OCR Completed Text", ocr_full.txt_content.get("1.0", tk.END))
                ocr_full.save_to_obsidian()
                deadline = time.time() + 2.5
                while not ocr_full._closed and time.time() < deadline:
                    root.update()
                    time.sleep(0.03)
                self.assertTrue(ocr_full._closed, "OCR 弹窗保存完成后应自动安全关闭")

            with patch.object(translation_service.TranslationService, "ocr_image", side_effect=slow_ocr):
                ocr_dlg = OCRExtractDialog(root, make_test_image(200, 100), writer)
                root.update()
                self.assertEqual(ocr_dlg.close_btn.winfo_exists(), 1)
                self.assertGreater(
                    ocr_dlg.close_btn.winfo_rootx(),
                    ocr_dlg.theme_btn.winfo_rootx(),
                    "OCR 弹窗关闭按钮必须在右上角",
                )
                # 后台未结束前立刻点右上角关闭
                ocr_dlg.close_btn.event_generate("<ButtonPress-1>", x=14, y=14)
                ocr_dlg.close_btn.event_generate("<ButtonRelease-1>", x=14, y=14)
                root.update()
                time.sleep(0.22)
                root.update()

            with patch.object(translation_service.TranslationService, "ocr_and_translate", side_effect=slow_ocr_trans):
                trans_dlg = TranslationDialog(root, make_test_image(200, 100), writer)
                root.update()
                self.assertEqual(trans_dlg.close_btn.winfo_exists(), 1)
                self.assertGreater(
                    trans_dlg.close_btn.winfo_rootx(),
                    trans_dlg.theme_btn.winfo_rootx(),
                    "翻译弹窗关闭按钮必须在右上角",
                )
                trans_dlg.close_btn.event_generate("<ButtonPress-1>", x=14, y=14)
                trans_dlg.close_btn.event_generate("<ButtonRelease-1>", x=14, y=14)
                root.update()
                time.sleep(0.22)
                root.update()
        finally:
            ToastManager.close_all()
            root.destroy()

    # 6. FastAPI 接口、Manifest 权限与全量语法检查
    def test_06_api_manifest_and_compile(self):
        # A. 全量 py_compile
        for py_file in sorted(DESKTOP_DIR.glob("*.py")):
            py_compile.compile(str(py_file), doraise=True)

        # B. extension/manifest.json 检查
        manifest_path = ROOT_DIR / "extension" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIn("scripting", manifest.get("permissions", []))

        # C. 真实 uvicorn + requests 端到端 HTTP 隔离测试（不依赖 httpx）
        import socket
        import threading
        import requests
        import uvicorn
        import api_server

        writer, _, vault = make_temp_writer(self.tmp_dir)
        orig_writer = api_server.writer
        api_server.writer = writer

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        free_port = sock.getsockname()[1]
        sock.close()

        config = uvicorn.Config(api_server.app, host="127.0.0.1", port=free_port, log_level="error")
        server = uvicorn.Server(config)
        t = threading.Thread(target=server.run, daemon=True)
        t.start()

        base_url = f"http://127.0.0.1:{free_port}"
        try:
            for _ in range(40):
                try:
                    r = requests.get(f"{base_url}/api/health", timeout=0.5)
                    if r.status_code == 200:
                        break
                except Exception:
                    time.sleep(0.05)

            r_health = requests.get(f"{base_url}/api/health", timeout=2)
            self.assertEqual(r_health.status_code, 200)
            self.assertEqual(r_health.json()["status"], "online")

            r_jot = requests.post(
                f"{base_url}/api/quick_jot",
                json={
                    "text": "API 测试闪念",
                    "tags": ["灵感"],
                    "quote": "API 引用片段",
                    "context": {"app": "Chrome", "title": "API 页面"},
                },
                timeout=2,
            )
            self.assertEqual(r_jot.status_code, 200)

            r_clip = requests.post(
                f"{base_url}/api/clip/text",
                json={"text": "API 划词测试", "comment": "批注", "url": "https://a.com", "title": "A"},
                timeout=2,
            )
            self.assertEqual(r_clip.status_code, 200)

            buf = io.BytesIO()
            make_test_image(60, 40).save(buf, format="PNG")
            b64_img = base64.b64encode(buf.getvalue()).decode("ascii")
            r_img = requests.post(f"{base_url}/api/clip/image", json={"image_base64": b64_img, "note": "API图"}, timeout=2)
            self.assertEqual(r_img.status_code, 200)

            r_full = requests.post(
                f"{base_url}/api/clip/full",
                json={"title": "API文章", "url": "https://a.com/full", "content": "全文测试内容"},
                timeout=2,
            )
            self.assertEqual(r_full.status_code, 200)

            today_str = datetime.now().strftime("%Y-%m-%d")
            md = (vault / "每日闪记" / f"{today_str}.md").read_text(encoding="utf-8")
            self.assertIn("API 测试闪念", md)
            self.assertIn("API 引用片段", md)
            self.assertIn("API 划词测试", md)
            self.assertTrue(Path(r_full.json()["file"]).exists())
        finally:
            server.should_exit = True
            t.join(timeout=2)
            api_server.writer = orig_writer

    # 7. ToastManager 跨线程无焦点 HUD 测试
    def test_07_toast_hud_cross_thread(self):
        import threading
        root = tk.Tk()
        root.withdraw()
        try:
            ToastManager.close_all()
            ToastManager._polling = False
            ToastManager.init(root)

            t = threading.Thread(target=lambda: ToastManager.show("后台线程测试提示", "info", duration_ms=150), daemon=True)
            t.start()
            t.join(timeout=1)

            deadline = time.time() + 1.5
            while ToastManager._current_win is None and time.time() < deadline:
                root.update()
                time.sleep(0.02)

            self.assertIsNotNone(ToastManager._current_win, "Toast 应该已渲染")
            self.assertEqual(ToastManager._current_win.winfo_exists(), 1)

            # 等待自动销毁
            deadline2 = time.time() + 1.5
            while ToastManager._current_win is not None and time.time() < deadline2:
                root.update()
                time.sleep(0.02)
            self.assertIsNone(ToastManager._current_win, "Toast 超时后应自动销毁")
        finally:
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

    # 8. PinImageWindow 屏幕贴图全交互 + 右上角关闭按钮测试
    def test_08_pin_image_window_full(self):
        writer, _, vault = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            PinImageWindow.close_all()
            pin_img = make_test_image(240, 160, (120, 40, 180))
            pin = PinImageWindow(root, pin_img, writer=writer, x=120, y=100)
            root.update_idletasks()
            root.update()

            self.assertEqual(pin.close_btn.winfo_exists(), 1)
            self.assertEqual(pin.close_btn.winfo_ismapped(), 1)
            btn_right = pin.close_btn.winfo_rootx() + pin.close_btn.winfo_width()
            win_right = pin.window.winfo_rootx() + pin.window.winfo_width()
            self.assertLessEqual(btn_right, win_right)
            self.assertGreater(pin.close_btn.winfo_rootx(), pin.window.winfo_rootx() + 120)

            # 放大 / 缩小 / 透明度调节
            w0 = pin.cur_w
            pin.set_scale(1.5)
            root.update()
            self.assertGreater(pin.cur_w, w0)

            pin.set_scale(0.5)
            root.update()
            self.assertLess(pin.cur_w, w0)

            pin.set_alpha(0.6)
            self.assertAlmostEqual(pin.alpha, 0.6, places=2)

            # 点击右上角关闭按钮销毁
            pin.close_btn.event_generate("<ButtonPress-1>", x=12, y=12)
            pin.close_btn.event_generate("<ButtonRelease-1>", x=12, y=12)
            root.update()
            self.assertTrue(pin._closed)
            self.assertEqual(len(PinImageWindow._active_pins), 0)
        finally:
            PinImageWindow.close_all()
            root.destroy()

    # 9. QuickJotWindow 2.0 新特性：草稿恢复、多图、内联#标签、/todo、独立卡片、AI与今日抽屉
    def test_09_quick_jot_v2_features(self):
        writer, _, vault = make_temp_writer(self.tmp_dir)
        # 验证内联标签提取不误匹配标题与 URL
        extracted = extract_inline_tags("这是一条思考 #效率工具 还有 https://a.com/#anchor 和 #AI写作")
        self.assertEqual(extracted, ["效率工具", "AI写作"])

        root = tk.Tk()
        root.withdraw()
        try:
            ToastManager.init(root)
            jot = QuickJotWindow(root, writer=writer)

            # A. 写一半按 Esc 关闭，验证草稿暂存与下次恢复
            with patch("quick_jot.has_clipboard_image", return_value=False):
                jot.show()
                jot.text_input.insert("1.0", "未写完的草稿内容 #深度思考")
                jot.toggle_tag("灵感")
                jot.hide(save_draft=True)

                jot.show()
                root.update()
                self.assertIn("未写完的草稿内容 #深度思考", jot.text_input.get("1.0", tk.END))
                self.assertIn("灵感", jot.selected_tags)

            # B. 连续两次 Ctrl+V 贴多图
            img1 = make_test_image(100, 80, (10, 20, 30))
            img2 = make_test_image(120, 90, (40, 50, 60))
            with patch("quick_jot.has_clipboard_image", return_value=True), \
                 patch("quick_jot.check_clipboard_image", side_effect=[img1, img2]):
                jot._on_manual_paste()
                jot._on_manual_paste()
            self.assertEqual(len(jot.pasted_images), 2)
            self.assertIn("2 张截图", jot.clip_pill.text)

            # C. 切换独立卡片 + AI 提炼模式并提交
            jot.toggle_save_target()
            jot.toggle_ai_mode()
            self.assertEqual(jot.save_target, "card")
            self.assertTrue(jot.use_ai)

            fake_ai = {"summary": "AI精炼测试", "key_points": ["洞察1"], "tags": ["AI总结"], "wikilinks": ["知识卡片"]}
            with patch("ai_service.AIService.analyze_content", return_value=fake_ai):
                jot.submit()
                deadline = time.time() + 3.0
                while jot.is_visible() and time.time() < deadline:
                    root.update()
                    time.sleep(0.02)
            self.assertFalse(jot.is_visible())

            inbox_files = list((vault / "收件箱").glob("*.md"))
            self.assertEqual(len(inbox_files), 1, "卡片模式应在收件箱生成独立 md 文件")
            card_txt = inbox_files[0].read_text(encoding="utf-8")
            self.assertIn("AI精炼测试", card_txt)
            self.assertIn("[[知识卡片]]", card_txt)
            self.assertIn("深度思考", card_txt)

            # D. 验证 /todo 指令与展开“今日历史抽屉”时右上角关闭按钮依然完好
            writer.save_quick_jot("/todo 完成V4全量验证 #效率")
            today_str = datetime.now().strftime("%Y-%m-%d")
            daily_txt = (vault / "每日闪记" / f"{today_str}.md").read_text(encoding="utf-8")
            self.assertIn("- [ ] 完成V4全量验证 #效率", daily_txt)

            with patch("quick_jot.has_clipboard_image", return_value=False):
                jot.show()
                jot.toggle_history_drawer()
                root.update()
                self.assertIsNotNone(jot.history_frame)
                self.assertEqual(jot.close_btn.winfo_exists(), 1)
                self.assertEqual(jot.close_btn.winfo_ismapped(), 1)
                self.assertGreater(jot.close_btn.winfo_rootx(), jot.theme_btn.winfo_rootx())
                jot._clear_input()
                jot.hide(save_draft=False)
        finally:
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

    # 10. ScreenCaptureTool 选区微调、色板、序号、文字标注与 📌 贴图测试
    def test_10_screen_capture_pro_annotations_and_pin(self):
        writer, _, vault = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            ToastManager.init(root)
            PinImageWindow.close_all()
            tool = ScreenCaptureTool(root, writer=writer)
            big_img = make_test_image(1280, 720, (25, 35, 50))
            tool.start(test_image=big_img)
            root.update()

            class FakeEvt:
                def __init__(self, x, y):
                    self.x = x
                    self.y = y

            # 框选 100,100 -> 500,400
            tool.on_mouse_down(FakeEvt(100, 100))
            tool.on_mouse_drag(FakeEvt(500, 400))
            tool.on_mouse_up(FakeEvt(500, 400))
            root.update()
            self.assertEqual(tool.crop_box, (100, 100, 500, 400))

            # 微调手柄：拖动 se 角 (500,400) -> (560,440)
            tool.on_mouse_down(FakeEvt(500, 400))
            tool.on_mouse_drag(FakeEvt(560, 440))
            tool.on_mouse_up(FakeEvt(560, 440))
            self.assertEqual(tool.crop_box, (100, 100, 560, 440))

            # 整体拖动选区 (+20, +30)
            tool.on_mouse_down(FakeEvt(250, 250))
            tool.on_mouse_drag(FakeEvt(270, 280))
            tool.on_mouse_up(FakeEvt(270, 280))
            self.assertEqual(tool.crop_box, (120, 130, 580, 470))

            # 切换色板到蓝色并添加 ① 序号 1、2 与 Undo 后继续添加序号
            tool.select_color("#0A84FF")
            tool.select_tool("step")
            tool.on_mouse_down(FakeEvt(200, 200))
            tool.on_mouse_down(FakeEvt(240, 240))
            self.assertEqual(len(tool.drawing_layers), 2)
            tool.undo()
            self.assertEqual(tool._step_counter, 2)
            tool.on_mouse_down(FakeEvt(260, 260))
            self.assertEqual(tool.drawing_layers[-1][3], 2)

            # T 文字工具：打开输入框按 Return 提交不关闭截图
            tool.select_tool("text")
            tool.on_mouse_down(FakeEvt(300, 300))
            root.update()
            self.assertIsNotNone(tool._text_entry)
            tool._text_entry.focus_force()
            tool._text_entry.insert(0, "测试标注文字")
            tool._text_entry.event_generate("<Return>")
            root.update()
            if tool._text_entry is not None:
                # 若无交互桌面时 Tk 阻止合成键盘焦点事件，直接测试绑定的提交回调
                tool._commit_text_entry()
                root.update()
            self.assertIsNone(tool._text_entry)
            self.assertIsNotNone(tool.window, "提交文字不应关闭全屏截图")
            self.assertEqual(tool.drawing_layers[-1][0], "text")
            self.assertEqual(tool.drawing_layers[-1][3], "测试标注文字")

            out_img = tool.get_annotated_image()
            self.assertEqual(out_img.size, (460, 340))

            # 一键 📌 贴图
            pin = tool.pin_to_screen()
            root.update()
            self.assertIsNone(tool.window, "转贴图后全屏遮罩必须关闭")
            self.assertEqual(len(PinImageWindow._active_pins), 1)
            self.assertEqual(pin.close_btn.winfo_exists(), 1)
            pin.close()
        finally:
            PinImageWindow.close_all()
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

    # 11. SettingsDialog 与 Windows 开机自启隔离测试
    def test_11_settings_dialog_and_autostart(self):
        writer, cfg_path, vault = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            ToastManager.init(root)
            with patch("settings_dialog.is_autostart_enabled", return_value=False), \
                 patch("settings_dialog.set_autostart", return_value=True) as mock_auto:
                dlg = settings_dialog.SettingsDialog(root, writer)
                root.update_idletasks()
                root.update()

                self.assertTrue(dlg.is_visible())
                self.assertEqual(dlg.close_btn.winfo_exists(), 1)
                self.assertEqual(dlg.close_btn.winfo_ismapped(), 1)
                self.assertGreater(dlg.close_btn.winfo_rootx(), dlg.title_lbl.winfo_rootx() + 100)

                dlg.var_daily.set("每日测试归档")
                dlg.var_autostart.set(True)
                dlg.save_settings()
                root.update()

                self.assertFalse(dlg.is_visible())
                mock_auto.assert_called_once_with(True)
                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["daily_notes_folder"], "每日测试归档")
        finally:
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
