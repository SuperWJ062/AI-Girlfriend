// ── 音色克隆管理面板（从 app.js 拆分）──────────────────────────────
let pendingVoiceFile = null;

function renderVoices(payload) {
  const voices = payload?.voices || [];
  const active = payload?.active || "";
  state.voices = voices;
  state.activeVoice = active;

  elements.voiceStatus.textContent = active || (voices.length ? "未选择" : "未设置");

  if (!voices.length) {
    const empty = document.createElement("p");
    empty.className = "block-note";
    empty.textContent = "还没有音色。传一段录音，她就用那个嗓音说话。";
    elements.voiceList.replaceChildren(empty);
    return;
  }

  elements.voiceList.replaceChildren(
    ...voices.map((voice) => {
      const row = document.createElement("div");
      row.className = "voice-row" + (voice.name === active ? " active" : "");

      const dot = document.createElement("span");
      dot.className = "dot";

      const grow = document.createElement("div");
      grow.className = "grow";
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = voice.name;
      const said = document.createElement("span");
      said.className = "said";
      said.textContent = voice.refText || "（没有逐字文本，克隆会不准）";
      grow.append(name, said);

      row.append(dot, grow);

      if (voice.name !== active) {
        const use = document.createElement("button");
        use.type = "button";
        use.textContent = "启用";
        use.addEventListener("click", () => activateVoice(voice.name));
        row.append(use);
      }

      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "remove";
      remove.textContent = "删除";
      remove.addEventListener("click", () => removeVoice(voice.name));
      row.append(remove);

      return row;
    }),
  );
}

async function loadVoices() {
  try {
    const response = await fetch("/api/voices");
    if (response.ok) renderVoices(await response.json());
  } catch {
    /* 语音服务没起来时列表空着就行，别打扰 */
  }
}

async function activateVoice(name) {
  try {
    const response = await fetch("/api/voice", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    renderVoices(payload);
    showToast(`已换成「${name}」，下一句就是新声音。`);
  } catch (error) {
    showToast(`换音色失败：${error.message}`);
  }
}

async function removeVoice(name) {
  if (!window.confirm(`删掉音色「${name}」？参考录音会一起删除。`)) return;
  try {
    const response = await fetch(`/api/voice?name=${encodeURIComponent(name)}`, {
      method: "DELETE",
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    renderVoices(payload);
    showToast(`「${name}」已删除。`);
  } catch (error) {
    showToast(`删除失败：${error.message}`);
  }
}

function openVoiceEditor() {
  pendingVoiceFile = null;
  elements.voiceName.value = "";
  elements.voiceRefText.value = "";
  elements.voiceFile.value = "";
  elements.voiceFileLabel.textContent = "选择参考音频";
  elements.voiceProgress.style.width = "0%";
  elements.voiceEditor.hidden = false;
  elements.voiceName.focus();
}

function closeVoiceEditor() {
  elements.voiceEditor.hidden = true;
  pendingVoiceFile = null;
}

function submitVoice() {
  const name = elements.voiceName.value.trim();
  const refText = elements.voiceRefText.value.trim();
  if (!name) return showToast("先给这个音色起个名字。");
  if (!pendingVoiceFile) return showToast("还没有选参考音频。");
  if (!refText) return showToast("得填上这段录音里说的原话，一个字都不能差。");

  const query =
    `/api/voice?name=${encodeURIComponent(name)}` +
    `&filename=${encodeURIComponent(pendingVoiceFile.name)}` +
    `&ref_text=${encodeURIComponent(refText)}`;

  elements.saveVoice.disabled = true;
  elements.voiceProgress.style.width = "2%";

  const request = new XMLHttpRequest();
  request.open("POST", query);
  request.upload.addEventListener("progress", (event) => {
    if (event.lengthComputable) {
      elements.voiceProgress.style.width = `${Math.round((event.loaded / event.total) * 90)}%`;
    }
  });
  request.addEventListener("load", () => {
    elements.saveVoice.disabled = false;
    elements.voiceProgress.style.width = "100%";
    setTimeout(() => (elements.voiceProgress.style.width = "0%"), 600);
    if (request.status >= 200 && request.status < 300) {
      renderVoices(JSON.parse(request.responseText));
      closeVoiceEditor();
      showToast(`音色「${name}」已启用，下一句就是这个嗓音。`);
    } else {
      let detail = request.statusText;
      try {
        detail = JSON.parse(request.responseText).detail || detail;
      } catch {
        /* 不是 JSON 就用状态码文字 */
      }
      showToast(`上传失败：${detail}`, 5200);
    }
  });
  request.addEventListener("error", () => {
    elements.saveVoice.disabled = false;
    elements.voiceProgress.style.width = "0%";
    showToast("音频上传失败，检查一下本地服务。");
  });
  request.send(pendingVoiceFile);
}
