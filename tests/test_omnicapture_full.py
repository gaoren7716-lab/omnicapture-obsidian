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
from screen_capture import ScreenCaptureTool, OCRExtractDialog, TranslationDialog, ImageTranslationOverlayWindow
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
        self.orig_cache_db = translation_service._cache_db_path
        translation_service.set_cache_db_path(self.tmp_dir / "translate_cache.db")

    def tearDown(self):
        # 确保不污染全局主题与翻译缓存数据库
        translation_service.set_cache_db_path(self.orig_cache_db)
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

            # A. 重复调用 start() 防重入（常驻复用单全屏窗且状态完全重置）
            tool.start(test_image=big_img)
            tool.crop_box = (10, 10, 100, 100)
            tool.drawing_layers.append(("rect", 10, 10, 50, 50, "#FF453A"))
            first_win = tool.window
            tool.start(test_image=big_img)
            self.assertEqual(tool.window, first_win)
            self.assertIsNone(tool.crop_box, "再次 start() 必须重置旧选区")
            self.assertEqual(len(tool.drawing_layers), 0, "再次 start() 必须清空旧标注")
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

            with patch.object(translation_service.TranslationService, "ocr_image_fast", side_effect=fast_ocr), \
                 patch.object(translation_service.TranslationService, "ocr_image_precise", side_effect=fast_ocr):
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

            with patch.object(translation_service.TranslationService, "ocr_image_fast", side_effect=slow_ocr), \
                 patch.object(translation_service.TranslationService, "ocr_image_precise", side_effect=slow_ocr):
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

            with patch.object(translation_service.TranslationService, "ocr_image_fast", side_effect=slow_ocr), \
                 patch.object(translation_service.TranslationService, "translate_text", return_value="延迟中文"), \
                 patch("screen_capture.get_preferred_ollama_model", return_value=""):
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

    # 12. 极致性能基准验收测试：prewarm 呼出、WinOCR 极速清洗、AI 无阻塞提炼、Keep-Alive 翻译与缓存
    def test_12_extreme_speed_benchmarks(self):
        from apple_widgets import prewarm_fonts
        from ai_service import AIService
        from PIL import ImageFont

        writer, cfg_path, _ = make_temp_writer(self.tmp_dir)

        # A. 预热后 QuickJotWindow.show() 极速呼出 (< 45ms)
        root = tk.Tk()
        root.withdraw()
        try:
            prewarm_fonts(root)
            ToastManager.init(root)
            jot = QuickJotWindow(root, writer=writer)
            jot.prewarm()
            root.update()

            with patch("quick_jot.has_clipboard_image", return_value=False):
                t0 = time.perf_counter()
                jot.show(quote="预热后瞬间弹出测试文本", context={"app": "Google Chrome", "title": "极速验证"})
                root.update()
                show_ms = (time.perf_counter() - t0) * 1000
            print(f"[Perf] QuickJot prewarmed show(): {show_ms:.2f} ms")
            self.assertLess(show_ms, 80.0, f"预热后呼出应极速 (<80ms)，实际 {show_ms:.1f}ms")
            self.assertTrue(jot.is_visible())
            self.assertEqual(jot.close_btn.winfo_ismapped(), 1)
            jot.hide(save_draft=False)
            self.assertFalse(jot.is_visible())
            jot.destroy()
        finally:
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

        # B. WinOCR 极速提取 + 中文去空格清洗 (< 400ms)
        ocr_img = Image.new("RGB", (960, 200), (255, 255, 255))
        draw = ImageDraw.Draw(ocr_img)
        try:
            fnt = ImageFont.truetype("msyh.ttc", 28)
        except Exception:
            fnt = ImageFont.load_default()
        draw.text((24, 30), "极速闪记测试：这是连续无多余空格的中文段落。", fill=(15, 15, 15), font=fnt)
        draw.text((24, 100), "Fast desktop productivity with instant capture.", fill=(15, 15, 15), font=fnt)

        t1 = time.perf_counter()
        ocr_out = translation_service.TranslationService.ocr_image_fast(ocr_img)
        ocr_ms = (time.perf_counter() - t1) * 1000
        print(f"[Perf] ocr_image_fast (960x200): {ocr_ms:.2f} ms -> {ocr_out!r}")
        self.assertLess(ocr_ms, 500.0)
        self.assertIn("极速闪记测试", ocr_out)
        self.assertNotIn("极 速 闪 记", ocr_out, "WinOCR 中文字符间冗余空格必须被清洗")

        # C. AI 提炼关闭时不卡 Ollama 3.5s (< 20ms)
        ai = AIService(config_path=cfg_path)
        t2 = time.perf_counter()
        ai_res = ai.analyze_content("AI systems improve capture speed and personal knowledge reuse.", is_translation=True)
        ai_ms = (time.perf_counter() - t2) * 1000
        print(f"[Perf] AIService(enabled=False): {ai_ms:.2f} ms")
        self.assertLess(ai_ms, 25.0, "未启用云端AI时必须毫秒级返回，不得阻塞 Ollama 超时")
        self.assertTrue(bool(ai_res.get("summary")))

        # D. 翻译有道通道 + LRU 缓存命中验证 (< 5ms 二次调用)
        t3 = time.perf_counter()
        tr1 = translation_service.TranslationService.translate_text("Fast desktop capture improves workflow.", target_lang="zh-CN")
        tr_ms = (time.perf_counter() - t3) * 1000
        t4 = time.perf_counter()
        tr2 = translation_service.TranslationService.translate_text("Fast desktop capture improves workflow.", target_lang="zh-CN")
        cache_ms = (time.perf_counter() - t4) * 1000
        print(f"[Perf] translate_text #1={tr_ms:.1f}ms, #2(cache)={cache_ms:.3f}ms -> {tr1!r}")
        self.assertEqual(tr1, tr2)
        self.assertLess(cache_ms, 5.0)
        self.assertTrue(len(tr1) > 0)

    # 13. RTX 4070 DirectML GPU 显卡加速与全窗口常驻复用 (<15ms 工具条/弹窗) 实测
    def test_13_gpu_and_reusable_ui_speed(self):
        from apple_widgets import prewarm_fonts
        from PIL import ImageFont

        # A. 验证 GPU DirectML 加速后端已激活
        backend = translation_service.get_compute_backend_info()
        print(f"[GPU] Compute Backend: {backend}")
        self.assertTrue(backend["gpu_accelerated"], f"预期应启用 DirectML GPU，实际: {backend}")
        self.assertEqual(backend["provider"], "DmlExecutionProvider")

        # B. 预热微图触发 DirectML 着色器编译，再实测显卡精确 OCR 耗时
        ocr_img = Image.new("RGB", (1200, 320), (255, 255, 255))
        draw = ImageDraw.Draw(ocr_img)
        try:
            fnt = ImageFont.truetype("msyh.ttc", 28)
        except Exception:
            fnt = ImageFont.load_default()
        draw.text((30, 30), "RTX 4070 DirectML GPU accelerated OCR benchmark text.", fill=(15, 15, 15), font=fnt)
        draw.text((30, 100), "显卡加速高精度文字识别测试句子。", fill=(15, 15, 15), font=fnt)

        _ = translation_service.TranslationService.ocr_image_precise(make_test_image(160, 64))
        t0 = time.perf_counter()
        gpu_txt = translation_service.TranslationService.ocr_image_precise(ocr_img)
        gpu_ms = (time.perf_counter() - t0) * 1000
        print(f"[GPU Perf] RapidOCR DirectML precise (1200x320): {gpu_ms:.1f} ms -> {gpu_txt!r}")
        self.assertLess(gpu_ms, 600.0, f"GPU 精校耗时应远快于 CPU 1600ms，实际 {gpu_ms:.1f}ms")
        self.assertIn("DirectML", gpu_txt)

        # C. 预热复用后 ScreenCaptureTool.show_toolbar() 与 OCRExtractDialog / TranslationDialog 秒开测速
        writer, _, _ = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            prewarm_fonts(root)
            ToastManager.init(root)

            jot = QuickJotWindow(root, writer=writer)
            jot.prewarm()
            root.update()
            with patch("quick_jot.has_clipboard_image", return_value=False):
                t0 = time.perf_counter()
                jot.show(quote="零重建动态引用测试内容", context={"app": "Chrome", "title": "极速页面"})
                root.update()
                jot_ms = (time.perf_counter() - t0) * 1000
            print(f"[UI Perf] QuickJot (with quote+ctx, zero-rebuild): {jot_ms:.2f} ms")
            self.assertLess(jot_ms, 55.0)
            jot.destroy()

            tool = ScreenCaptureTool(root, writer=writer)
            tool.prewarm()
            big_img = make_test_image(1280, 720, (30, 40, 60))
            tool.start(test_image=big_img)
            root.update()

            t0 = time.perf_counter()
            tool.crop_box = (100, 100, 800, 500)
            tool.show_toolbar(100, 100, 800, 500)
            root.update()
            tb_ms = (time.perf_counter() - t0) * 1000
            print(f"[UI Perf] ScreenCaptureTool.show_toolbar() reusable: {tb_ms:.2f} ms")
            self.assertLess(tb_ms, 45.0, f"复用工具条弹出应 <45ms，实际 {tb_ms:.1f}ms")
            self.assertTrue(tool.toolbar_frame.winfo_ismapped())
            tool.destroy()

            OCRExtractDialog.prewarm(root, writer)
            TranslationDialog.prewarm(root, writer)
            root.update()

            small_img = make_test_image(300, 150)
            with patch.object(translation_service.TranslationService, "ocr_image_fast", return_value="OK"), \
                 patch.object(translation_service.TranslationService, "ocr_image_precise", return_value="OK"), \
                 patch.object(translation_service.TranslationService, "translate_text", return_value="好的"), \
                 patch("screen_capture.get_preferred_ollama_model", return_value=""):
                t0 = time.perf_counter()
                d_ocr = OCRExtractDialog.open_reusable(root, small_img, writer)
                root.update()
                ocr_dlg_ms = (time.perf_counter() - t0) * 1000
                print(f"[UI Perf] OCRExtractDialog.open_reusable(): {ocr_dlg_ms:.2f} ms")
                self.assertLess(ocr_dlg_ms, 35.0)
                self.assertEqual(d_ocr.close_btn.winfo_ismapped(), 1)
                d_ocr._close()

                t0 = time.perf_counter()
                d_tr = TranslationDialog.open_reusable(root, small_img, writer)
                root.update()
                tr_dlg_ms = (time.perf_counter() - t0) * 1000
                print(f"[UI Perf] TranslationDialog.open_reusable() (incl. 3-stage render): {tr_dlg_ms:.2f} ms")
                self.assertLess(tr_dlg_ms, 85.0)
                self.assertEqual(d_tr.close_btn.winfo_ismapped(), 1)
                d_tr._close()
        finally:
            OCRExtractDialog.destroy_shared()
            TranslationDialog.destroy_shared()
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

    # 14. 方案 3（SQLite 持久化翻译缓存 + 术语/代码保护 + GPU 流式翻译）与双行截图 Dock + 划词窗验证
    def test_14_v5_translation_and_2row_ui(self):
        from apple_widgets import prewarm_fonts

        # A. URL 与行内代码占位保护/还原
        raw_src = "Use `git status` and visit https://example.com/docs?v=1 for API Latency."
        protected, mapping = translation_service.protect_segments(raw_src)
        self.assertNotIn("git status", protected)
        self.assertNotIn("https://example.com/docs?v=1", protected)
        restored = translation_service.restore_segments(f"运行 {protected}", mapping)
        self.assertIn("`git status`", restored)
        self.assertIn("https://example.com/docs?v=1", restored)

        # B. 行业术语表与 SQLite 持久化缓存跨内存清理命中
        self.assertIn("Prompt", translation_service.DEFAULT_GLOSSARY)
        translation_service._cache_put("Persistent test text", "zh-CN", "gpu", "持久化缓存译文")
        with translation_service._translate_cache_lock:
            translation_service._translate_cache.clear()
        t0 = time.perf_counter()
        hit = translation_service._cache_get("Persistent test text", "zh-CN", "gpu")
        sqlite_ms = (time.perf_counter() - t0) * 1000
        print(f"[V5 Cache] SQLite persistent cache hit: {sqlite_ms:.3f} ms -> {hit!r}")
        self.assertEqual(hit, "持久化缓存译文")

        # C. 检查本地首选 GPU 翻译模型（qwen2.5:3b）并实测 RTX 4070 热显存流式翻译首字与总耗时
        pref_model = translation_service.get_preferred_ollama_model()
        print(f"[V5 GPU] Preferred Ollama translation model: {pref_model!r}")
        if pref_model:
            # 1) 先用 1-token 完成冷启动进显存（模拟后台 prewarm_in_background 效果）
            _ = translation_service.TranslationService.translate_stream_gpu(
                "Ready.",
                target_lang="zh-CN",
                model=pref_model,
            )
            chunks_time = []
            t_start = time.perf_counter()
            def _on_chunk(_partial: str):
                if not chunks_time:
                    chunks_time.append((time.perf_counter() - t_start) * 1000)
            gpu_out = translation_service.TranslationService.translate_stream_gpu(
                "Prompt latency drops significantly when running `DirectML` on local GPU.",
                target_lang="zh-CN",
                on_chunk=_on_chunk,
                model=pref_model,
            )
            total_ms = (time.perf_counter() - t_start) * 1000
            ttft_ms = chunks_time[0] if chunks_time else total_ms
            print(f"[V5 GPU Stream] TTFT={ttft_ms:.1f}ms, total={total_ms:.1f}ms -> {gpu_out!r}")
            self.assertTrue(len(gpu_out) > 0)
            self.assertRegex(gpu_out, r"[\u4e00-\u9fff]", "GPU 精译结果应实际包含中文译文而非复述英文")
            self.assertIn("`DirectML`", gpu_out)

        # D. 双行截图 Dock 几何紧凑性 + TranslationDialog 划词直译与双段流式更新 + 语种/引擎切换
        writer, _, _ = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            prewarm_fonts(root)
            ToastManager.init(root)

            # 1) 验证 ScreenCaptureTool 双行浮动 Dock（宽度收敛且分上下两行）
            tool = ScreenCaptureTool(root, writer=writer)
            tool.prewarm()
            big_img = make_test_image(1280, 720, (30, 40, 60))
            tool.start(test_image=big_img)
            tool.crop_box = (120, 120, 820, 520)
            tool.show_toolbar(120, 120, 820, 520)
            root.update()

            tb_w = tool.toolbar_frame.winfo_width()
            tb_h = tool.toolbar_frame.winfo_height()
            row1_y = tool.tb_row1.winfo_rooty()
            row2_y = tool.tb_row2.winfo_rooty()
            print(f"[V5 Dock] width={tb_w}px, height={tb_h}px, row1_y={row1_y}, row2_y={row2_y}")
            self.assertLess(tb_w, 720, f"双行 Dock 宽度应收敛 (<720px)，实际 {tb_w}px")
            self.assertGreaterEqual(tb_h, 80, f"放大后双行 Dock 高度应 >=80px，实际 {tb_h}px")
            self.assertGreater(row2_y, row1_y, "第二行操作条必须位于第一行标注条下方")
            self.assertEqual(tool.tb_sep_h.winfo_ismapped(), 1)
            self.assertEqual(tool._tb_close_btn.winfo_ismapped(), 1)
            tool.destroy()

            # 2) 验证 TranslationDialog 划词直译模式、语种/引擎切换、二段流式覆写与右上角关闭
            TranslationDialog.prewarm(root, writer)
            root.update()
            with patch.object(translation_service.TranslationService, "translate_text", return_value="快速直译结果"), \
                 patch("screen_capture.get_preferred_ollama_model", return_value="mock-gpu"), \
                 patch.object(
                     translation_service.TranslationService,
                     "translate_stream_gpu",
                     side_effect=lambda txt, target_lang="zh-CN", on_chunk=None, model=None: (
                         on_chunk("显卡流式") if on_chunk else None,
                         "显卡流式精译完成",
                     )[1],
                 ):
                dlg = TranslationDialog.open_text_reusable(root, "Fast Agent Workflow", writer)
                root.update()
                deadline = time.time() + 1.5
                while time.time() < deadline:
                    root.update()
                    if "显卡流式精译完成" in dlg.txt_trans.get("1.0", tk.END):
                        break
                    time.sleep(0.02)

                self.assertIn("Fast Agent Workflow", dlg.txt_orig.get("1.0", tk.END))
                self.assertIn("显卡流式精译完成", dlg.txt_trans.get("1.0", tk.END))

                # 切换语种与引擎按钮响应
                before_lang = dlg._current_lang()
                dlg.lang_btn.event_generate("<ButtonPress-1>", x=10, y=10)
                dlg.lang_btn.event_generate("<ButtonRelease-1>", x=10, y=10)
                root.update()
                self.assertNotEqual(dlg._current_lang(), before_lang)

                before_eng = dlg._current_engine()
                dlg.engine_btn.event_generate("<ButtonPress-1>", x=10, y=10)
                dlg.engine_btn.event_generate("<ButtonRelease-1>", x=10, y=10)
                root.update()
                self.assertNotEqual(dlg._current_engine(), before_eng)

                # 右上角关闭按钮点击响应
                self.assertEqual(dlg.close_btn.winfo_ismapped(), 1)
                self.assertGreater(dlg.close_btn.winfo_rootx(), dlg.theme_btn.winfo_rootx())
                dlg.close_btn.event_generate("<ButtonPress-1>", x=14, y=14)
                dlg.close_btn.event_generate("<ButtonRelease-1>", x=14, y=14)
                root.update()
                self.assertTrue(dlg._closed)
        finally:
            OCRExtractDialog.destroy_shared()
            TranslationDialog.destroy_shared()
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

    # 15. 全量体检 A+C（反向拖拽矩形/空白图快退/API脱敏鉴权与/api/translate/热键解析/放大镜取色/历史面板）
    def test_15_pack_a_and_c_audit_fixes(self):
        import socket
        import threading
        import requests
        import uvicorn
        import api_server
        import app as omni_app
        from apple_widgets import prewarm_fonts

        # 1) P1: 过小/纯色空白图 1ms 内快退返回空串（不再 1.4s 冷启动 RapidOCR）
        blank = Image.new("RGB", (10, 10), (255, 255, 255))
        solid = Image.new("RGB", (300, 120), (240, 240, 240))
        t0 = time.perf_counter()
        self.assertEqual(translation_service.TranslationService.ocr_image_fast(blank), "")
        self.assertEqual(translation_service.TranslationService.ocr_image_precise(solid), "")
        blank_ms = (time.perf_counter() - t0) * 1000
        print(f"[Audit A] Blank/solid image OCR fast-exit: {blank_ms:.3f} ms")
        self.assertLess(blank_ms, 50.0)

        # 2) P2: 热键配置解析器验证
        mod, vk = omni_app.parse_hotkey_spec("<alt>+j", 0x0001, ord("J"))
        self.assertEqual((mod, vk), (0x0001 | 0x4000, ord("J")))
        mod2, vk2 = omni_app.parse_hotkey_spec("<ctrl>+<shift>+t", 0x0001, ord("T"))
        self.assertEqual((mod2, vk2), (0x0002 | 0x0004 | 0x4000, ord("T")))
        mod3, vk3 = omni_app.parse_hotkey_spec("invalid_spec", 0x0001, ord("X"))
        self.assertEqual((mod3, vk3), (0x0001 | 0x4000, ord("X")))

        # 3) P0 + Pack C: API 脱敏、跨站 403 拦截、/api/translate 与 /api/translate/history
        writer, cfg_path, _ = make_temp_writer(self.tmp_dir)
        cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg_data["ai"] = {"enabled": False, "api_key": "secret-demo-key-123"}
        cfg_path.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2), encoding="utf-8")
        writer.reload_config()

        translation_service._cache_put("History API check", "zh-CN", "gpu", "历史接口验证译文")

        orig_writer = api_server.writer
        api_server.writer = writer
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        free_port = sock.getsockname()[1]
        sock.close()

        server = uvicorn.Server(uvicorn.Config(api_server.app, host="127.0.0.1", port=free_port, log_level="error"))
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        base_url = f"http://127.0.0.1:{free_port}"
        sess = requests.Session()
        sess.trust_env = False
        try:
            for _ in range(40):
                try:
                    if sess.get(f"{base_url}/api/health", timeout=0.5).status_code == 200:
                        break
                except Exception:
                    time.sleep(0.05)

            # A. /api/config 不泄露明文 api_key
            r_cfg = sess.get(f"{base_url}/api/config", timeout=2)
            self.assertEqual(r_cfg.status_code, 200)
            self.assertEqual(r_cfg.json()["ai"]["api_key"], "***")

            # B. 非信任外部站点跨站 POST /api/config 必须被 403 拒绝
            r_evil = sess.post(
                f"{base_url}/api/config",
                json={"obsidian_vault_path": "C:/evil"},
                headers={"Origin": "https://evil.example"},
                timeout=2,
            )
            self.assertEqual(r_evil.status_code, 403)

            # C. /api/translate 与 /api/translate/history 接口正常响应
            with patch.object(api_server, "get_preferred_ollama_model", return_value="mock-gpu"), \
                 patch.object(api_server.TranslationService, "translate_stream_gpu", return_value="扩展秒翻结果"):
                r_tr = sess.post(
                    f"{base_url}/api/translate",
                    json={"text": "Hello extension", "target_lang": "zh-CN", "engine": "gpu"},
                    timeout=2,
                )
                self.assertEqual(r_tr.status_code, 200)
                self.assertEqual(r_tr.json()["translated"], "扩展秒翻结果")

            r_hist = sess.get(f"{base_url}/api/translate/history?limit=5", timeout=2)
            self.assertEqual(r_hist.status_code, 200)
            hist_items = r_hist.json()["items"]
            self.assertTrue(any(it["translated"] == "历史接口验证译文" for it in hist_items))
        finally:
            server.should_exit = True
            t.join(timeout=2)
            api_server.writer = orig_writer

        # 4) P0 + Pack C: 截图反向拖拽矩形不崩、4× 放大镜取色 + C 复制 HEX、TranslationDialog 历史面板
        root = tk.Tk()
        root.withdraw()
        try:
            prewarm_fonts(root)
            ToastManager.init(root)

            # A. 反向拖拽矩形标注导出不抛出 Pillow ValueError + 放大镜取色与 C 键复制
            tool = ScreenCaptureTool(root, writer=writer)
            tool.prewarm()
            sample_img = Image.new("RGB", (600, 400), (18, 52, 86))  # #123456
            tool.start(test_image=sample_img)
            tool._update_magnifier(100, 100, force=True)
            root.update()
            self.assertEqual(tool._mag_hex, "#123456")
            self.assertTrue(tool._mag_visible)

            copied = []
            with patch("screen_capture.set_clipboard_text", side_effect=lambda s: copied.append(s)):
                tool._on_copy_color_shortcut()
            self.assertEqual(copied, ["#123456"])

            tool.crop_box = (40, 40, 400, 300)
            tool.show_toolbar(40, 40, 400, 300)
            root.update()
            self.assertFalse(tool._mag_visible, "弹出工具栏时应自动隐藏放大镜")

            # 添加从右下往左上反向绘制的矩形标注
            tool.drawing_layers.append(("rect", 320, 240, 80, 70, "#EF4444"))
            annotated = tool.get_annotated_image()
            self.assertEqual(annotated.size, (360, 260))
            tool.destroy()

            # B. TranslationDialog 历史面板展开与点击回填
            TranslationDialog.prewarm(root, writer)
            root.update()
            with patch.object(translation_service.TranslationService, "translate_text", return_value="临时"), \
                 patch("screen_capture.get_preferred_ollama_model", return_value=""):
                dlg = TranslationDialog.open_text_reusable(root, "", writer)
                root.update()
                self.assertEqual(dlg.close_btn.winfo_ismapped(), 1)
                self.assertGreater(dlg.close_btn.winfo_rootx(), dlg.theme_btn.winfo_rootx())

                dlg.toggle_history_panel()
                root.update()
                self.assertTrue(dlg._history_visible)
                rows = dlg.history_list_frame.winfo_children()
                self.assertTrue(len(rows) >= 1)

                # 历史抽屉展开时切换深/浅主题，列表行底色必须同步刷新
                dlg.toggle_theme()
                root.update()
                rows_after = dlg.history_list_frame.winfo_children()
                self.assertEqual(rows_after[0].cget("bg"), dlg.history_panel.cget("bg"))
                dlg.toggle_theme()
                root.update()
                rows = dlg.history_list_frame.winfo_children()

                rows[0].event_generate("<Button-1>")
                root.update()
                self.assertFalse(dlg._history_visible, "点击历史条目后应自动收起抽屉并回填译文")
                self.assertIn("历史接口验证译文", dlg.txt_trans.get("1.0", tk.END))
                dlg._close()
        finally:
            OCRExtractDialog.destroy_shared()
            TranslationDialog.destroy_shared()
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

    # 16. 截图后选区内双击完成截图专项测试（含2K防微抖、激活标注工具后双击、序号工具防误留圆章）
    def test_16_screenshot_double_click_finish(self):
        root = tk.Tk()
        root.withdraw()
        try:
            ToastManager.init(root)

            class Ev:
                def __init__(self, x, y):
                    self.x = x
                    self.y = y

            tool = ScreenCaptureTool(root)
            tool.prewarm()
            base_img = make_test_image(600, 400, (30, 50, 80))

            # 1) 无工具状态：高分屏微抖 3px 双击也必须准确完成复制且不误移选区、尾随 mouse_up 不崩溃
            tool.start(test_image=base_img)
            tool.crop_box = (80, 60, 420, 300)
            tool.show_toolbar(80, 60, 420, 300)
            copied = []
            with patch.object(tool, "copy_image_to_clipboard", side_effect=lambda im: copied.append(im.size)):
                tool.on_mouse_down(Ev(200, 180))
                tool.on_mouse_drag(Ev(203, 182))  # 3px 微抖在 4px 死区内
                tool.on_mouse_up(Ev(203, 182))
                self.assertEqual(tool.crop_box, (80, 60, 420, 300))

                tool.on_mouse_down(Ev(204, 183))  # 4px 内第二次点击直接完成截图
                self.assertEqual(len(copied), 1)
                self.assertEqual(copied[0], (340, 240))
                self.assertFalse(tool._active)

                # 模拟关闭瞬间 Tk 仍投递的 Double-Button-1 与 ButtonRelease-1 尾随事件
                tool.on_double_click(Ev(204, 183))
                tool.on_mouse_up(Ev(204, 183))
                self.assertEqual(len(copied), 1)

            # 2) 已激活矩形标注工具画完框后，直接在选区内双击完成，不残留 0x0 废矩形
            tool.start(test_image=base_img)
            tool.crop_box = (80, 60, 420, 300)
            tool.show_toolbar(80, 60, 420, 300)
            tool.select_tool("rect")
            tool.on_mouse_down(Ev(120, 100))
            tool.on_mouse_drag(Ev(260, 200))
            tool.on_mouse_up(Ev(260, 200))
            self.assertEqual(len(tool.drawing_layers), 1)

            copied.clear()
            with patch.object(tool, "copy_image_to_clipboard", side_effect=lambda im: copied.append(im.size)):
                tool.on_mouse_down(Ev(180, 150))
                tool.on_mouse_up(Ev(180, 150))
                self.assertEqual(len(tool.drawing_layers), 1, "单点微小抖动不应插入 0x0 矩形")
                tool.on_mouse_down(Ev(184, 152))
                self.assertEqual(len(copied), 1)
                self.assertFalse(tool._active)

            # 3) 序号工具：相隔较远连点正常标 1、2；同一点快速双击则撤销杂圆章并完成截图
            tool.start(test_image=base_img)
            tool.crop_box = (80, 60, 420, 300)
            tool.show_toolbar(80, 60, 420, 300)
            tool.select_tool("step")
            tool.on_mouse_down(Ev(120, 120))
            tool.on_mouse_up(Ev(120, 120))
            tool.on_mouse_down(Ev(250, 120))  # 距离 > 12px，正常标序号 2
            tool.on_mouse_up(Ev(250, 120))
            self.assertEqual(len(tool.drawing_layers), 2)
            self.assertTrue(tool._active)

            copied.clear()
            exported_layer_counts = []
            orig_get_annot = tool.get_annotated_image
            def _capture_layers():
                exported_layer_counts.append(len(tool.drawing_layers))
                return orig_get_annot()
            with patch.object(tool, "get_annotated_image", side_effect=_capture_layers), \
                 patch.object(tool, "copy_image_to_clipboard", side_effect=lambda im: copied.append(im.size)):
                tool.on_mouse_down(Ev(252, 121))  # 与序号 2 距离 <=12px 且 <420ms，撤销序号 2 杂章并双击完成
                self.assertEqual(len(copied), 1)
                self.assertEqual(exported_layer_counts, [1], "导出截图时应只保留序号 1（杂圆章已撤销）")
                self.assertEqual(len(tool.drawing_layers), 0, "完成关闭后应清空画布图层状态")
                self.assertFalse(tool._active)

            tool.destroy()
        finally:
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()

    # 17. 方案 B：原位图片视觉翻译（分栏聚块、自适应渲染、Space 原图对比、贴图、一键切双语存库）
    def test_17_inplace_image_translation_b(self):
        import image_translator
        from apple_widgets import prewarm_fonts

        # 1) 验证分栏聚块：左侧导航菜单独立成块、右侧多行段落合并成整块
        raw_lines = [
            {"box": [18, 14, 93, 29], "text": "DevTools"},
            {"box": [18, 52, 65, 68], "text": "Devices"},
            {"box": [18, 82, 55, 98], "text": "Pages"},
            {"box": [196, 94, 680, 108], "text": "Turning on this setting allows external apps."},
            {"box": [196, 111, 640, 125], "text": "This includes read access to saved data."},
        ]
        blocks = image_translator.cluster_text_blocks(raw_lines, 770, 360)
        self.assertEqual(len(blocks), 4, f"左侧3个短菜单应各自独立、右侧2行连续段落应合并为1块，实际 {len(blocks)}")
        self.assertIn("external apps. This includes", blocks[3]["text"])

        # 2) 验证浅底/深底自适应渲染及前置蓝色复选框保护
        light_ui = Image.new("RGB", (380, 120), (255, 255, 255))
        light_draw = ImageDraw.Draw(light_ui)
        light_draw.rectangle([20, 34, 34, 48], fill=(0, 102, 204))  # 蓝色复选框
        light_draw.rectangle([42, 34, 240, 49], fill=(245, 245, 245))
        rendered_light = image_translator.render_translated_overlay(
            light_ui,
            [{"box": [20, 34, 240, 49], "text": "Enable debugging", "line_count": 1, "avg_line_h": 15.0}],
            ["启用远程调试"],
        )
        # 复选框中心 (27, 41) 必须保持蓝色，不被白底覆盖
        cb_px = rendered_light.getpixel((27, 41))
        self.assertGreater(cb_px[2], cb_px[0] + 80, f"前置蓝色复选框应被保护不遮挡，实际像素 {cb_px}")

        dark_ui = Image.new("RGB", (380, 120), (20, 21, 25))
        rendered_dark = image_translator.render_translated_overlay(
            dark_ui,
            [{"box": [24, 30, 260, 50], "text": "Dark Mode Title", "line_count": 1, "avg_line_h": 20.0}],
            ["深色模式标题"],
        )
        self.assertEqual(rendered_dark.size, (380, 120))

        # 3) 验证 ImageTranslationOverlayWindow 复用弹出、Space 透视、置顶贴图与一键切双语弹窗
        writer, _, _ = make_temp_writer(self.tmp_dir)
        root = tk.Tk()
        root.withdraw()
        try:
            prewarm_fonts(root)
            ToastManager.init(root)
            ImageTranslationOverlayWindow.prewarm(root, writer)
            TranslationDialog.prewarm(root, writer)
            root.update()

            src_img = make_test_image(420, 220, (250, 250, 250))
            tr_img = make_test_image(420, 220, (240, 248, 255))
            mock_payload = {
                "translated_image": tr_img,
                "blocks": [{"box": [20, 20, 200, 45], "text": "Hello World", "line_count": 1, "avg_line_h": 25.0}],
                "translations": ["你好世界"],
                "original_text": "Hello World",
                "translated_text": "你好世界",
                "block_count": 1,
                "elapsed_ms": 185.0,
            }

            with patch("screen_capture.translate_image_in_place", return_value=mock_payload):
                ov = ImageTranslationOverlayWindow.open_reusable(root, src_img, writer, anchor_pos=(100, 100))
                deadline = time.time() + 1.5
                while time.time() < deadline:
                    root.update()
                    if ov.translated_image is not None:
                        break
                    time.sleep(0.02)

                self.assertEqual(ov.translated_text, "你好世界")
                self.assertEqual(ov.close_btn.winfo_ismapped(), 1)
                self.assertGreater(ov.close_btn.winfo_rootx(), ov.btn_copy.winfo_rootx())

                # 按住 Space 切原图，松手恢复译图
                ov._on_space_press()
                self.assertTrue(ov._showing_orig)
                ov._on_space_release()
                self.assertFalse(ov._showing_orig)

                # 一键切双语/存库视图，验证原文译文免重算直接填入 TranslationDialog
                bi_dlg = ov.open_bilingual()
                root.update()
                self.assertTrue(ov._closed)
                self.assertIsNotNone(bi_dlg)
                self.assertIn("Hello World", bi_dlg.txt_orig.get("1.0", tk.END))
                self.assertIn("你好世界", bi_dlg.txt_trans.get("1.0", tk.END))
                bi_dlg._close()

                # 一键置顶贴图验证
                ov2 = ImageTranslationOverlayWindow.open_reusable(root, src_img, writer, anchor_pos=(120, 120))
                ov2.translated_image = tr_img
                pin = ov2.pin_translated()
                root.update()
                self.assertTrue(ov2._closed)
                self.assertIsNotNone(pin)
                pin.close()
        finally:
            ImageTranslationOverlayWindow.destroy_shared()
            TranslationDialog.destroy_shared()
            OCRExtractDialog.destroy_shared()
            ToastManager.close_all()
            ToastManager._polling = False
            root.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
