import json
import re
import time
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from translation_service import (
    DEFAULT_GLOSSARY,
    TARGET_LANG_LABELS,
    TranslationService,
    _cache_get,
    _cache_put,
    _dml_warmed_up,
    _get_rapid_ocr,
    _is_likely_blank_image,
    _local_http_session,
    get_preferred_ollama_model,
    protect_segments,
    restore_segments,
)

_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _get_font(size: int, bold: bool = False):
    key = ("bold" if bold else "reg", int(size))
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    candidates = ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "arial.ttf") if bold else ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "arial.ttf")
    for name in candidates:
        try:
            f = ImageFont.truetype(name, int(size))
            _FONT_CACHE[key] = f
            return f
        except Exception:
            continue
    return ImageFont.load_default()


def _normalize_ocr_tokens(text: str) -> str:
    """清理常见 OCR 数字/标点微空格（如 '127.0.0. 1:9222' -> '127.0.0.1:9222'）"""
    s = (text or "").strip()
    s = re.sub(
        r"\b(\d{1,3})\s*\.\s*(\d{1,3})\s*\.\s*(\d{1,3})\s*\.\s*(\d{1,3})(?:\s*:\s*(\d{2,5}))?\b",
        lambda m: f"{m.group(1)}.{m.group(2)}.{m.group(3)}.{m.group(4)}" + (f":{m.group(5)}" if m.group(5) else ""),
        s,
    )
    return s


def extract_ocr_blocks(pil_image: Image.Image) -> list[dict]:
    """提取带精确像素边界框的 OCR 文本行（优先 DirectML GPU RapidOCR）"""
    global _dml_warmed_up
    if _is_likely_blank_image(pil_image):
        return []

    img_rgb = pil_image.convert("RGB")
    orig_w, orig_h = img_rgb.size
    max_dim = max(orig_w, orig_h)

    scale = 1.0
    if max_dim < 950:
        scale = min(1.5, 1100.0 / max(1, max_dim))
    elif max_dim > 1600:
        scale = 1600.0 / max_dim

    if abs(scale - 1.0) > 0.02:
        resample = Image.Resampling.BICUBIC if scale > 1.0 else Image.Resampling.BILINEAR
        proc_img = img_rgb.resize(
            (max(1, int(round(orig_w * scale))), max(1, int(round(orig_h * scale)))),
            resample,
        )
    else:
        proc_img = img_rgb

    lines: list[dict] = []
    ocr_engine = _get_rapid_ocr()
    if ocr_engine is not None:
        try:
            result, _ = ocr_engine(np.array(proc_img), use_det=True, use_cls=False, use_rec=True)
            _dml_warmed_up = True
            for item in result or []:
                if not item or len(item) < 2:
                    continue
                pts, raw_txt = item[0], item[1]
                txt = _normalize_ocr_tokens(str(raw_txt))
                if not txt:
                    continue
                xs = [float(p[0]) / scale for p in pts]
                ys = [float(p[1]) / scale for p in pts]
                x1 = max(0, min(orig_w - 1, int(round(min(xs)))))
                y1 = max(0, min(orig_h - 1, int(round(min(ys)))))
                x2 = max(x1 + 2, min(orig_w, int(round(max(xs)))))
                y2 = max(y1 + 2, min(orig_h, int(round(max(ys)))))
                lines.append({"box": [x1, y1, x2, y2], "text": txt})
            if lines:
                return lines
        except Exception as e:
            print(f"[InPlace OCR RapidOCR Warning] {e}")

    # 兜底 WinOCR word bounding_rect
    try:
        import winocr
        res = winocr.recognize_pil_sync(img_rgb, "zh-Hans-CN")
        for ln in (res or {}).get("lines", []):
            txt = _normalize_ocr_tokens(ln.get("text", ""))
            words = ln.get("words", [])
            if not txt or not words:
                continue
            x1 = max(0, int(round(min(w["bounding_rect"]["x"] for w in words))))
            y1 = max(0, int(round(min(w["bounding_rect"]["y"] for w in words))))
            x2 = min(orig_w, int(round(max(w["bounding_rect"]["x"] + w["bounding_rect"]["width"] for w in words))))
            y2 = min(orig_h, int(round(max(w["bounding_rect"]["y"] + w["bounding_rect"]["height"] for w in words))))
            if x2 > x1 and y2 > y1:
                lines.append({"box": [x1, y1, x2, y2], "text": txt})
    except Exception as e:
        print(f"[InPlace OCR WinOCR Warning] {e}")

    return lines


