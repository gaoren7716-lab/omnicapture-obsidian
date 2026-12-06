import re
import json
import html
import sqlite3
import threading
import concurrent.futures
from pathlib import Path
import numpy as np
import requests
from PIL import Image

_rapid_ocr = None
_rapid_ocr_init_attempted = False
_rapid_ocr_lock = threading.Lock()
_dml_warmed_up = False
_winocr_langs_cache = None

_http_session = requests.Session()
_http_session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
})

_local_http_session = requests.Session()
_local_http_session.trust_env = False

_translate_cache = {}
_translate_cache_lock = threading.Lock()
_CACHE_MAX = 256

_DEFAULT_CACHE_DB = Path(__file__).resolve().parent / "data" / "translate_cache.db"
_cache_db_path = _DEFAULT_CACHE_DB
_sqlite_lock = threading.Lock()

_CJK_CHARS = r"\u4e00-\u9fff\u3400-\u4dbf，。！？；：、（）【】《》“”‘’—…"

# 行业高频术语对照（注入大模型精译上下文，防止直译走偏）
DEFAULT_GLOSSARY = {
    "Prompt": "提示词",
    "Agent": "智能体",
    "Workflow": "工作流",
    "Token": "Token",
    "API": "API",
    "RAG": "检索增强生成(RAG)",
    "Fine-tuning": "微调",
    "Obsidian": "Obsidian",
    "DirectML": "DirectML",
    "Latency": "延迟",
    "Throughput": "吞吐量",
}

TARGET_LANG_LABELS = {
    "zh-CN": "简体中文",
    "en": "English",
    "ja": "日本語",
}


def set_cache_db_path(path: Path | str):
    global _cache_db_path
    with _sqlite_lock:
        _cache_db_path = Path(path)
    with _translate_cache_lock:
        _translate_cache.clear()


