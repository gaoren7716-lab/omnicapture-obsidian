// OmniCapture Content Script

let currentBubble = null;
let selectedText = "";
let selectedRange = null;

const API_BASE = "http://127.0.0.1:27123";

// 监听选区变化
document.addEventListener("mouseup", (e) => {
  // 如果点击的是我们自己的气泡内部，不销毁
  if (currentBubble && currentBubble.contains(e.target)) return;

  setTimeout(() => {
    const selection = window.getSelection();
    const text = selection.toString().trim();

    if (!text || text.length < 2) {
      removeBubble();
      return;
    }

    selectedText = text;
    selectedRange = selection.getRangeAt(0).cloneRange();
    const rect = selectedRange.getBoundingClientRect();

    showBubble(rect.left + window.scrollX, rect.bottom + window.scrollY + 6);
  }, 10);
});

// 点击空白区域移除气泡
document.addEventListener("mousedown", (e) => {
  if (currentBubble && !currentBubble.contains(e.target)) {
    removeBubble();
  }
});

function removeBubble() {
  if (currentBubble) {
    currentBubble.remove();
    currentBubble = null;
  }
}

function callLocalApi(endpoint, body) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage(
        { action: "api_proxy", endpoint: endpoint, method: "POST", body: body },
        (resp) => {
          if (chrome.runtime.lastError || !resp) {
            resolve({ ok: false, error: chrome.runtime.lastError?.message || "no response" });
          } else {
            resolve(resp);
          }
        }
      );
    } catch (err) {
      resolve({ ok: false, error: String(err) });
    }
  });
}

function showBubble(x, y) {
  removeBubble();

  const bubble = document.createElement("div");
  bubble.className = "omni-capture-bubble";
  bubble.style.left = `${Math.max(10, x)}px`;
  bubble.style.top = `${Math.max(10, y)}px`;

  bubble.innerHTML = `
    <button class="omni-btn omni-btn-primary" id="omni-btn-quick-save">⚡ 存入Obsidian</button>
    <button class="omni-btn" id="omni-btn-translate">🌐 秒翻</button>
    <button class="omni-btn" id="omni-btn-annotate">💬 批注</button>
    <button class="omni-btn" id="omni-btn-ai">🤖 AI提炼</button>
    <button class="omni-btn" id="omni-btn-mark">🟡 高亮</button>
  `;

  document.body.appendChild(bubble);
  currentBubble = bubble;

  // 视口边界夹紧，防止页面最右侧或最底部溢出遮挡
  const bRect = bubble.getBoundingClientRect();
  const maxLeft = window.scrollX + window.innerWidth - bRect.width - 12;
  const maxTop = window.scrollY + window.innerHeight - bRect.height - 12;
  bubble.style.left = `${Math.max(window.scrollX + 10, Math.min(x, maxLeft))}px`;
  bubble.style.top = `${Math.max(window.scrollY + 10, Math.min(y, maxTop))}px`;

  // 绑定事件
  bubble.querySelector("#omni-btn-quick-save").addEventListener("click", () => {
    sendClipToObsidian({ text: selectedText });
  });

  bubble.querySelector("#omni-btn-translate").addEventListener("click", () => {
    toggleTranslateBox(bubble);
  });

  bubble.querySelector("#omni-btn-ai").addEventListener("click", () => {
    sendClipToObsidian({ text: selectedText, use_ai: true });
  });

  bubble.querySelector("#omni-btn-mark").addEventListener("click", () => {
    highlightSelection();
    removeBubble();
  });

  const annotateBtn = bubble.querySelector("#omni-btn-annotate");
  annotateBtn.addEventListener("click", () => {
    toggleAnnotationBox(bubble);
  });
}