def _join_block_lines(texts: list[str]) -> str:
    if not texts:
        return ""
    out = texts[0].strip()
    for raw in texts[1:]:
        nxt = raw.strip()
        if not nxt:
            continue
        if out.endswith("-") and len(out) > 1 and out[-2].isalpha():
            out = out[:-1] + nxt
        elif re.search(r"[A-Za-z0-9,.;:!?\)\]\}\"']$", out) and re.match(r"^[A-Za-z0-9(\[\{\"']", nxt):
            out = f"{out} {nxt}"
        else:
            out = f"{out}{nxt}"
    return out


def cluster_text_blocks(lines: list[dict], img_w: int, img_h: int) -> list[dict]:
    """按分栏左对齐与行距自动聚合成逻辑段落/菜单块（避免左栏导航与右栏正文串行）"""
    if not lines:
        return []

    sorted_lines = sorted(lines, key=lambda it: (it["box"][1], it["box"][0]))
    clusters: list[dict] = []

    for item in sorted_lines:
        x1, y1, x2, y2 = item["box"]
        txt = item["text"]
        lh = max(8, y2 - y1)

        best_blk = None
        best_gap = 10**9
        for blk in clusters:
            bx1, by1, bx2, by2 = blk["box"]
            avg_h = blk["avg_line_h"]
            # 同栏左对齐 + 水平投影相交 + 行高接近 + 紧凑行距
            if abs(x1 - bx1) > max(26, avg_h * 1.6):
                continue
            if min(x2, bx2) - max(x1, bx1) <= 0:
                continue
            ratio = lh / max(1.0, avg_h)
            if ratio < 0.70 or ratio > 1.42:
                continue
            v_gap = y1 - blk["last_y2"]
            max_gap = max(8.0, avg_h * 0.68)
            if v_gap < -4 or v_gap > max_gap:
                continue
            # 短小的侧栏菜单/列表标签（前后两行都不超过 28 字符）且有明显行间距时不硬合并
            if len(txt) <= 28 and len(blk["texts"][-1]) <= 28 and v_gap > max(4.0, avg_h * 0.30):
                continue
            if v_gap < best_gap:
                best_gap = v_gap
                best_blk = blk

        if best_blk is not None:
            best_blk["box"][0] = min(best_blk["box"][0], x1)
            best_blk["box"][1] = min(best_blk["box"][1], y1)
            best_blk["box"][2] = max(best_blk["box"][2], x2)
            best_blk["box"][3] = max(best_blk["box"][3], y2)
            best_blk["last_y2"] = y2
            best_blk["line_heights"].append(lh)
            best_blk["avg_line_h"] = sum(best_blk["line_heights"]) / len(best_blk["line_heights"])
            best_blk["texts"].append(txt)
        else:
            clusters.append(
                {
                    "box": [x1, y1, x2, y2],
                    "last_y2": y2,
                    "line_heights": [lh],
                    "avg_line_h": float(lh),
                    "texts": [txt],
                }
            )

    out_blocks = []
    for blk in clusters:
        merged = _join_block_lines(blk["texts"])
        if merged:
            out_blocks.append(
                {
                    "box": blk["box"],
                    "text": merged,
                    "line_count": len(blk["texts"]),
                    "avg_line_h": blk["avg_line_h"],
                }
            )
    out_blocks.sort(key=lambda b: (b["box"][1], b["box"][0]))
    return out_blocks


def _protect_ui_segments(text: str) -> tuple[str, list[tuple[str, str]]]:
    """在基础 URL/行内代码保护上，额外保护 IP:Port（如 127.0.0.1:9222）"""
    protected, mapping = protect_segments(text)
    idx = len(mapping)

    def _sub_ip(match):
        nonlocal idx
        tok = f"__OC_KEEP_{idx}__"
        mapping.append((tok, match.group(0)))
        idx += 1
        return tok

    protected = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{2,5})?\b", _sub_ip, protected)
    return protected, mapping


