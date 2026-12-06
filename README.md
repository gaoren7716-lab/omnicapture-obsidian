# ⚡ OmniCapture for Obsidian

<p align="center">
  <strong>桌面与网页双轨协同的 AI 随手捕获与知识沉淀枢纽</strong><br>
  随时截图 · 像素放大镜取色 · 文字提取 (DirectML GPU) · 双段流式翻译 (`Alt+T`) · 网页划词秒翻与批注 · 全局闪念速记 · 无缝入库 Obsidian
</p>

<p align="center">
  <img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License">
  <img src="https://img.shields.io/badge/Platform-Windows-0078D6.svg?logo=windows" alt="Platform">
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12-brightgreen.svg?logo=python" alt="Python">
  <img src="https://img.shields.io/badge/Extension-Chrome%20MV3-F1502F.svg?logo=googlechrome" alt="Chrome MV3">
  <img src="https://img.shields.io/badge/Obsidian-Native%20Compatible-7C3AED.svg?logo=obsidian" alt="Obsidian">
</p>

<p align="center">
  <img src="./qiaomu_omnicapture_fusion_preview.png" alt="OmniCapture Version 3 Dual-Track Preview" width="95%"><br>
  <em>版本 3：双轨自适应智能胶囊（全局划词直录 + 窗口上下文追溯 + 苹果原生双色系）</em>
</p>
<br>
<p align="center">
  <img src="./apple_style_dual_theme_preview.png" alt="OmniCapture Apple Sequoia UI Preview" width="90%"><br>
  <em>Apple Sequoia 双色系（深色石墨 / 纯净白银）与可拖动自由悬浮窗</em>
</p>

---

## 📖 项目愿景

在日常阅读网页、看视频、文献调研或自媒体创作时，我们常常需要：
1. **随时截图**，框选重点并随手做红框/箭头/马赛克标注；
2. **快速复制**，双击或按回车就能直接粘贴到微信/文档中；
3. **提取文字 (OCR)**，图片里的文字一键提取并自动复制到剪贴板；
4. **截图翻译**，遇上外文文献/报错信息，一键整句识别并地道翻译；
5. **网页划词批注**，读文章时选中文本弹出气泡，边读边留下自己的思考；
6. **闪念速记**，灵感闪现时按快捷键呼出小窗，写完即走；
7. **统一管理**，所有图片、双语对照、AI 提炼和思考，**全部无感落库至本地 Obsidian 知识库**，自动点亮全局知识图谱。

**OmniCapture** 就是为了彻底消灭信息收集的“切换摩擦力”而生的轻量开源利器。

---

## 🌟 核心功能特性

### 1. 📸 专业截图标注、放大镜取色与屏幕贴图 (`Alt + X`)
- **全局原生热键 & 多屏虚拟桌面**：采用 Windows 内核级 `RegisterHotKey`（支持 `config.json` 自定义映射），支持多显示器全虚拟桌面捕获与 60fps 零卡顿选区拖拽；全屏常驻右上角退出按钮、右键退出与 `Esc` 退出。
- **Snipaste 级 4× 像素放大镜 & `C` 复制 HEX 色值**：拖框前光标旁实时跟随 `96×96` 十字准星放大镜并显示 `(x, y)` 与 `#RRGGBB`，按 **`C`** 一键复制色值到剪贴板。
- **紧凑双行浮动 Dock（放大清晰版）**：上行集中矩形 / 箭头 / 画笔 / 序号 / 文字 / 马赛克 + 4 色板 + 撤销；下行聚焦 贴图 / 识字 / 翻译 / 复制 / 存入 Obsidian 与关闭按钮，大幅缩短横向跨度并增大点选面积。
- **TOP 5 极简双色系 UI & 3× 超采样抗锯齿**：
  - 🌑 **深曜石 (`#141519`)** / ⚪ **瓷白晨光 (`#F5F6F8`)**，PIL 3× 超采样 LANCZOS 抗锯齿圆角与 1px 发丝边框；
  - 所有悬浮窗（闪念、OCR、翻译、贴图、设置）**均配备右上角独立矢量关闭按钮 (`✕`) 且标题栏可防出界拖动**。
- **📌 Snipaste 级屏幕贴图 (`P` 键或工具条点击)**：
  - 将带标注截图原位钉在所有窗口最顶层，左键任意拖动、**滚轮缩放 (`0.3x–3.0x`)**、**`Ctrl + 滚轮` 调透明度 (`30%–100%`)**、双击直接复制、右上角常驻关闭且悬停展开「复制 / OCR / 存库」。