async function toggleTranslateBox(bubble) {
  let box = bubble.querySelector(".omni-translate-box");
  if (box) {
    box.remove();
    return;
  }

  box = document.createElement("div");
  box.className = "omni-translate-box";
  box.innerHTML = `
    <div class="omni-translate-result">⚡ 正在调用本地 RTX 4070 翻译中...</div>
    <div style="display:none; justify-content:flex-end; gap:6px;" class="omni-tr-actions">
      <button class="omni-btn" id="omni-btn-copy-tr">📋 复制译文</button>
      <button class="omni-btn omni-btn-primary" id="omni-btn-save-tr">⚡ 双语存库</button>
    </div>
  `;
  bubble.appendChild(box);

  const resultEl = box.querySelector(".omni-translate-result");
  const actionsEl = box.querySelector(".omni-tr-actions");
  const resp = await callLocalApi("/api/translate", {
    text: selectedText,
    target_lang: "zh-CN",
    engine: "gpu"
  });

  if (!currentBubble) return;
  if (resp.ok && resp.data && resp.data.translated) {
    const trText = resp.data.translated;
    resultEl.innerText = trText;
    actionsEl.style.display = "flex";
    box.querySelector("#omni-btn-copy-tr").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(trText);
        showToast("✓ 译文已复制到剪贴板");
      } catch (e) {
        showToast("⚠ 复制失败", true);
      }
      removeBubble();
    });
    box.querySelector("#omni-btn-save-tr").addEventListener("click", () => {
      sendClipToObsidian({ text: selectedText, comment: `🌐 译文：${trText}` });
    });
  } else {
    resultEl.innerText = "⚠ 本地翻译服务未连接，请先启动桌面端 (27123)";
  }
}

function toggleAnnotationBox(bubble) {
  let box = bubble.querySelector(".omni-annotation-box");
  if (box) {
    box.remove();
    return;
  }

  box = document.createElement("div");
  box.className = "omni-annotation-box";
  box.innerHTML = `
    <textarea class="omni-annotation-input" placeholder="输入你的思考或批注... (Enter 存入)" rows="2"></textarea>
    <div style="display:flex; justify-content:flex-end; gap:6px;">
      <button class="omni-btn omni-btn-primary" id="omni-btn-submit-annot">确定存入</button>
    </div>
  `;

  bubble.appendChild(box);
  const input = box.querySelector(".omni-annotation-input");
  input.focus();

  const doSubmit = () => {
    const comment = input.value.trim();
    highlightSelection();
    sendClipToObsidian({ text: selectedText, comment: comment });
  };

  box.querySelector("#omni-btn-submit-annot").addEventListener("click", doSubmit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || !e.shiftKey)) {
      e.preventDefault();
      doSubmit();
    }
  });
}

function highlightSelection() {
  if (!selectedRange) return;
  try {
    const mark = document.createElement("mark");
    mark.className = "omni-highlight";
    selectedRange.surroundContents(mark);
  } catch (err) {
    console.warn("无法直接包裹复杂 DOM 选区", err);
  }
}

async function sendClipToObsidian({ text, comment = "", use_ai = false }) {
  removeBubble();
  const payload = {
    text: text,
    comment: comment,
    url: window.location.href,
    title: document.title,
    tags: ["网页剪藏"],
    use_ai: use_ai
  };

  const resp = await callLocalApi("/api/clip/text", payload);
  if (resp.ok) {
    showToast("✓ 已成功存入 Obsidian 今日日记！");
  } else if (resp.status) {
    showToast("⚠ 存入失败，请确认桌面服务已启动", true);
  } else {
    showToast("⚠ 无法连接到本地 OmniCapture 桌面服务 (27123)", true);
  }
}

function showToast(message, isError = false) {
  const existing = document.querySelector(".omni-toast");
  if (existing) existing.remove();

  const toast = document.createElement("div");
  toast.className = "omni-toast";
  if (isError) {
    toast.style.borderColor = "#F38BA8";
    toast.style.color = "#F38BA8";
  }
  toast.innerText = message;
  document.body.appendChild(toast);

  setTimeout(() => {
    toast.remove();
  }, 2600);
}

// 接收来自 background 的通知
chrome.runtime.onMessage.addListener((req, sender, sendResponse) => {
  if (req.action === "quick_clip_selection") {
    const sel = window.getSelection().toString().trim();
    if (sel) {
      sendClipToObsidian({ text: sel });
    }
  } else if (req.action === "show_toast") {
    showToast(req.message, req.isError);
  }
});
