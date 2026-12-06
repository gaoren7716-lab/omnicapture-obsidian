import json
import re
import requests
from pathlib import Path

_ai_session = requests.Session()
_local_ai_session = requests.Session()
_local_ai_session.trust_env = False


class AIService:
    def __init__(self, config_path=None):
        if config_path is None:
            self.config_path = Path(__file__).resolve().parent.parent / "config.json"
        else:
            self.config_path = Path(config_path)

    def _get_config(self):
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                return cfg.get("ai", {})
        except Exception:
            return {}

    def analyze_content(self, text: str, is_translation: bool = False):
        """
        AI 深度结构化提炼与总结：
        当 ai.enabled=False 时毫秒级直走启发式提取（不再盲撞 Ollama 引发 3.5s 超时）；
        当启用云端或 Ollama 时，自动复用连接池并禁用长思维链。
        """
        if not text or not text.strip():
            return self._heuristic_fallback(text or "", is_translation)

        ai_cfg = self._get_config()
        if not ai_cfg.get("enabled", False):
            return self._heuristic_fallback(text, is_translation)

        provider = str(ai_cfg.get("provider", "gemini")).lower()
        api_key = ai_cfg.get("api_key", "")
        model = ai_cfg.get("model", "gemini-1.5-flash")
        base_url = ai_cfg.get("base_url", "https://generativelanguage.googleapis.com/v1beta")

        # 1. 云端 API (Gemini / OpenAI 兼容接口)
        if api_key:
            prompt = f"""你是一位顶级知识管理专家与自媒体内容创作者。请对以下摘录内容进行深度分析与提炼，严格输出标准 JSON 格式：
{{
  "summary": "一句话精炼核心观点（不超过40字）",
  "key_points": [
    "提炼的核心价值点或论据1",
    "提炼的核心价值点或论据2"
  ],
  "tags": ["推荐标签1", "推荐标签2"],
  "wikilinks": ["推荐Obsidian双链主题1", "推荐Obsidian双链主题2"]
}}

内容如下：
{text[:2500]}
"""
            try:
                if "generativelanguage.googleapis.com" in base_url:
                    url = f"{base_url}/models/{model}:generateContent?key={api_key}"
                    payload = {
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"response_mime_type": "application/json"},
                    }
                    resp = _ai_session.post(url, json=payload, timeout=(2.0, 6.0))
                    if resp.status_code == 200:
                        data = resp.json()
                        raw = data["candidates"][0]["content"]["parts"][0]["text"]
                        return json.loads(raw)
                else:
                    url = f"{base_url.rstrip('/')}/chat/completions"
                    headers = {"Authorization": f"Bearer {api_key}"}
                    payload = {
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                    }
                    resp = _ai_session.post(url, headers=headers, json=payload, timeout=(2.0, 6.0))
                    if resp.status_code == 200:
                        content = resp.json()["choices"][0]["message"]["content"]
                        if "```json" in content:
                            content = content.split("```json")[1].split("```")[0].strip()
                        elif "```" in content:
                            content = content.split("```")[1].split("```")[0].strip()
                        return json.loads(content)
            except Exception as e:
                print(f"[AI API Warning] {e}")

        # 2. 显式配置了本地 Ollama 时才尝试（绕过系统代理并优选轻量 GPU 模型）
        if provider == "ollama" or "11434" in base_url:
            try:
                chosen_model = model
                if not chosen_model or chosen_model == "gemini-1.5-flash":
                    try:
                        from translation_service import get_preferred_ollama_model
                        chosen_model = get_preferred_ollama_model() or "qwen2.5:3b"
                    except Exception:
                        chosen_model = "qwen2.5:3b"
                ollama_prompt = (
                    "请对以下内容进行一句话总结与关键词提取，必须返回JSON格式：\n"
                    '{"summary": "核心观点", "key_points": ["要点1", "要点2"], "tags": ["标签1", "标签2"], "wikilinks": ["主题1", "主题2"]}\n\n'
                    f"内容：\n{text[:1000]}"
                )
                payload = {
                    "model": chosen_model,
                    "prompt": ollama_prompt,
                    "stream": False,
                    "format": "json",
                    "options": {"temperature": 0.2, "num_predict": 180, "num_ctx": 2048},
                }
                if "qwen3" in chosen_model.lower():
                    payload["think"] = False
                resp = _local_ai_session.post("http://127.0.0.1:11434/api/generate", json=payload, timeout=(0.4, 6.0))
                if resp.status_code == 200:
                    raw_out = resp.json().get("response", "").strip()
                    if raw_out:
                        parsed = json.loads(raw_out)
                        if isinstance(parsed, dict) and parsed.get("summary"):
                            return parsed
            except Exception:
                pass

        # 3. <0.5ms 毫秒级启发式提取兜底
        return self._heuristic_fallback(text, is_translation)

    def _heuristic_fallback(self, text: str, is_translation: bool = False):
        """免 API 的极速启发式要点提取器"""
        clean = text.strip()
        lines = [l.strip() for l in clean.split("\n") if l.strip()]
        first_line = lines[0] if lines else clean[:60]
        summary = first_line[:60] + ("..." if len(first_line) > 60 else "")

        if len(lines) > 1:
            key_points = [l[:50] for l in lines[1:3]]
        else:
            key_points = [summary] if summary else []

        tags = ["素材"]
        wikilinks = ["知识管理"]

        if is_translation or "翻译" in text or re.search(r"[a-zA-Z]{4,}", text):
            tags.extend(["外文素材", "截图翻译"])
            wikilinks.extend(["外语学习", "内容创作"])
        else:
            tags.extend(["闪念速记", "选题灵感"])
            wikilinks.extend(["自媒体素材", "思考随笔"])

        return {
            "summary": summary,
            "key_points": key_points[:2],
            "tags": list(dict.fromkeys(tags))[:3],
            "wikilinks": list(dict.fromkeys(wikilinks))[:3],
        }