def _batch_gpu_translate(
    indexed_texts: list[tuple[int, str]],
    target_lang: str,
    model: str,
) -> dict[int, str]:
    """单次批量送入本地 GPU 模型翻译所有带编号文本块"""
    lang_desc = TARGET_LANG_LABELS.get(target_lang, target_lang)
    joined_all = " ".join(t for _, t in indexed_texts)
    relevant = [f"{k}->{v}" for k, v in DEFAULT_GLOSSARY.items() if k.lower() in joined_all.lower() and v != k]
    glossary_hint = f"术语：{', '.join(relevant)}。" if relevant else ""

    lines_in = "\n".join(f"[{idx}] {txt}" for idx, txt in indexed_texts)
    sys_msg = (
        f"你是专业软件界面与文档翻译助手。请将每条带 [编号] 的内容精准自然地翻译为{lang_desc}。"
        "要求：1) 逐条保留原 [编号] 前缀（例如 [0] 译文），每条占一行；"
        "2) 若 OCR 存在英文粘连词（如 Remotedebugging、foragents），按正常语义拆开后再翻译；"
        "3) 原样保留任何 __OC_KEEP_x__ 占位符；"
        f"4) 只输出编号译文行，禁止输出原文或多余解释。{glossary_hint}"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": f"请翻译为{lang_desc}：\n{lines_in}"},
        ],
        "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": 0.1, "num_predict": 1400, "num_ctx": 2048},
    }
    if "qwen3" in model.lower():
        payload["think"] = False

    out_map: dict[int, str] = {}
    try:
        resp = _local_http_session.post("http://127.0.0.1:11434/api/chat", json=payload, timeout=(0.6, 20.0))
        if resp.status_code == 200:
            content = (resp.json().get("message") or {}).get("content", "")
            cur_idx = None
            buf: list[str] = []
            for raw_ln in content.splitlines():
                ln = raw_ln.strip()
                if not ln:
                    continue
                m = re.match(r"^\[(\d+)\]\s*(.*)$", ln)
                if m:
                    if cur_idx is not None and buf:
                        out_map[cur_idx] = " ".join(buf).strip()
                    cur_idx = int(m.group(1))
                    buf = [m.group(2).strip()] if m.group(2).strip() else []
                elif cur_idx is not None:
                    buf.append(ln)
            if cur_idx is not None and buf:
                out_map[cur_idx] = " ".join(buf).strip()
    except Exception as e:
        print(f"[Batch GPU Translate Warning] {e}")
    return out_map


def batch_translate_blocks(blocks: list[dict], target_lang: str = "zh-CN", engine: str = "gpu") -> list[str]:
    """批量翻译所有图像文本块（优先命中缓存 -> 本地 GPU 单批翻译 -> 未命中项并发/快速兜底）"""
    if not blocks:
        return []

    cache_eng = "gpu" if engine in ("gpu", "dual") else "auto"
    results = [""] * len(blocks)
    pending: list[tuple[int, str, list[tuple[str, str]], str]] = []

    for i, blk in enumerate(blocks):
        raw_text = blk["text"]
        hit = _cache_get(raw_text, target_lang, cache_eng)
        if hit:
            results[i] = hit
        else:
            prot, mapping = _protect_ui_segments(raw_text)
            pending.append((i, prot, mapping, raw_text))

    if not pending:
        return results

    pref_model = get_preferred_ollama_model() if engine in ("gpu", "dual") else ""
    if pref_model:
        gpu_map = _batch_gpu_translate([(idx, prot) for idx, prot, _, _ in pending], target_lang, pref_model)
        still_missing = []
        for idx, prot, mapping, raw_text in pending:
            val = gpu_map.get(idx, "").strip()
            if val:
                restored = restore_segments(val, mapping)
                results[idx] = restored
                _cache_put(raw_text, target_lang, cache_eng, restored)
            else:
                still_missing.append((idx, prot, mapping, raw_text))
        pending = still_missing

    for idx, prot, mapping, raw_text in pending:
        tr = TranslationService.translate_text(raw_text, target_lang=target_lang, engine="auto")
        if tr and not tr.startswith("("):
            results[idx] = tr
            _cache_put(raw_text, target_lang, "auto", tr)
        else:
            results[idx] = raw_text

    return results


