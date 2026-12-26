// ── 角色与人格管理面板（从 app.js 拆分）──────────────────────────────
let characterStore = { activeId: "", items: [] };
let editingCharacterId = null; // null 表示正在新建角色

function loadCharacters(payload, { keepEditing = false } = {}) {
  if (!payload || !Array.isArray(payload.items)) return;
  characterStore = {
    activeId: payload.activeId || "",
    items: payload.items,
  };
  const activeItem =
    characterStore.items.find((c) => c.id === characterStore.activeId) ||
    characterStore.items[0] ||
    null;

  if (!keepEditing || (editingCharacterId && !characterStore.items.some((c) => c.id === editingCharacterId))) {
    editingCharacterId = activeItem ? activeItem.id : null;
  }

  renderCharacterList();
  const target =
    (editingCharacterId && characterStore.items.find((c) => c.id === editingCharacterId)) ||
    activeItem;
  if (target && editingCharacterId !== null) {
    fillCharacterEditor(target);
  }
}

function fillCharacterEditor(item) {
  editingCharacterId = item ? item.id : null;
  if (elements.characterEditorTitle) {
    elements.characterEditorTitle.textContent = item ? "编辑角色" : "新建角色";
  }
  if (elements.characterNameInput) {
    elements.characterNameInput.value = item ? item.name : "";
  }
  elements.systemPromptInput.value = item ? item.prompt : "";
  loadRoleFields(item);
  showRolePage(item ? rolePage : "人设");
  updateSystemPromptCount();
  if (elements.cancelNewCharacter) {
    elements.cancelNewCharacter.hidden = item !== null;
  }
  elements.saveSystemPrompt.textContent = item ? "保存并启用" : "创建并启用";
  elements.systemPromptStatus.textContent = item
    ? (item.id === characterStore.activeId ? `当前：${item.name}` : `编辑：${item.name}`)
    : "新建角色";
  if (drafts.has(editingCharacterId)) elements.systemPromptStatus.textContent = "暂存草稿 · 未启用改动";
}

function startNewCharacter() {
  if (!canLeaveRole()) return;
  fillCharacterEditor(null);
  if (elements.systemPromptInput) {
    elements.systemPromptInput.placeholder =
      "写她的身份、性格、说话口吻和习惯即可（例如：你是苏晴，26岁，说话干脆带点幽默……）。关系亲疏会自动由好感度 6 档控制，无需在人设里写死。";
  }
  renderCharacterList();
  elements.characterNameInput?.focus();
}

function renderCharacterList() {
  if (!elements.characterList) return;
  elements.characterList.replaceChildren();
  const canDelete = characterStore.items.length > 1;
  for (const item of characterStore.items) {
    const row = document.createElement("div");
    row.className = "provider-row" + (item.id === characterStore.activeId ? " active" : "");

    const dot = document.createElement("span");
    dot.className = "dot" + (item.id === characterStore.activeId ? " on" : "");

    const name = document.createElement("span");
    name.className = "name grow";
    name.textContent = item.name;
    if (characterStore.items.some(c => c !== item && c.name === item.name))
      name.append(document.createElement("br"), item.id.slice(-6));

    row.append(dot, name);

    if (item.id === characterStore.activeId) {
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = "当前";
      row.append(tag);
    } else {
      const useBtn = document.createElement("button");
      useBtn.type = "button";
      useBtn.textContent = "启用";
      useBtn.addEventListener("click", () => activateCharacter(item.id));
      row.append(useBtn);
    }

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.textContent = "编辑";
    editBtn.addEventListener("click", () => {
      if (!canLeaveRole()) return;
      rolePage = "人设";
      fillCharacterEditor(item);
      elements.characterNameInput?.focus();
    });
    row.append(editBtn);

    if (canDelete) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "remove";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", () => deleteCharacter(item));
      row.append(delBtn);
    }

    elements.characterList.append(row);
  }
}

function syncActivePromptToSocket(prompt, toastMsg) {
  state.systemPrompt = prompt || "";
  if (state.config) state.config.systemPrompt = state.systemPrompt;
  const sent = sendSocket({
    type: "system.prompt.set",
    prompt: state.systemPrompt,
  });
  if (!sent && toastMsg) {
    showToast(toastMsg);
  }
}

function clearBrowserConversationState() {
  if (state.busy || state.responseOpen || segmentState.turnActive || audioPlayer.sources.size)
    stopReply(true);
  state.history = [];
  elements.historyList.replaceChildren();
  elements.historyCount.textContent = "0 条";
  elements.assistantReplies.replaceChildren();
  setTurnLabel("");
  state.latestResultUrl = null;
  state.responseText = "";
  segmentState.lastTurnUrls = [];
  segmentState.lastTurnCues = [];
  segmentState.lastTurnSentences = [];
  audioPlayer.resetTurn();
  elements.replayButton.classList.add("hidden");
  if (!elements.scenePreview.hidden) void clearSceneImage();
}