def _ensure_cache_db():
    _cache_db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_cache_db_path), timeout=2.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS translations (
            cache_key TEXT PRIMARY KEY,
            source_text TEXT NOT NULL,
            target_lang TEXT NOT NULL,
            engine TEXT NOT NULL,
            translated_text TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _cache_get(text: str, target_lang: str, engine: str) -> str | None:
    key = (text, target_lang, engine)
    with _translate_cache_lock:
        val = _translate_cache.get(key)
        if val is not None:
            return val

    db_key = f"{engine}::{target_lang}::{text}"
    with _sqlite_lock:
        try:
            if not _cache_db_path.exists():
                return None
            conn = _ensure_cache_db()
            try:
                cur = conn.execute("SELECT translated_text FROM translations WHERE cache_key = ?", (db_key,))
                row = cur.fetchone()
                if row and row[0]:
                    with _translate_cache_lock:
                        _translate_cache[key] = row[0]
                    return row[0]
            finally:
                conn.close()
        except Exception:
            pass
    return None


def _cache_put(text: str, target_lang: str, engine: str, translated: str):
    if not translated or translated.startswith("("):
        return
    key = (text, target_lang, engine)
    with _translate_cache_lock:
        if len(_translate_cache) >= _CACHE_MAX:
            _translate_cache.clear()
        _translate_cache[key] = translated

    import time
    db_key = f"{engine}::{target_lang}::{text}"
    with _sqlite_lock:
        try:
            conn = _ensure_cache_db()
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO translations (cache_key, source_text, target_lang, engine, translated_text, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (db_key, text, target_lang, engine, translated, int(time.time())),
                )
                # 自动滚动控制总库容 <= 2000 条
                conn.execute(
                    """
                    DELETE FROM translations WHERE cache_key NOT IN (
                        SELECT cache_key FROM translations ORDER BY updated_at DESC LIMIT 2000
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass


def list_translation_history(limit: int = 30) -> list[dict]:
    """查询最近持久化翻译历史（按更新时间倒序）"""
    safe_limit = max(1, min(100, int(limit)))
    with _sqlite_lock:
        try:
            if not _cache_db_path.exists():
                return []
            conn = _ensure_cache_db()
            try:
                cur = conn.execute(
                    """
                    SELECT source_text, target_lang, engine, translated_text, updated_at
                    FROM translations
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                )
                rows = cur.fetchall()
                return [
                    {
                        "source": r[0],
                        "target_lang": r[1],
                        "engine": r[2],
                        "translated": r[3],
                        "updated_at": r[4],
                    }
                    for r in rows
                ]
            finally:
                conn.close()
        except Exception:
            return []


def _is_likely_blank_image(pil_image: Image.Image) -> bool:
    """毫秒级预检过小或纯色空白截图，避免误触发耗时的冷启动推理"""
    if pil_image is None:
        return True
    try:
        w, h = pil_image.size
        if w < 16 or h < 12:
            return True
        tw, th = min(w, 64), min(h, 64)
        thumb = pil_image.convert("L").resize((tw, th), Image.Resampling.BILINEAR)
        arr = np.asarray(thumb, dtype=np.float32)
        return float(np.std(arr)) < 3.0
    except Exception:
        return False


def protect_segments(text: str) -> tuple[str, list[tuple[str, str]]]:
    """保护 URL 和行内代码片段不被翻译引擎破坏"""
    mapping = []
    idx = 0

    def _sub(match):
        nonlocal idx
        token = f"__OC_KEEP_{idx}__"
        mapping.append((token, match.group(0)))
        idx += 1
        return token

    protected = re.sub(r"https?://[^\s<>\"']+|`[^`\n]+`", _sub, text)
    return protected, mapping


def restore_segments(text: str, mapping: list[tuple[str, str]]) -> str:
    """将保护占位符精确还原为原 URL / 代码"""
    out = text or ""
    for token, orig in mapping:
        out = out.replace(token, orig)
        # 容错：部分机翻会加空格或改大小写
        out = re.sub(re.escape(token).replace("_", r"\s*_\s*"), lambda m, o=orig: o, out, flags=re.I)
    return out


def get_winocr_languages() -> list[str]:
    """探测系统已安装的 Windows 原生 OCR 语言包"""
    global _winocr_langs_cache
    if _winocr_langs_cache is not None:
        return _winocr_langs_cache
    try:
        import winrt.windows.media.ocr as wocr
        _winocr_langs_cache = [str(l.language_tag) for l in wocr.OcrEngine.available_recognizer_languages]
    except Exception:
        _winocr_langs_cache = ["zh-Hans-CN"]
    return _winocr_langs_cache


def get_compute_backend_info() -> dict:
    """探测当前 ONNX Runtime 显卡推理可用状态"""
    try:
        import onnxruntime as ort
        providers = ort.get_available_providers()
        if "DmlExecutionProvider" in providers:
            return {
                "device": "GPU (DirectML)",
                "provider": "DmlExecutionProvider",
                "gpu_accelerated": True,
                "providers": providers,
            }
        if "CUDAExecutionProvider" in providers:
            return {
                "device": "GPU (CUDA)",
                "provider": "CUDAExecutionProvider",
                "gpu_accelerated": True,
                "providers": providers,
            }
    except Exception:
        pass
    return {
        "device": "CPU (8 Threads)",
        "provider": "CPUExecutionProvider",
        "gpu_accelerated": False,
        "providers": ["CPUExecutionProvider"],
    }


def get_preferred_ollama_model() -> str:
    """按速度与翻译质量优先级自动选择本地 Ollama 显卡模型"""
    try:
        resp = _local_http_session.get("http://127.0.0.1:11434/api/tags", timeout=(0.3, 0.8))
        if resp.status_code == 200:
            names = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
            priorities = ["qwen2.5:3b", "qwen3:4b", "gemma3:4b", "qwen2.5:7b", "qwen3.5:9b"]
            for p in priorities:
                for n in names:
                    if n == p or n.startswith(p.split(":")[0] + ":" + p.split(":")[1]):
                        return n
            for n in names:
                if "embed" not in n.lower():
                    return n
    except Exception:
        pass
    return ""


def _get_rapid_ocr():
    """线程安全懒加载 RapidOCR：优先启用 DirectML/CUDA 显卡加速"""
    global _rapid_ocr, _rapid_ocr_init_attempted
    if _rapid_ocr is not None or _rapid_ocr_init_attempted:
        return _rapid_ocr

    with _rapid_ocr_lock:
        if _rapid_ocr is not None or _rapid_ocr_init_attempted:
            return _rapid_ocr
        _rapid_ocr_init_attempted = True
        info = get_compute_backend_info()
        try:
            from rapidocr_onnxruntime import RapidOCR
            if info["provider"] == "DmlExecutionProvider":
                _rapid_ocr = RapidOCR(use_cls=False, det_use_dml=True, rec_use_dml=True)
            elif info["provider"] == "CUDAExecutionProvider":
                _rapid_ocr = RapidOCR(use_cls=False, det_use_cuda=True, rec_use_cuda=True)
            else:
                _rapid_ocr = RapidOCR(use_cls=False, intra_op_num_threads=8)
        except Exception:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _rapid_ocr = RapidOCR(use_cls=False, intra_op_num_threads=8)
            except Exception as e:
                print(f"[RapidOCR Init Warning] {e}")
    return _rapid_ocr


class TranslationService:
    @staticmethod
    def _repair_english_ocr_splits(line: str) -> str:
        """修复 zh-Hans-CN WinOCR 识英文时常见词内拆空格（如 'syste ms a re' -> 'systems are'）"""
        s = line
        # 高频完整词修复
        fixed_pairs = [
            (r"\ba\s+re\b", "are"),
            (r"\bth\s+e\b", "the"),
            (r"\bth\s+at\b", "that"),
            (r"\bth\s+is\b", "this"),
            (r"\bw\s+ith\b", "with"),
            (r"\bfr\s+om\b", "from"),
            (r"\bfor\s+m\b", "form"),
            (r"\bt\s+o\b", "to"),
            (r"\bo\s+f\b", "of"),
            (r"\bi\s+n\b", "in"),
            (r"\bi\s+s\b", "is"),
            (r"\bo\s+n\b", "on"),
            (r"\b([a-zA-Z]{2,})\s+(ms|ns|ed|er|es|ly|al|ng|rs)\b", r"\1\2"),
            (r"\b([a-zA-Z]{3,})\s+(s)\b", r"\1\2"),
        ]
        for pat, rep in fixed_pairs:
            s = re.sub(pat, rep, s)
        return s

    @classmethod
    def _clean_winocr_line(cls, line: str) -> str:
        s = (line or "").strip()
        if not s:
            return ""
        s = re.sub(rf"(?<=[{_CJK_CHARS}])\s+(?=[{_CJK_CHARS}])", "", s)
        s = re.sub(rf"(?<=[{_CJK_CHARS}])\s+([,.!?;:\)\]}}])", r"\1", s)
        s = re.sub(r"([\(\[\{])\s+", r"\1", s)
        s = re.sub(r"\s+([,.!?;:\)\]\}])", r"\1", s)
        s = cls._repair_english_ocr_splits(s)
        return s.strip()

    @staticmethod
    def _smart_reconstruct_text(lines: list) -> str:
        if not lines:
            return ""

        merged_paragraphs = []
        current_para = ""

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                if current_para:
                    merged_paragraphs.append(current_para)
                    current_para = ""
                continue

            if current_para.endswith("-") and len(current_para) > 1 and current_para[-2].isalpha():
                current_para = current_para[:-1] + line
            elif not current_para:
                current_para = line
            else:
                last_char = current_para[-1]
                if last_char in ".!?。！？:：":
                    if re.match(r"^(\d+[\.\)]|[-*•])\s+", line):
                        merged_paragraphs.append(current_para)
                        current_para = line
                    else:
                        current_para += " " + line if current_para.isascii() else line
                else:
                    if re.search(r"[a-zA-Z0-9,'\"\)\]\}]$", current_para) and re.match(r"^[a-zA-Z0-9,'\"\(\[\{]", line):
                        current_para += " " + line
                    else:
                        current_para += line

        if current_para:
            merged_paragraphs.append(current_para)

        result_text = "\n\n".join(merged_paragraphs)
        result_text = re.sub(r"\bthe([a-z]{3,})\b", r"the \1", result_text)
        return result_text.strip()

    @classmethod
    def needs_latin_refinement(cls, text: str) -> bool:
        if not text:
            return False
        # 如果已安装原生 en-US OCR 语言包且首轮已用 en-US 精准识别，无需再走 RapidOCR 覆盖
        if "en-US" in get_winocr_languages():
            return False
        non_space = [ch for ch in text if not ch.isspace()]
        if len(non_space) < 8:
            return False
        latin = sum(1 for ch in non_space if ("a" <= ch <= "z") or ("A" <= ch <= "Z"))
        return (latin / len(non_space)) > 0.45

    @classmethod
    def ocr_image_fast(cls, pil_image: Image.Image) -> str:
        """极速优先通道：WinOCR (~55-80ms)；若装有 en-US 且识出纯英文则自动用 en-US 二次秒识消除拆词"""
        if _is_likely_blank_image(pil_image):
            return ""
        try:
            import winocr
            res = winocr.recognize_pil_sync(pil_image, "zh-Hans-CN")
            if isinstance(res, dict):
                raw_lines = []
                if res.get("lines"):
                    raw_lines = [cls._clean_winocr_line(item.get("text", "")) for item in res["lines"]]
                elif res.get("text"):
                    raw_lines = [cls._clean_winocr_line(l) for l in res["text"].split("\n")]
                raw_lines = [l for l in raw_lines if l]
                if raw_lines:
                    txt = cls._smart_reconstruct_text(raw_lines)
                    # 若已装 en-US 语言包且汉字极少，使用 en-US WinOCR 消除任何中英文混合拆词瑕疵
                    if "en-US" in get_winocr_languages():
                        cjk_count = len(re.findall(r"[\u4e00-\u9fff]", txt))
                        if cjk_count == 0 and len(txt) >= 4:
                            res_en = winocr.recognize_pil_sync(pil_image, "en-US")
                            if isinstance(res_en, dict) and res_en.get("lines"):
                                en_lines = [it.get("text", "").strip() for it in res_en["lines"] if it.get("text", "").strip()]
                                if en_lines:
                                    return cls._smart_reconstruct_text(en_lines)
                    return txt
        except Exception as e:
            print(f"[WinOCR Fast Warning] {e}")

        return cls.ocr_image_precise(pil_image)

    @classmethod
    def ocr_image_precise(cls, pil_image: Image.Image) -> str:
        """GPU 加速高精度通道：DirectML / CUDA 加速 RapidOCR (~150-250ms)"""
        global _dml_warmed_up
        if _is_likely_blank_image(pil_image):
            return ""
        ocr_engine = _get_rapid_ocr()
        if ocr_engine is not None:
            try:
                img_in = pil_image.convert("RGB")
                w, h = img_in.size
                max_dim = max(w, h)
                if max_dim > 1600:
                    ratio = 1600.0 / max_dim
                    img_in = img_in.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.Resampling.BILINEAR)
                img_np = np.array(img_in)
                result, _ = ocr_engine(img_np, use_det=True, use_cls=False, use_rec=True)
                _dml_warmed_up = True
                if result:
                    raw_lines = [item[1].strip() for item in result if item and len(item) > 1 and item[1].strip()]
                    return cls._smart_reconstruct_text(raw_lines)
            except Exception as e:
                print(f"[RapidOCR Error] {e}")
        return ""

    @classmethod
    def ocr_image(cls, pil_image: Image.Image) -> str:
        return cls.ocr_image_fast(pil_image)

    @classmethod
    def prewarm_background(cls):
        """后台静默预热 GPU RapidOCR、有道 Keep-Alive 与本地显卡翻译模型"""
        def _worker():
            global _dml_warmed_up
            ocr_engine = _get_rapid_ocr()
            if ocr_engine is not None and not _dml_warmed_up:
                try:
                    tiny = np.full((64, 160, 3), 255, dtype=np.uint8)
                    ocr_engine(tiny, use_det=True, use_cls=False, use_rec=True)
                    _dml_warmed_up = True
                except Exception:
                    pass
            try:
                _http_session.head("https://m.youdao.com/translate", timeout=(1.0, 1.5))
            except Exception:
                pass
            model = get_preferred_ollama_model()
            if model and ("3b" in model.lower() or "4b" in model.lower()):
                try:
                    _local_http_session.post(
                        "http://127.0.0.1:11434/api/chat",
                        json={
                            "model": model,
                            "messages": [{"role": "user", "content": "hi"}],
                            "stream": False,
                            "think": False,
                            "keep_alive": "30m",
                            "options": {"num_predict": 1, "num_ctx": 2048},
                        },
                        timeout=(0.5, 25.0),
                    )
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    @staticmethod
    def _translate_via_youdao(text: str) -> str:
        try:
            resp = _http_session.post(
                "https://m.youdao.com/translate",
                data={"inputtext": text, "type": "AUTO"},
                timeout=(1.2, 2.5),
            )
            if resp.status_code == 200 and "translateResult" in resp.text:
                m_ul = re.search(r'<ul id="translateResult">(.*?)</ul>', resp.text, re.S)
                if m_ul:
                    items = re.findall(r"<li>(.*?)</li>", m_ul.group(1), re.S)
                    cleaned = [html.unescape(re.sub(r"<[^>]+>", "", it)).strip() for it in items]
                    joined = "\n".join([c for c in cleaned if c])
                    if joined:
                        return joined
        except Exception:
            pass
        return ""

    @staticmethod
    def _translate_via_google(text: str, target_lang: str = "zh-CN") -> str:
        try:
            resp = _http_session.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t", "q": text},
                timeout=(1.5, 3.0),
            )
            if resp.status_code == 200:
                data = resp.json()
                translated = "".join([item[0] for item in data[0] if item and item[0]])
                if translated.strip():
                    return translated.strip()
        except Exception as e:
            print(f"[Google Translate Warning] {e}")
        return ""

    @classmethod
    def _build_gpu_messages(cls, text: str, target_lang: str) -> list[dict]:
        lang_desc = TARGET_LANG_LABELS.get(target_lang, target_lang)
        # 仅注入文本中实际出现的相关术语，保持系统指令极短极准
        relevant = [f"{k}->{v}" for k, v in DEFAULT_GLOSSARY.items() if k.lower() in text.lower() and v != k]
        glossary_hint = f"术语约定：{', '.join(relevant)}。" if relevant else ""
        sys_msg = (
            f"你是专业技术与日常文本翻译助手。请将用户输入精准、自然地翻译为{lang_desc}。"
            "严格要求：1) 保留分段与任何 __OC_KEEP_x__ 占位符原封不动；"
            f"2) 只输出{lang_desc}译文，禁止原样复述原文、禁止输出解释或前后缀。{glossary_hint}"
        )
        return [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": f"请翻译为{lang_desc}：\n{text}"},
        ]

    @classmethod
    def translate_stream_gpu(cls, text: str, target_lang: str = "zh-CN", on_chunk=None, model: str = None) -> str:
        """RTX 4070 本地大模型流式精译（带术语保护 + keep_alive 常驻显存）"""
        clean_text = (text or "").strip()
        if not clean_text:
            return ""

        cached = _cache_get(clean_text, target_lang, "gpu")
        if cached:
            if on_chunk:
                on_chunk(cached)
            return cached

        chosen_model = model or get_preferred_ollama_model()
        if not chosen_model:
            return ""

        protected, mapping = protect_segments(clean_text)
        messages = cls._build_gpu_messages(protected, target_lang)
        payload = {
            "model": chosen_model,
            "messages": messages,
            "stream": True,
            "keep_alive": "30m",
            "options": {"temperature": 0.15, "num_predict": 1024, "num_ctx": 2048},
        }
        if "qwen3" in chosen_model.lower():
            payload["think"] = False
        acc = []
        try:
            with _local_http_session.post(
                "http://127.0.0.1:11434/api/chat",
                json=payload,
                stream=True,
                timeout=(0.6, 20.0),
            ) as resp:
                if resp.status_code != 200:
                    return ""
                for raw_line in resp.iter_lines(decode_unicode=True):
                    if not raw_line:
                        continue
                    try:
                        chunk = json.loads(raw_line)
                    except Exception:
                        continue
                    piece = (chunk.get("message") or {}).get("content", "") or chunk.get("response", "")
                    if piece:
                        acc.append(piece)
                        if on_chunk:
                            on_chunk(restore_segments("".join(acc), mapping))
                    if chunk.get("done"):
                        break
            final_text = restore_segments("".join(acc).strip(), mapping)
            if final_text:
                _cache_put(clean_text, target_lang, "gpu", final_text)
            return final_text
        except Exception as e:
            print(f"[GPU Stream Translate Warning] {e}")
            return ""

    @classmethod
    def _hedged_online_translate(cls, clean_text: str, target_lang: str) -> str:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        try:
            f_yd = pool.submit(cls._translate_via_youdao, clean_text)
            try:
                res_yd = f_yd.result(timeout=0.35)
                if res_yd:
                    return res_yd
            except concurrent.futures.TimeoutError:
                pass

            f_gg = pool.submit(cls._translate_via_google, clean_text, target_lang)
            done, _ = concurrent.futures.wait(
                [f_yd, f_gg],
                timeout=3.2,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for fut in done:
                try:
                    val = fut.result()
                    if val:
                        return val
                except Exception:
                    pass
            for fut in (f_yd, f_gg):
                if fut not in done:
                    try:
                        val = fut.result(timeout=1.5)
                        if val:
                            return val
                    except Exception:
                        pass
            return ""
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    @classmethod
    def translate_text(cls, text: str, target_lang: str = "zh-CN", engine: str = "auto") -> str:
        """多通道翻译（含 URL/代码保护、SQLite 持久化缓存、有道/Google 并发竞速及 GPU 精译）"""
        clean_text = (text or "").strip()
        if not clean_text:
            return ""

        cached = _cache_get(clean_text, target_lang, engine)
        if cached:
            return cached

        protected, mapping = protect_segments(clean_text)
        result = ""

        if engine == "gpu":
            result = cls.translate_stream_gpu(clean_text, target_lang=target_lang)
            if result:
                return result
        elif engine == "google":
            result = cls._translate_via_google(protected, target_lang)
        elif engine == "youdao":
            result = cls._translate_via_youdao(protected)
        else:
            if target_lang in ("zh-CN", "zh", "en") and len(protected) <= 1200:
                result = cls._hedged_online_translate(protected, target_lang)
            else:
                result = cls._translate_via_google(protected, target_lang)

        if not result:
            result = cls.translate_stream_gpu(clean_text, target_lang=target_lang)

        if result:
            restored = restore_segments(result, mapping)
            _cache_put(clean_text, target_lang, engine, restored)
            return restored

        return "(网络连接超时且本地模型未就绪，请检查网络)"

    @classmethod
    def ocr_and_translate(cls, pil_image: Image.Image, target_lang: str = "zh-CN", engine: str = "auto"):
        original = cls.ocr_image_fast(pil_image)
        if not original:
            return {
                "original": "(未能识别到清晰文本，请尝试框选字迹对比度更高、更密集的区域)",
                "translated": "",
            }

        translated = cls.translate_text(original, target_lang=target_lang, engine=engine)
        return {
            "original": original,
            "translated": translated,
        }