def _sample_bg_and_fg(arr: np.ndarray, box: list[int], line_count: int, avg_h: float):
    """采样文字块外圈中位底色，并识别前置彩色图标/复选框边界及前景色（保留蓝色超链接色感）"""
    img_h, img_w = arr.shape[:2]
    x1, y1, x2, y2 = box

    # 1. 取外沿 2-3px 像素估算真实底色
    sx1, sy1 = max(0, x1 - 3), max(0, y1 - 3)
    sx2, sy2 = min(img_w, x2 + 3), min(img_h, y2 + 3)
    patch = arr[sy1:sy2, sx1:sx2]
    border_pixels = []
    if sy1 < y1:
        border_pixels.append(arr[sy1:y1, sx1:sx2].reshape(-1, 3))
    if y2 < sy2:
        border_pixels.append(arr[y2:sy2, sx1:sx2].reshape(-1, 3))
    if sx1 < x1:
        border_pixels.append(arr[y1:y2, sx1:x1].reshape(-1, 3))
    if x2 < sx2:
        border_pixels.append(arr[y1:y2, x2:sx2].reshape(-1, 3))

    if border_pixels:
        ring = np.vstack(border_pixels)
        med = np.median(ring, axis=0)
    elif patch.size > 0:
        med = np.median(patch.reshape(-1, 3), axis=0)
    else:
        med = np.array([255.0, 255.0, 255.0])
    bg_rgb = (int(med[0]), int(med[1]), int(med[2]))

    # 2. 若左侧有彩色图标/勾选框（如蓝色复选框），保留图标不覆盖
    draw_x1 = x1
    if line_count == 1 and (x2 - x1) > 36:
        probe_w = min(x2 - 8, x1 + max(24, int(avg_h * 1.6)))
        if probe_w > x1 + 8:
            sub = arr[y1:y2, x1:probe_w].astype(np.float32)
            diff = np.linalg.norm(sub - np.array(bg_rgb, dtype=np.float32), axis=2)
            sat = np.max(sub, axis=2) - np.min(sub, axis=2)
            col_has_colored = np.any((diff > 45) & (sat > 55), axis=0)
            col_has_any = np.any(diff > 35, axis=0)
            if np.any(col_has_colored[: min(len(col_has_colored), 14)]):
                # 找彩色图形后的第一个空白列隙
                saw_color = False
                gap_start = None
                for ci in range(len(col_has_any)):
                    if col_has_colored[ci]:
                        saw_color = True
                        gap_start = None
                    elif saw_color and not col_has_any[ci]:
                        if gap_start is None:
                            gap_start = ci
                        if (ci - gap_start) >= 2:
                            # 往右找到正文起点
                            for cj in range(ci, len(col_has_any)):
                                if col_has_any[cj]:
                                    draw_x1 = x1 + cj
                                    break
                            break

    # 3. 前景色感知（浅底深墨、深底亮白；蓝色超链接保留蓝色）
    lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
    inner = arr[y1:y2, draw_x1:x2].astype(np.float32)
    fg_color = (29, 33, 41) if lum >= 140 else (244, 245, 248)
    has_link_color = False
    if inner.size > 0:
        dist = np.linalg.norm(inner - np.array(bg_rgb, dtype=np.float32), axis=2)
        fg_pts = inner[dist > 45]
        if len(fg_pts) >= 6:
            fg_med = np.median(fg_pts, axis=0)
            fg_sat = float(np.max(fg_med) - np.min(fg_med))
            if fg_sat > 60:
                has_link_color = True
                fg_color = (int(fg_med[0]), int(fg_med[1]), int(fg_med[2]))

    return bg_rgb, draw_x1, fg_color, has_link_color