function applyCharacterSwitchBundle(payload) {
  if (!payload) return;
  const active = characterStore.items.find(item => item.active);
  if (active && state.config?.character?.id !== active.id) {
    clearBrowserConversationState();
    elements.voiceList.replaceChildren();
    elements.voiceStatus.textContent = "正在读取…";
    closeVoiceEditor();
    stopVoicePreview();
    window.dispatchEvent(new Event("character-changed"));
  }
  if (!elements.scenePreview.hidden) void clearSceneImage();
  if ("idleVideo" in payload) state.idleVideo = payload.idleVideo;
  if (state.config) {
    if ("avatar" in payload) state.config.avatar = payload.avatar;
    if ("idleVideo" in payload) state.config.idleVideo = payload.idleVideo;
  }
  if ("avatar" in payload) {
    setAvatar(payload.avatar);
  }
  if ("idleVideo" in payload) {
    elements.idleVideoName.textContent = payload.idleVideo?.name || "未上传";
  }
  if ("avatar" in payload || "idleVideo" in payload) {
    restoreIdleAvatar();
  }
  if (payload.affinity && typeof renderAffinity === "function") {
    bondLevelShown = payload.affinity.level;
    renderAffinity(payload.affinity);
  }
  if (typeof loadVoices === "function") {
    void loadVoices();
  }
  if (active && state.config) state.config.character = {id: active.id, name: active.name};
}

async function activateCharacter(charId) {
  if (!canLeaveRole()) return;
  try {
    const response = await fetch(`/api/characters/${encodeURIComponent(charId)}/activate`, {
      method: "POST",
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }
    loadCharacters(payload.characters);
    applyCharacterSwitchBundle(payload);
    syncActivePromptToSocket(payload.systemPrompt, "角色已切换，下次连接时生效。");
    const active = payload.characters?.items?.find((c) => c.active);
    showToast(`已切换到角色「${active?.name || charId}」（形象、音色、好感度与记忆已独立切换）。`, 3800);
  } catch (error) {
    showToast(`切换角色失败：${error.message}`);
  }
}

async function deleteCharacter(item) {
  if (!canLeaveRole()) return;
  if (!window.confirm(`确定删除角色「${item.name}」吗？`)) return;
  try {
    const response = await fetch(`/api/characters/${encodeURIComponent(item.id)}`, {
      method: "DELETE",
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }
    const wasActive = item.id === characterStore.activeId;
    drafts.delete(item.id);
    loadCharacters(payload.characters);
    if (wasActive) {
      applyCharacterSwitchBundle(payload);
      if (payload.systemPrompt) {
        syncActivePromptToSocket(payload.systemPrompt);
      }
    }
    showToast(`已删除角色「${item.name}」。`, 3200);
  } catch (error) {
    showToast(`删除角色失败：${error.message}`);
  }
}

async function saveSystemPrompt() {
  const name = (elements.characterNameInput?.value || "").trim();
  const { prompt, profile } = readRole();
  if (!name) {
    showToast("请先填写角色名称。");
    elements.characterNameInput?.focus();
    return;
  }
  if (prompt.length < 20) {
    showToast("人格提示词至少需要二十个字符。");
    elements.systemPromptInput.focus();
    return;
  }

  const isCreating = editingCharacterId === null;
  elements.saveSystemPrompt.disabled = true;
  elements.saveSystemPrompt.textContent = isCreating ? "创建中" : "保存中";
  elements.systemPromptStatus.textContent = "正在保存";

  try {
    const url = isCreating
      ? "/api/characters"
      : `/api/characters/${encodeURIComponent(editingCharacterId)}`;
    const method = isCreating ? "POST" : "PUT";
    const response = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, prompt, profile, activate: true }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }

    forgetRoleDraft();
    editingCharacterId = payload.id || editingCharacterId;
    loadCharacters(payload.characters, { keepEditing: true });
    applyCharacterSwitchBundle(payload);
    syncActivePromptToSocket(
      payload.systemPrompt || prompt,
      isCreating ? `角色「${name}」已创建。` : `角色「${name}」已保存。`,
    );
    showToast(
      isCreating
        ? `角色「${name}」已创建并启用，下一句立即生效。`
        : `角色「${name}」已保存并启用，下一句立即生效。`,
      3600,
    );
  } catch (error) {
    elements.systemPromptStatus.textContent = "保存失败";
    showToast(`保存角色失败：${error.message}`);
  } finally {
    elements.saveSystemPrompt.disabled = false;
    elements.saveSystemPrompt.textContent = editingCharacterId === null ? "创建并启用" : "保存并启用";
  }
}