- **DirectML GPU 识别 + 双段流式翻译 (`Alt + T` 全局划词秒翻)**：
  - **默认复制**：选区内**双击鼠标**或敲击 **`Enter`**，直接复制带标注截图并退出；
  - **📝 提取文字 (OCR)**：WinOCR 毫秒首轮提取 + DirectML GPU RapidOCR 后台精校（纯色/极小区域毫秒快退），自动写入剪贴板；
  - **🌐 智能翻译 & 历史抽屉**：支持全局 **`Alt + T` 划词秒翻**、有道/Google 极速首段上屏 + 本机 Ollama GPU（如 `qwen2.5:3b`）无代理 `/api/chat` 流式精译、URL/行内代码占位保护、技术术语表、SQLite WAL 持久化缓存与顶栏「历史」一键回填抽屉；
  - **💾 存入 Obsidian**：后台异步落库，绝不阻塞交互。

### 2. 🤖 AI 智能提炼与双链洞察
- 自动提取 **1句话核心观点** 与 **2-3条关键论据**；
- 自动生成 **#素材分类标签**；
- 自动推荐并挂载 **`[[Obsidian 双链主题]]`**；
- 在 Obsidian 中自动排版为标准的官方 **`[!quote]` 对照卡片** 与 **`[!tip]` 洞察卡片**。

### 3. 💡 全局双轨自适应智能胶囊 2.0 (`Alt + J`)
深度融合顶级效率工具优势与 Obsidian 原生生态，打造全流程零阻力闪记体验：
- 🎯 **全局划词免复制直录 (Selection-to-Jot)**：
  - 在任意应用（PDF、微信、浏览器、IDE、本地文档）选中文本后直接敲击 `Alt + J`，利用系统剪贴板序列号感知与还原机制，**0 剪贴板污染**自动装载为原话引用；支持点击引用右上侧「✕ 移除」动态收缩窗口。
- 🧭 **前台应用与窗口来源全自动追溯 (Context Tracking)**：
  - 自动读取活动窗口标题与进程信息（Chrome、Edge、VS Code、Cursor、飞书、微信、WPS、Acrobat 等），展示高对比度来源徽标，入库自动附带溯源出处。
- 💾 **防丢草稿箱与多图连贴 (Draft & Multi-Image)**：
  - 误按 `Esc` 或关闭窗口时自动暂存未提交内容与图片，下次呼出自动恢复；支持连续多次 `Ctrl+V` 贴入多张截图并统一归档至 `attachments/`。
- 🏷️ **内联 `#标签`、`/todo` 指令与双落库模式**：
  - 正文手打 `#效率`、`#AI写作` 自动提取入标签（自动过滤 URL 锚点）；支持 `/todo ` 指令或 `#待办` 自动转化为可勾选 `- [ ]` 任务项；
  - 支持一键切换 **「📅 日记模式」**（精准追加到指定二级标题 `daily_anchor_heading` 下）或 **「📥 独立卡片」**（在收件箱生成带 YAML Frontmatter 的独立知识卡片），并可选开启 **「🤖 AI 提炼」** 自动产出 `[!tip]` 洞察与双链。
- 🕒 **今日回看抽屉 & 全局无干扰轻提示 (HUD Toast)**：
  - 顶栏点击「🕒 今日」就地展开今日最近 5 条捕捉记录，单击即复制到剪贴板；提交或复制完成后右下角弹出不抢占焦点的灵动 HUD 提示。
- ⚙️ **可视化偏好设置 & 开机自启**：
  - 系统托盘点击 **「⚙️ 偏好设置与开机自启...」** 即可直观修改 Vault 路径、主题色系、AI API 与 Windows 开机自启开关，无需手改 JSON。

### 4. 🔖 浏览器划词秒翻、高亮与批注（Chrome / Edge 扩展）
- 在任何网页（微信公众号、知乎、技术文档、新闻）选中文本，自动防视口溢出浮现微型操作气泡：
  - **⚡ 存入Obsidian**：一秒打包原文、来源链接、文章标题与捕获时间；
  - **🌐 秒翻**：经扩展后台安全代理直连桌面端 RTX 4070 / 多引擎秒译，行内展示译文并支持一键复制或双语存库；
  - **💬 写批注**：即时展开行内小窗记录你的灵感思考；
  - **🤖 AI 提炼**：自动调用大模型提炼核心要点；
  - **🟡 网页高亮**：在当前网页上做黄色色块持久标记。
- 右键菜单同步支持「🌐 本地 GPU 秒翻选中文本」，本地 HTTP 接口严格限制仅放行扩展与回环 Origin 并自动脱敏配置密钥。
- 支持一键整篇网页文章抓取（Clean Article Clip）。

---

## 🏗️ 架构设计：双端一枢纽