def _wrap_text_to_width(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    """兼容中英混排的像素级精确换行"""
    if max_w <= 12 or not text:
        return [text] if text else []

    lines: list[str] = []
    cur = ""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            lines.append(cur.rstrip())
            cur = ""
            i += 1
            continue
        # 若遇到连续 ASCII 单词或 IP，尽量整词换行
        if ch.isascii() and (ch.isalnum() or ch in "._:-/"):
            j = i
            while j < n and text[j].isascii() and (text[j].isalnum() or text[j] in "._:-/"):
                j += 1
            token = text[i:j]
            cand = (cur + token) if cur else token
            if draw.textlength(cand, font=font) <= max_w:
                cur = cand
                i = j
                continue
            elif cur:
                lines.append(cur.rstrip())
                cur = ""
                if draw.textlength(token, font=font) <= max_w:
                    cur = token
                    i = j
                    continue

        cand = cur + ch
        if not cur or draw.textlength(cand, font=font) <= max_w:
            cur = cand
        else:
            lines.append(cur.rstrip())
            cur = ch.lstrip()
        i += 1

    if cur:
        lines.append(cur.rstrip())
    return lines


def render_translated_overlay(pil_image: Image.Image, blocks: list[dict], translations: list[str]) -> Image.Image:
    """将译文无缝回填覆盖到原图位置，自动匹配底色、前景色、字号与换行"""
    canvas_img = pil_image.convert("RGB")
    if not blocks:
        return canvas_img

    arr = np.asarray(canvas_img)
    img_w, img_h = canvas_img.size
    draw = ImageDraw.Draw(canvas_img)

    # 预计算每块底色与有效起点，避免向右扩展时撞到右侧其他文本块
    meta = []
    for idx, blk in enumerate(blocks):
        tr = translations[idx] if idx < len(translations) else blk["text"]
        bg_rgb, draw_x1, fg_rgb, is_link = _sample_bg_and_fg(arr, blk["box"], blk["line_count"], blk["avg_line_h"])
        meta.append((blk, tr, bg_rgb, draw_x1, fg_rgb, is_link))

    for idx, (blk, tr, bg_rgb, draw_x1, fg_rgb, is_link) in enumerate(meta):
        x1, y1, x2, y2 = blk["box"]
        line_count = blk["line_count"]
        avg_h = blk["avg_line_h"]

        # 单行文本向右探路留余量（不越过同一水平线上的右侧其他块，也不踏入不同底色区域）
        max_right = min(img_w - 4, x2 + 2)
        if line_count == 1:
            right_limit = min(img_w - 4, x2 + 64)
            for j, (ob, _, _, _, _, _) in enumerate(meta):
                if j == idx:
                    continue
                ox1, oy1, ox2, oy2 = ob["box"]
                if min(y2, oy2) - max(y1, oy1) > 0 and ox1 > x2:
                    right_limit = min(right_limit, ox1 - 8)
            mid_y = (y1 + y2) // 2
            probe_x = x2 + 2
            bg_vec = np.array(bg_rgb, dtype=np.float32)
            while probe_x < right_limit:
                if np.linalg.norm(arr[mid_y, probe_x].astype(np.float32) - bg_vec) > 22:
                    break
                probe_x += 1
            max_right = max(x2 + 2, probe_x)

        patch_x1 = max(0, draw_x1 - 2)
        patch_y1 = max(0, y1 - 1)
        patch_x2 = min(img_w, max_right)
        patch_y2 = min(img_h, y2 + 2)
        draw.rectangle([patch_x1, patch_y1, patch_x2, patch_y2], fill=bg_rgb)

        avail_w = max(20, patch_x2 - draw_x1 - 2)
        avail_h = max(12, y2 - y1)
        is_bold = (avg_h >= 21.0 and line_count == 1)

        init_size = max(11, min(30, int(round(avg_h * (0.78 if line_count == 1 else 0.72)))))
        chosen_font = _get_font(init_size, bold=is_bold)
        chosen_lines = [tr]
        chosen_lh = init_size * 1.25

        for sz in range(init_size, 9, -1):
            fnt = _get_font(sz, bold=is_bold)
            wrapped = _wrap_text_to_width(draw, tr, fnt, avail_w)
            lh = max(sz + 3, int(round(sz * 1.28)))
            total_h = len(wrapped) * lh
            if line_count == 1:
                if len(wrapped) == 1 or sz <= 11:
                    chosen_font, chosen_lines, chosen_lh = fnt, wrapped, lh
                    break
            elif total_h <= avail_h + 6 or sz <= 11:
                chosen_font, chosen_lines, chosen_lh = fnt, wrapped, lh
                break

        if line_count == 1 and len(chosen_lines) == 1:
            bbox = draw.textbbox((0, 0), chosen_lines[0], font=chosen_font)
            th = bbox[3] - bbox[1]
            ty = y1 + max(0, (avail_h - th) // 2) - bbox[1]
            draw.text((draw_x1, ty), chosen_lines[0], fill=fg_rgb, font=chosen_font)
            if is_link:
                uy = min(img_h - 1, ty + bbox[3] + 1)
                tw = int(draw.textlength(chosen_lines[0], font=chosen_font))
                draw.line([(draw_x1, uy), (min(patch_x2, draw_x1 + tw), uy)], fill=fg_rgb, width=1)
        else:
            cur_y = y1
            for ln in chosen_lines:
                if cur_y + chosen_lh > patch_y2 + 12 and cur_y > y1:
                    break
                draw.text((draw_x1, cur_y), ln, fill=fg_rgb, font=chosen_font)
                cur_y += chosen_lh

    return canvas_img


def translate_image_in_place(pil_image: Image.Image, target_lang: str = "zh-CN", engine: str = "gpu") -> dict:
    """完整原位图片翻译流水线：坐标识别 -> 分栏聚块 -> 单批翻译 -> 无缝回填渲染"""
    t0 = time.perf_counter()
    raw_lines = extract_ocr_blocks(pil_image)
    w, h = pil_image.size
    blocks = cluster_text_blocks(raw_lines, w, h)
    translations = batch_translate_blocks(blocks, target_lang=target_lang, engine=engine)
    translated_img = render_translated_overlay(pil_image, blocks, translations)
    elapsed_ms = (time.perf_counter() - t0) * 1000

    orig_joined = "\n\n".join(b["text"] for b in blocks)
    tr_joined = "\n\n".join(translations)
    return {
        "translated_image": translated_img,
        "blocks": blocks,
        "translations": translations,
        "original_text": orig_joined,
        "translated_text": tr_joined,
        "block_count": len(blocks),
        "elapsed_ms": elapsed_ms,
    }
