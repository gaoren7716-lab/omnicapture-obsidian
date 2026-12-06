import os
import re
import json
import threading
from datetime import datetime
from pathlib import Path
from PIL import Image

_lock = threading.Lock()


def extract_inline_tags(text: str) -> list[str]:
    """从正文提取内联 #标签（排除 Markdown 标题 '# 标题' 与 URL 锚点 '#section'）"""
    if not text:
        return []
    # 剔除 URL 避免误匹配锚点
    cleaned = re.sub(r"https?://\S+", " ", text)
    pattern = r"(?:^|(?<=[\s,，。；;、()\[\]【】]))#([A-Za-z0-9_\-\u4e00-\u9fff]{1,32})"
    return list(dict.fromkeys(re.findall(pattern, cleaned)))


class ObsidianWriter:
    def __init__(self, config_path=None):
        if config_path is None:
            self.config_path = Path(__file__).resolve().parent.parent / "config.json"
        else:
            self.config_path = Path(config_path)
        self.reload_config()

    def reload_config(self):
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                self.config = json.load(f)
        except Exception:
            self.config = {
                "obsidian_vault_path": os.path.expanduser("~/Documents/Obsidian Vault"),
                "daily_notes_folder": "每日闪记",
                "attachments_folder": "attachments",
                "inbox_folder": "收件箱",
                "save_mode": "daily_append",
            }
        self.vault_path = Path(self.config.get("obsidian_vault_path", ""))
        self.daily_folder = self.vault_path / self.config.get("daily_notes_folder", "每日闪记")
        self.attachments_folder = self.vault_path / self.config.get("attachments_folder", "attachments")
        self.inbox_folder = self.vault_path / self.config.get("inbox_folder", "收件箱")

        for folder in [self.vault_path, self.daily_folder, self.attachments_folder, self.inbox_folder]:
            if folder and not folder.exists():
                folder.mkdir(parents=True, exist_ok=True)

    def _get_today_daily_file(self):
        self.reload_config()
        today_str = datetime.now().strftime("%Y-%m-%d")
        daily_file = self.daily_folder / f"{today_str}.md"
        if not daily_file.exists():
            header = f"# 📅 {today_str} 随手记与素材捕获\n\n---\n\n"
            with open(daily_file, "w", encoding="utf-8") as f:
                f.write(header)
        return daily_file

    def _unique_attachment_path(self, prefix: str = "img", ext: str = "png"):
        now = datetime.now()
        ms = now.microsecond // 1000
        base_ts = f"{now.strftime('%Y%m%d_%H%M%S')}_{ms:03d}"
        filename = f"{prefix}_{base_ts}.{ext}"
        abs_path = self.attachments_folder / filename
        counter = 1
        while abs_path.exists():
            filename = f"{prefix}_{base_ts}_{counter}.{ext}"
            abs_path = self.attachments_folder / filename
            counter += 1

        rel_folder = self.config.get("attachments_folder", "attachments").strip("/\\").replace("\\", "/")
        wikilink_target = f"{rel_folder}/{filename}" if rel_folder else filename
        return filename, abs_path, wikilink_target

    def save_image_attachment(self, pil_image: Image.Image, prefix: str = "jot") -> dict:
        """仅保存图片至 Obsidian 附件目录，不额外写入日记条目（防止闪记附带截图双写）"""
        with _lock:
            self.reload_config()
            _, abs_image_path, wikilink_target = self._unique_attachment_path(prefix=prefix, ext="png")
            pil_image.save(abs_image_path, format="PNG")
            return {
                "status": "success",
                "image": str(abs_image_path),
                "wikilink_target": wikilink_target,
                "wikilink": f"![[{wikilink_target}]]",
            }

    def _write_to_daily_file(self, content_block: str):
        """将内容块智能写入今日日记，精确匹配二级标题锚点并兼容 CRLF/LF"""
        daily_file = self._get_today_daily_file()
        anchor = self.config.get("daily_anchor_heading", "").strip()
        block = content_block.strip()

        if not anchor:
            with open(daily_file, "a", encoding="utf-8") as f:
                f.write("\n" + block + "\n\n---\n")
            return daily_file

        with open(daily_file, "r", encoding="utf-8") as f:
            raw_text = f.read()

        # 统一换行符后再按行查找锚点，防止 CRLF 偏移错乱
        file_text = raw_text.replace("\r\n", "\n")
        lines = file_text.split("\n")

        anchor_line_idx = None
        for idx, line in enumerate(lines):
            if line.strip() == anchor:
                anchor_line_idx = idx
                break

        if anchor_line_idx is None:
            base = file_text.rstrip()
            new_text = (base + "\n\n" if base else "") + f"{anchor}\n\n{block}\n\n---\n"
        else:
            # 查找锚点之后的下一个同级或更高级标题（# / ##）
            insert_line_idx = len(lines)
            for idx in range(anchor_line_idx + 1, len(lines)):
                s_line = lines[idx].strip()
                if s_line.startswith("# ") or s_line.startswith("## "):
                    insert_line_idx = idx
                    break

            before_lines = lines[:insert_line_idx]
            after_lines = lines[insert_line_idx:]

            prefix = "\n".join(before_lines).rstrip()
            suffix = "\n".join(after_lines).lstrip("\n")

            if suffix:
                new_text = prefix + "\n\n" + block + "\n\n" + suffix
                if not new_text.endswith("\n"):
                    new_text += "\n"
            else:
                new_text = prefix + "\n\n" + block + "\n"

        with open(daily_file, "w", encoding="utf-8") as f:
            f.write(new_text)

        return daily_file

    def _build_quick_jot_lines(self, time_str: str, text: str, tags: list = None, images: list = None,
                               quote: str = "", context: dict = None, ai_data: dict = None):
        """组装闪记 Markdown 行结构（兼容日记追加与独立卡片）"""
        raw_text = (text or "").strip()
        is_slash_todo = raw_text.lower().startswith("/todo ")
        if is_slash_todo:
            clean_text = raw_text[6:].strip()
        else:
            clean_text = raw_text

        merged_tags = [t.lstrip("#").strip() for t in (tags or []) if t and t.lstrip("#").strip()]
        for inline_tag in extract_inline_tags(clean_text):
            if inline_tag not in merged_tags:
                merged_tags.append(inline_tag)
        if ai_data and ai_data.get("tags"):
            for at in ai_data["tags"]:
                at_clean = str(at).lstrip("#").strip()
                if at_clean and at_clean not in merged_tags:
                    merged_tags.append(at_clean)

        tag_str = " ".join([f"#{t}" for t in merged_tags])

        is_todo = (
            is_slash_todo
            or "待办" in merged_tags
            or clean_text.startswith("- [ ]")
            or clean_text.startswith("- [x]")
            or clean_text.startswith("- [X]")
            or clean_text.startswith("- ")
        )

        if is_todo:
            title_line = f"### {time_str} 📋 待办闪记 {tag_str}".strip()
        elif quote and quote.strip():
            title_line = f"### {time_str} 💡 摘录与灵感思考 {tag_str}".strip()
        else:
            title_line = f"### {time_str} 💡 随手灵感 {tag_str}".strip()

        lines = [title_line]

        if clean_text:
            if is_todo:
                for raw_line in clean_text.splitlines():
                    s = raw_line.strip()
                    if not s:
                        continue
                    if s.startswith(("- [ ]", "- [x]", "- [X]")):
                        lines.append(s)
                    elif s.startswith("- "):
                        lines.append(f"- [ ] {s[2:].strip()}")
                    else:
                        lines.append(f"- [ ] {s}")
            else:
                text_lines = [l.rstrip() for l in clean_text.splitlines() if l.strip()]
                if len(text_lines) == 1:
                    lines.append(f"- **思考心流**：{text_lines[0]}")
                else:
                    lines.append(f"- **思考心流**：{text_lines[0]}")
                    for extra_line in text_lines[1:]:
                        lines.append(f"  {extra_line}")

        if quote and quote.strip():
            quote_lines = quote.strip().splitlines()
            formatted_quote = "\n> ".join(quote_lines)
            lines.append(f"> [!quote] 选中文本摘录\n> {formatted_quote}")

        if images:
            for img_rel in images:
                lines.append(f"> 附带截图: ![[{img_rel}]]")

        if ai_data:
            lines.append("> [!tip] 🤖 AI 智能提炼与双链")
            if ai_data.get("summary"):
                lines.append(f"> - **💡 核心观点**: {ai_data['summary']}")
            if ai_data.get("key_points"):
                lines.append("> - **📌 价值提炼**:")
                for pt in ai_data["key_points"]:
                    lines.append(f">   - {pt}")
            if ai_data.get("wikilinks"):
                links_str = " | ".join([f"[[{str(w).strip('[]')}]]" for w in ai_data["wikilinks"] if w])
                if links_str:
                    lines.append(f"> - **🔗 双链主题**: {links_str}")

        if context:
            app_name = context.get("app", "")
            src_title = context.get("title", "")
            src_url = context.get("url", "")

            if src_title or app_name or src_url:
                if src_url and src_title:
                    src_str = f"[{src_title}]({src_url})"
                elif src_title:
                    src_str = src_title
                else:
                    src_str = src_url or app_name

                app_str = f" (来自 {app_name})" if app_name and app_name not in src_str else ""
                lines.append(f"- 来源出处: {src_str}{app_str}")

        return lines, merged_tags

    def save_quick_jot(self, text: str, tags: list = None, images: list = None, quote: str = "", context: dict = None, ai_data: dict = None):
        """双轨自适应智能沉淀：支持思考、/todo与#内联标签、AI提炼、划词引用、多图与来源溯源"""
        with _lock:
            now = datetime.now()
            time_str = now.strftime("%H:%M:%S")
            lines, _ = self._build_quick_jot_lines(
                time_str=time_str,
                text=text,
                tags=tags,
                images=images,
                quote=quote,
                context=context,
                ai_data=ai_data,
            )
            content_block = "\n".join(lines)
            daily_file = self._write_to_daily_file(content_block)

            return {
                "status": "success",
                "file": str(daily_file),
                "time": time_str,
            }

    def save_quick_jot_as_card(self, text: str, tags: list = None, images: list = None, quote: str = "", context: dict = None, ai_data: dict = None):
        """将长思考/深摘录保存为收件箱中的独立知识卡片（含 YAML Frontmatter）"""
        with _lock:
            self.reload_config()
            now = datetime.now()
            time_str = now.strftime("%H:%M:%S")
            lines, merged_tags = self._build_quick_jot_lines(
                time_str=time_str,
                text=text,
                tags=tags,
                images=images,
                quote=quote,
                context=context,
                ai_data=ai_data,
            )
            if not merged_tags:
                merged_tags = ["闪念卡片"]

            seed = (text or quote or "随手灵感").strip().splitlines()[0]
            seed = re.sub(r'[\\/:*?"<>|\r\n]+', " ", seed).strip() or "随手灵感"
            short_title = seed[:24].strip()

            base_name = f"{now.strftime('%Y-%m-%d_%H%M%S')}_{short_title}"
            target_file = self.inbox_folder / f"{base_name}.md"
            idx = 1
            while target_file.exists():
                target_file = self.inbox_folder / f"{base_name}_{idx}.md"
                idx += 1

            tag_yaml = "\n".join([f"  - {t}" for t in merged_tags])
            app_val = (context or {}).get("app", "").replace('"', '\\"')
            src_title_val = (context or {}).get("title", "").replace('"', '\\"')
            safe_title_yaml = short_title.replace('"', '\\"')

            body = "\n".join(lines[1:]) if len(lines) > 1 else ""
            card_md = (
                f"---\n"
                f'title: "{safe_title_yaml}"\n'
                f"date: {now.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f'source_app: "{app_val}"\n'
                f'source_title: "{src_title_val}"\n'
                f"tags:\n{tag_yaml}\n"
                f"---\n\n"
                f"# {short_title}\n\n"
                f"{body}\n"
            )
            with open(target_file, "w", encoding="utf-8") as f:
                f.write(card_md)

            return {
                "status": "success",
                "file": str(target_file),
                "time": time_str,
            }

    def get_recent_today_entries(self, limit: int = 5) -> list[dict]:
        """读取今日日记最近 N 条捕获记录（倒序），用于闪念窗今日回看抽屉"""
        with _lock:
            self.reload_config()
            today_str = datetime.now().strftime("%Y-%m-%d")
            daily_file = self.daily_folder / f"{today_str}.md"
            if not daily_file.exists():
                return []
            try:
                content = daily_file.read_text(encoding="utf-8").replace("\r\n", "\n")
            except Exception:
                return []

            matches = list(re.finditer(r"^###\s+(\d{2}:\d{2}:\d{2})\s+(.+)$", content, re.MULTILINE))
            if not matches:
                return []

            entries = []
            for i, m in enumerate(matches):
                start = m.start()
                end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
                block = content[start:end].strip()
                # 截止到下一个一级或二级标题之前
                next_sec = re.search(r"^\n*#{1,2}\s+", block, re.MULTILINE)
                if next_sec:
                    block = block[:next_sec.start()].strip()

                body_lines = [
                    l.strip() for l in block.splitlines()[1:]
                    if l.strip() and not l.strip().startswith("---")
                ]
                preview_src = body_lines[0] if body_lines else m.group(2).strip()
                preview_clean = re.sub(r"^[>\-\*\s]+", "", preview_src)
                preview_clean = re.sub(r"\*\*(.+?)\*\*", r"\1", preview_clean)
                if len(preview_clean) > 46:
                    preview_clean = preview_clean[:46] + "..."

                entries.append({
                    "time": m.group(1),
                    "header": m.group(2).strip(),
                    "preview": preview_clean,
                    "raw": block,
                })

            entries.reverse()
            return entries[:limit]

    def save_web_clip(self, text: str, comment: str = "", url: str = "", title: str = "", tags: list = None):
        """Save selected text and comment from a webpage."""
        with _lock:
            now = datetime.now()
            time_str = now.strftime("%H:%M:%S")
            tags = tags or ["素材", "网页剪藏"]
            tag_str = " ".join([f"#{t.lstrip('#')}" for t in tags if t])

            display_title = title.strip() or url or "未知网页"
            source_link = f"[{display_title}]({url})" if url else display_title

            lines = [f"### 🔖 {time_str} 网页标注 {tag_str}".strip()]
            lines.append(f"- **来源**: {source_link}")

            quote_text = "\n> ".join(text.strip().split("\n"))
            lines.append(f"> {quote_text}")

            if comment and comment.strip():
                lines.append(f"\n**💭 我的批注**: {comment.strip()}")

            content_to_append = "\n".join(lines)
            daily_file = self._write_to_daily_file(content_to_append)

            return {
                "status": "success",
                "file": str(daily_file),
                "time": time_str,
            }

    def save_screenshot(self, pil_image: Image.Image, note: str = "", source_url: str = "", tags: list = None):
        """Save a screenshot directly into attachments folder and reference in daily note."""
        with _lock:
            self.reload_config()
            now = datetime.now()
            time_str = now.strftime("%H:%M:%S")
            _, abs_image_path, wikilink_target = self._unique_attachment_path(prefix="screenshot", ext="png")
            pil_image.save(abs_image_path, format="PNG")

            tags = tags or ["截图", "视觉素材"]
            tag_str = " ".join([f"#{t.lstrip('#')}" for t in tags if t])

            lines = [f"### 📸 {time_str} 屏幕截图 {tag_str}".strip()]
            if source_url:
                lines.append(f"- **来源**: {source_url}")

            lines.append(f"\n![[{wikilink_target}]]")

            if note and note.strip():
                lines.append(f"\n**📝 备注**: {note.strip()}")

            content_to_append = "\n".join(lines)
            daily_file = self._write_to_daily_file(content_to_append)

            return {
                "status": "success",
                "file": str(daily_file),
                "image": str(abs_image_path),
                "wikilink": f"![[{wikilink_target}]]",
            }

    def save_translation(self, pil_image: Image.Image, original_text: str, translated_text: str, ai_data: dict = None):
        """Save screenshot with OCR text, translation and structured AI insights directly to daily note."""
        with _lock:
            self.reload_config()
            now = datetime.now()
            time_str = now.strftime("%H:%M:%S")
            _, abs_image_path, wikilink_target = self._unique_attachment_path(prefix="trans", ext="png")
            pil_image.save(abs_image_path, format="PNG")

            tags = ["截图翻译", "素材"]
            if ai_data and ai_data.get("tags"):
                tags.extend(ai_data["tags"])
            tag_str = " ".join([f"#{t.lstrip('#')}" for t in list(dict.fromkeys(tags)) if t])

            lines = [f"### 🌐 {time_str} 截图翻译与 AI 洞察 {tag_str}".strip()]
            lines.append("> [!quote] 📸 视觉快照与中英对照")
            lines.append(f"> ![[{wikilink_target}]]")
            lines.append(">")

            orig_quote = "\n> ".join(original_text.strip().split("\n"))
            trans_quote = "\n> ".join(translated_text.strip().split("\n"))
            lines.append(f"> **📝 原文 (OCR)**:\n> {orig_quote}")
            lines.append(">")
            lines.append(f"> **🀄 中文译文**:\n> {trans_quote}")

            if ai_data:
                lines.append("\n> [!tip] 🤖 AI 智能提炼与管理")
                if ai_data.get("summary"):
                    lines.append(f"> - **💡 核心观点**: {ai_data['summary']}")
                if ai_data.get("key_points"):
                    lines.append("> - **📌 价值提取**:")
                    for pt in ai_data["key_points"]:
                        lines.append(f">   - {pt}")
                if ai_data.get("wikilinks"):
                    links_str = " | ".join([f"[[{w.strip('[]')}]]" for w in ai_data["wikilinks"] if w])
                    lines.append(f"> - **🔗 双链主题**: {links_str}")

            content_to_append = "\n".join(lines)
            daily_file = self._write_to_daily_file(content_to_append)

            return {
                "status": "success",
                "file": str(daily_file),
                "image": str(abs_image_path),
            }

    def save_ocr_text(self, pil_image: Image.Image, text: str, tags: list = None):
        """Save OCR extracted text and screenshot directly to daily note."""
        with _lock:
            self.reload_config()
            now = datetime.now()
            time_str = now.strftime("%H:%M:%S")
            _, abs_image_path, wikilink_target = self._unique_attachment_path(prefix="ocr", ext="png")
            pil_image.save(abs_image_path, format="PNG")

            tags = tags or ["文字提取", "素材"]
            tag_str = " ".join([f"#{t.lstrip('#')}" for t in list(dict.fromkeys(tags)) if t])

            lines = [f"### 📝 {time_str} 截图提取文字 {tag_str}".strip()]
            lines.append(f"\n![[{wikilink_target}]]\n")
            lines.append(text.strip())

            content_to_append = "\n".join(lines)
            daily_file = self._write_to_daily_file(content_to_append)

            return {
                "status": "success",
                "file": str(daily_file),
                "image": str(abs_image_path),
            }

    def save_full_article(self, title: str, url: str, markdown_content: str, author: str = "", tags: list = None):
        """Save full article clip as an individual card in Inbox."""
        with _lock:
            self.reload_config()
            now = datetime.now()
            file_date = now.strftime("%Y-%m-%d")

            safe_title = "".join(c for c in title if c not in r'\/:*?"<>|').strip() or "未命名剪藏"
            safe_title = safe_title[:60]
            filename = f"{file_date}_{safe_title}.md"
            target_file = self.inbox_folder / filename

            tags = tags or ["文章剪藏"]
            tag_list = "\n".join([f"  - {t.lstrip('#')}" for t in tags])
            clean_title = title.replace('"', '\\"')

            frontmatter = f"""---
title: "{clean_title}"
date: {now.strftime("%Y-%m-%d %H:%M:%S")}
source: "{url}"
author: "{author}"
tags:
{tag_list}
---

# {title}

- **原文链接**: [{url}]({url})
- **捕获时间**: {now.strftime("%Y-%m-%d %H:%M:%S")}

---

{markdown_content}
"""
            with open(target_file, "w", encoding="utf-8") as f:
                f.write(frontmatter)

            return {
                "status": "success",
                "file": str(target_file),
            }