```
┌─────────────────────────────────┐         ┌─────────────────────────────────┐
│     网页扩展 (Chrome/Edge MV3)    │         │      桌面宿主 (Python/Tkinter)   │
│  - 划词高亮 (Highlight)         │         │  - 全局闪念小窗 (Alt+J)         │
│  - 行内批注 (Annotation)        │         │  - 截图标注/文字提取 (Alt+X)    │
│  - 页面一键剪藏 (Full Clip)     │         │  - 截图翻译与 AI 深度分析       │
└────────────────┬────────────────┘         └────────────────┬────────────────┘
                 │                                           │
                 │ HTTP POST (http://127.0.0.1:27123)        │ 内部事件线程安全队列
                 └─────────────────────┬─────────────────────┘
                                       ▼
                   ┌──────────────────────────────────────┐
                   │   本地核心守护枢纽 (FastAPI Hub)     │
                   │  - 仅监听本机 127.0.0.1:27123        │
                   │  - RapidOCR + 神经翻译管道           │
                   │  - AI 摘要与双链自动生成引擎         │
                   └───────────────────┬──────────────────┘
                                       ▼
                   ┌──────────────────────────────────────┐
                   │         Obsidian 本地知识库          │
                   │  - 今日日记追加: 每日闪记/YYYY-MM-DD.md│
                   │  - 附件图片存储: attachments/        │
                   │  - 原生 Callout 卡片 + 图谱双链支持  │
                   └──────────────────────────────────────┘
```

---

## 🚀 快速上手与运行

### 1. 环境准备与依赖安装
确保电脑已安装 Python 3.11 或 3.12：
```bash
git clone https://github.com/gaoren7716-lab/omnicapture-obsidian.git
cd omnicapture-obsidian
pip install -r requirements.txt
```

### 2. 启动桌面端后台服务
双击运行根目录下的：
```bash
run_desktop.bat
```
- 程序自动常驻在右下角任务栏系统托盘（紫色闪电图标）；
- 本地端口 `http://127.0.0.1:27123` 自动就绪；
- 全局快捷键 `Alt+J` 与 `Alt+X` 实时生效。

### 3. 安装浏览器扩展（Chrome / Edge）
1. 打开浏览器扩展管理页：
   - Chrome：地址栏访问 `chrome://extensions/`
   - Edge：地址栏访问 `edge://extensions/`
2. 开启右上角的 **“开发者模式” (Developer mode)**；
3. 点击 **“加载已解压的扩展程序” (Load unpacked)**；
4. 选择本项目中的 `extension` 文件夹即可完成安装！

---

## ⚙️ 配置文件说明 (`config.json`)

系统配置文件位于根目录 `config.json`：
```json
{
  "obsidian_vault_path": "D:/Obsidian/MyVault",
  "daily_notes_folder": "自媒体素材/每日闪记",
  "attachments_folder": "自媒体素材/attachments",
  "inbox_folder": "自媒体素材/收件箱",
  "save_mode": "daily_append",
  "daily_anchor_heading": "## 📥 每日闪念与素材捕捉",
  "theme": "dark",
  "hotkeys": {
    "quick_jot": "<alt>+j",
    "screen_capture": "<alt>+x"
  },
  "ai": {
    "enabled": false,
    "provider": "gemini",
    "api_key": "",
    "base_url": "https://generativelanguage.googleapis.com/v1beta",
    "model": "gemini-1.5-flash"
  }
}
```

- **Obsidian 路径**：修改 `obsidian_vault_path` 指向你电脑上的任意 Obsidian 库；
- **AI 增强（可选）**：支持配置 Gemini、OpenAI 兼容端点或本地 Ollama 模型，开启后将由大模型进行深度解读与标签预测。

---

## ⌨️ 快捷键速查表

| 按键 | 功能 | 说明 |
| :--- | :--- | :--- |
| **`Alt + J`** | **💡 闪念胶囊 2.0** | 呼出胶囊支持划词直录、多图 `Ctrl+V`、草稿恢复、今日回看；`Ctrl+Enter` 存入，`Esc` 暂存草稿关闭 |
| **`Alt + X`** | **📸 截图与贴图** | 框选后支持 8 向微调、4 色色板、`①` 序号、`T` 文字：<br>• **双击 / `Enter`**：默认复制截图<br>• **`P` 键 / [📌 贴图]**：原位钉在屏幕顶层（滚轮缩放、`Ctrl+滚轮` 调透明度）<br>• **[📝 提取文字] / [🌐 翻译] / [💾 存入Obsidian]**：OCR、翻译洞察与异步入库 |
| **网页划词** | **🔖 划词工具条** | 选中文本自动浮现气泡，支持一键入库、行内批注与高亮标记 |

---

## 📄 开源许可证

本项目基于 [MIT License](LICENSE) 开源。欢迎提 Issue、PR 或 Fork 共同改进！
