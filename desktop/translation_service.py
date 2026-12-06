import re
import threading
import numpy as np
import requests
from PIL import Image

_rapid_ocr = None
_rapid_ocr_init_attempted = False
_rapid_ocr_lock = threading.Lock()


def _get_rapid_ocr():
    """线程安全懒加载 RapidOCR，彻底消除主程序冷启动 3.6s 卡顿"""
    global _rapid_ocr, _rapid_ocr_init_attempted
    if _rapid_ocr is not None or _rapid_ocr_init_attempted:
        return _rapid_ocr

    with _rapid_ocr_lock:
        if _rapid_ocr is not None or _rapid_ocr_init_attempted:
            return _rapid_ocr
        _rapid_ocr_init_attempted = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            _rapid_ocr = RapidOCR()
        except Exception as e:
            print(f"[RapidOCR Init Warning] {e}")
    return _rapid_ocr


class TranslationService:
    @staticmethod
    def _smart_reconstruct_text(lines: list) -> str:
        """
        智能段落重构算法：
        将 OCR 切碎的多行文字还原为符合人类语法逻辑的自然段落与整句。
        """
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
    def ocr_image(cls, pil_image: Image.Image) -> str:
        """使用专业级 RapidOCR (PP-OCR v4) 懒加载提取文字并进行语境重构"""
        ocr_engine = _get_rapid_ocr()
        if ocr_engine is not None:
            try:
                img_np = np.array(pil_image.convert("RGB"))
                result, _ = ocr_engine(img_np)
                if result:
                    raw_lines = [item[1].strip() for item in result if item and len(item) > 1 and item[1].strip()]
                    return cls._smart_reconstruct_text(raw_lines)
            except Exception as e:
                print(f"[RapidOCR Error] {e}")

        # 备用：Windows 原生 winocr
        try:
            import winocr
            res = winocr.recognize_pil_sync(pil_image, "zh-Hans-CN")
            if isinstance(res, dict):
                text = res.get("text", "").strip()
                if text:
                    lines = text.split("\n")
                    return cls._smart_reconstruct_text(lines)
        except Exception as e:
            print(f"[WinOCR Error] {e}")

        return ""

    @staticmethod
    def _translate_via_ollama(text: str, model: str = "qwen3.5:9b") -> str:
        """本地 GPU 大模型翻译通道"""
        try:
            prompt = (
                "你是一位精通多语言的资深翻译专家。请将以下文本翻译为通顺、自然、地道的中文。"
                "要求：信息守恒，符合中文表达习惯，只返回最终翻译文本，不要任何附带说明或分析：\n\n"
                f"{text}"
            )
            payload = {
                "model": model,
                "prompt": prompt,
                "stream": False,
                "options": {
                    "temperature": 0.2
                }
            }
            resp = requests.post("http://127.0.0.1:11434/api/generate", json=payload, timeout=(0.4, 6.0))
            if resp.status_code == 200:
                out = resp.json().get("response", "").strip()
                if out:
                    return out
        except Exception as e:
            print(f"[Ollama Error] {e}")
        return ""

    @classmethod
    def translate_text(cls, text: str, target_lang: str = "zh-CN") -> str:
        """高精度翻译引擎：优先神经机器翻译，不可用时回退本地 Ollama"""
        if not text or not text.strip():
            return ""

        try:
            clean_text = text.strip()
            url = (
                f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl={target_lang}&dt=t&q="
                + requests.utils.quote(clean_text)
            )
            resp = requests.get(url, timeout=(2.0, 5.0))
            if resp.status_code == 200:
                data = resp.json()
                translated = "".join([item[0] for item in data[0] if item and item[0]])
                if translated.strip():
                    return translated.strip()
        except Exception as e:
            print(f"[Fast Translate Error] {e}")

        ollama_res = cls._translate_via_ollama(text)
        if ollama_res:
            return ollama_res

        return "(网络连接超时且本地模型未就绪，请检查网络)"

    @classmethod
    def ocr_and_translate(cls, pil_image: Image.Image):
        """一键 OCR 识别与翻译接口"""
        original = cls.ocr_image(pil_image)
        if not original:
            return {
                "original": "(未能识别到清晰文本，请尝试框选字迹对比度更高、更密集的区域)",
                "translated": ""
            }

        translated = cls.translate_text(original)
        return {
            "original": original,
            "translated": translated
        }
