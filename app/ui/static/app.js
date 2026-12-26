const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const socketClientId =
  globalThis.crypto?.randomUUID?.() ||
  `tab-${Date.now()}-${Math.random().toString(16).slice(2)}`;
const RECORDING_TAIL_PADDING_MS = 500;
const SERVER_VAD_FLUSH_MS = 1600;
const VOICE_RESULT_TIMEOUT_MS = 12000;

const elements = {
  assistantReplies: $("#assistantReplies"),
  assistantText: $("#assistantText"),
  avatarImage: null,                    // 图片驱动已移除，保留字段避免各处判空
  avatarInput: $("#avatarInput"),
  avatarName: $("#avatarName"),
  avatarPlaceholder: $("#avatarPlaceholder"),
  avatarVideo: $("#avatarVideo"),
  avatarDriverServiceLabel: $("#avatarDriverServiceLabel"),
  characterName: $("#characterName"),
  composer: $("#composer"),
  composerHint: $("#composerHint"),
  history: $("#history"),
  historyCount: $("#historyCount"),
  historyList: $("#historyList"),
  historyToggle: $("#historyToggle"),
  idleUploadProgress: $("#idleUploadProgress"),
  idleVideoInput: $("#idleVideoInput"),
  idleVideoName: $("#idleVideoName"),
  llmApiKey: $("#llmApiKey"),
  llmBaseUrl: $("#llmBaseUrl"),
  llmModel: $("#llmModel"),
  llmModelPresets: $("#llmModelPresets"),
  llmProviderStatus: $("#llmProviderStatus"),
  llmServiceLabel: $("#llmServiceLabel"),
  messageInput: $("#messageInput"),
  muteButton: $("#muteButton"),
  placeholderButton: $("#placeholderButton"),
  placeholderCopy: $("#placeholderCopy"),
  placeholderTitle: $("#placeholderTitle"),
  presenceState: $("#presenceState"),
  refreshStatus: $("#refreshStatus"),
  replayButton: $("#replayButton"),
  resultVideo: $("#resultVideo"),
  resultVideoB: $("#resultVideoB"),
  sceneClear: $("#sceneClear"),
  sceneImageButton: $("#sceneImageButton"),
  sceneImageInput: $("#sceneImageInput"),
  scenePreview: $("#scenePreview"),
  sceneStatus: $("#sceneStatus"),
  sceneThumb: $("#sceneThumb"),
  sceneTitle: $("#sceneTitle"),
  sendButton: $(".send"),
  settingsButton: $("#settingsButton"),
  settingsClose: $("#settingsClose"),
  settingsPanel: $("#settingsPanel"),
  settingsScrim: $("#settingsScrim"),
  stageFrame: $(".stage-frame"),
  systemPromptCount: $("#systemPromptCount"),
  systemPromptInput: $("#systemPromptInput"),
  systemPromptStatus: $("#systemPromptStatus"),
  saveSystemPrompt: $("#saveSystemPrompt"),
  characterList: $("#characterList"),
  addCharacter: $("#addCharacter"),
  characterEditorTitle: $("#characterEditorTitle"),
  characterNameInput: $("#characterNameInput"),
  cancelNewCharacter: $("#cancelNewCharacter"),
  toast: $("#toast"),
  turnLabel: $("#turnLabel"),
  uploadProgress: $("#uploadProgress"),
  voiceButton: $("#voiceButton"),
  voiceLabel: $("#voiceLabel"),
  voiceOrbWrap: $(".mic-dock"),
  // 多提供方设置
  lipsyncToggle: $("#lipsyncToggle"),
  handsFreeToggle: $("#handsFreeToggle"),
  micDock: $("#micDock"),
  providerList: $("#providerList"),
  providerEditor: $("#providerEditor"),
  providerLabel: $("#providerLabel"),
  providerKind: $("#providerKind"),
  providerKindField: $("#providerKindField"),
  llmModelSelect: $("#llmModelSelect"),
  providerLabelField: $("#providerLabelField"),
  addProvider: $("#addProvider"),
  addCustomProvider: $("#addCustomProvider"),
  cancelProvider: $("#cancelProvider"),
  saveLlmProvider: $("#saveLlmProvider"),
  clearLlmApiKey: $("#clearLlmApiKey"),
  // 音色
  voiceStatus: $("#voiceStatus"),
  micSelect: $("#micSelect"),
  micStatus: $("#micStatus"),
  voiceList: $("#voiceList"),
  addVoice: $("#addVoice"),
  voiceEditor: $("#voiceEditor"),
  voiceName: $("#voiceName"),
  voiceFile: $("#voiceFile"),
  voiceFileLabel: $("#voiceFileLabel"),
  voiceRefText: $("#voiceRefText"),
  cancelVoice: $("#cancelVoice"),
  saveVoice: $("#saveVoice"),
  voiceProgress: $("#voiceProgress"),
  // 好感度
  bond: $("#bond"),
  bondLevel: $("#bondLevel"),
  bondTrack: $("#bondTrack"),
  bondFill: $("#bondFill"),
  bondNotches: $("#bondNotches"),
  bondMeta: $("#bondMeta"),
  affinitySettingMeta: $("#affinitySettingMeta"),
  affinityLevelList: $("#affinityLevelList"),
  affinityLevelDesc: $("#affinityLevelDesc"),
};

const state = {
  // 数字人开关。初值先用上次的本地记忆，拿到 /api/config 后以服务端为准——
  // 服务端那份是持久化的，它才决定后台到底渲不渲染。
  lipsyncEnabled: localStorage.getItem("lipsyncEnabled") !== "0",
  // 免提：麦克风一直开着，由服务端 VAD 断句，不用按住
  handsFree: localStorage.getItem("handsFree") === "1",
  // 静音：同步静音数字人视频与纯对话语音
  muted: localStorage.getItem("ag.muted") === "1",
  avatar: null,
  avatarDriver: "video",
  busy: false,
  config: null,
  history: [],
  idleVideo: null,
  llmProvider: null,
  latestResultUrl: null,
  microphoneStream: null,
  playbackRequest: 0,
  inputContext: null,
  inputProcessor: null,
  inputSource: null,
  inputSink: null,
  activeResponseId: null,
  recordingRequested: false,
  // 本轮语音是否已经收到过服务端的任何回应（转写 / 回复 / 音频）。
  // 超时提示只在"说完了但服务端一点反应都没有"时才该出现。
  voiceTurnAnswered: false,
  affinity: null,
  voices: [],
  activeVoice: "",
  recordingStarting: false,
  sceneObjectUrl: null,
  sceneUploadPromise: null,
  sceneUploadSeq: 0,
  stoppingRecording: false,
  recording: false,
  responseEventIds: new Set(),
  responseOpen: false,
  responseParts: [],
  systemPrompt: "",
  responseRawText: "",
  responseText: "",
  reconnectTimer: null,
  dialogueMotionTimer: null,
  socket: null,
  toastTimer: null,
  voiceResultTimer: null,
  voicePointerId: null,
};

class PcmStreamPlayer {
  constructor() {
    this.context = null;
    this.gainNode = null;
    this.muted = false;
    this.cursor = 0;
    this.turnStartAt = null;
    this.lastEnqueueWall = 0;
    this.segmentStartOffsets = [];
    this.turnBuffers = [];
    this.sources = new Set();
    this.cues = [];
  }

  async activate() {
    if (!this.context) {
      this.context = new AudioContext({ latencyHint: "interactive" });
      this.gainNode = this.context.createGain();
      this.gainNode.gain.value = this.muted ? 0 : 1;
      this.gainNode.connect(this.context.destination);
    }
    if (this.context.state === "suspended") {
      await this.context.resume();
    }
  }

  setMuted(muted) {
    this.muted = Boolean(muted);
    if (this.gainNode) {
      this.gainNode.gain.value = this.muted ? 0 : 1;
    }
  }

  resetTurn() {
    this.stop();
    this.cues = [];
    this.turnBuffers = [];
    this.segmentStartOffsets = [];
    this.lastEnqueueWall = 0;
  }

  hasRecordedTurn() {
    return this.turnBuffers.length > 0;
  }

  async enqueue(base64Pcm, sentenceText) {
    const generation = this.generation;
    await this.activate();
    if (generation !== this.generation) return;
    const bytes = Uint8Array.from(atob(base64Pcm), (character) => character.charCodeAt(0));
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const sampleCount = Math.floor(bytes.byteLength / 2);
    if (sampleCount <= 0) return;
    const buffer = this.context.createBuffer(1, sampleCount, 16000);
    const channel = buffer.getChannelData(0);
    for (let index = 0; index < sampleCount; index += 1) {
      channel[index] = view.getInt16(index * 2, true) / 32768;
    }

    const nowWall = performance.now();
    const startAt = Math.max(this.context.currentTime + 0.025, this.cursor);
    if (this.turnStartAt === null) {
      markTiming("首声排程");
      this.turnStartAt = startAt;
      this.segmentStartOffsets = [0];
    } else if (!this.cues.length && nowWall - this.lastEnqueueWall > 260) {
      // Legacy audio without explicit text boundaries.
      this.segmentStartOffsets.push(Math.max(0, startAt - this.turnStartAt));
    }
    if (sentenceText) {
      this.cues.push({start: startAt - this.turnStartAt, buffer: this.turnBuffers.length, text: sentenceText});
    }
    this.lastEnqueueWall = nowWall;

    const source = this.context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.gainNode || this.context.destination);
    source.start(startAt);
    this.cursor = startAt + buffer.duration;
    this.turnBuffers.push(buffer);
    this.sources.add(source);
    source.addEventListener("ended", () => {
      this.sources.delete(source);
      if (!state.lipsyncEnabled && !this.sources.size && !state.responseOpen)
        $("#interrupt").hidden = true;
    }, { once: true });
  }

  async replay() {
    if (!this.turnBuffers.length) return false;
    await this.activate();
    this.stop();
    const baseStart = this.context.currentTime + 0.03;
    this.turnStartAt = baseStart;
    let cursor = baseStart;
    let cueIndex = 0;
    for (const [index, buffer] of this.turnBuffers.entries()) {
      if (this.cues[cueIndex]?.buffer === index) this.cues[cueIndex++].start = cursor - baseStart;
      const source = this.context.createBufferSource();
      source.buffer = buffer;
      source.connect(this.gainNode || this.context.destination);
      source.start(cursor);
      cursor += buffer.duration;
      this.sources.add(source);
      source.addEventListener("ended", () => this.sources.delete(source), { once: true });
    }
    this.cursor = cursor;
    return true;
  }

  getProgress() {
    if (!this.context || this.turnStartAt === null) {
      return {
        hasAudio: false,
        started: false,
        played: 0,
        total: 0,
        finished: false,
        segmentStartOffsets: this.segmentStartOffsets,
      };
    }
    const now = this.context.currentTime;
    const total = Math.max(0.05, this.cursor - this.turnStartAt);
    const played = Math.max(0, now - this.turnStartAt);
    const started = now >= this.turnStartAt;
    const finished = this.sources.size === 0 && now >= this.cursor - 0.02;
    return {
      hasAudio: true,
      started,
      played,
      total,
      finished,
      segmentStartOffsets: this.segmentStartOffsets,
    };
  }

  stop() {
    this.generation = (this.generation || 0) + 1;
    for (const source of this.sources) {
      try {
        source.stop();
      } catch {
        // A source may already have ended.
      }
    }
    this.sources.clear();
    this.turnStartAt = null;
    this.cursor = this.context?.currentTime || 0;
  }
}

const audioPlayer = new PcmStreamPlayer();




function showToast(message, duration = 3200) {
  clearTimeout(state.toastTimer);
  elements.toast.textContent = message;
  elements.toast.classList.add("show");
  state.toastTimer = setTimeout(() => elements.toast.classList.remove("show"), duration);
}

function setPresence(label) {
  if (elements.presenceState) elements.presenceState.textContent = label;
}

function clearVoiceResultTimeout() {
  if (state.voiceResultTimer === null) return;
  clearTimeout(state.voiceResultTimer);
  state.voiceResultTimer = null;
}

/**
 * 标记本轮"服务端已经有反应了"。
 *
 * 之所以要这个标记，而不是只靠 clearVoiceResultTimeout()：服务端 VAD 可能在你
 * 松手之前就断好句、转写完、甚至开始回复了，那时候定时器还没装上，清了个寂寞；
 * 等松手时再 arm 一个 12 秒的定时器，回复要是刚好在 12 秒内播完（responseOpen
 * 又变回 false），定时器就会在她说完话之后弹一句"没有听清"。
 */
function markVoiceTurnAnswered() {
  state.voiceTurnAnswered = true;
  clearVoiceResultTimeout();
}

function armVoiceResultTimeout() {
  clearVoiceResultTimeout();
  if (state.voiceTurnAnswered) return;
  state.voiceResultTimer = setTimeout(() => {
    state.voiceResultTimer = null;
    if (
      state.voiceTurnAnswered ||
      state.responseOpen ||
      state.recording ||
      state.recordingRequested
    ) {
      return;
    }
    setPresence(state.socket?.readyState === WebSocket.OPEN ? "在线" : "连接中断");
    showToast(notHeardMessage(), 4200);
  }, VOICE_RESULT_TIMEOUT_MS);
}

/** 免提模式没有"按住"这个动作，提示语得跟着模式走。 */
function notHeardMessage() {
  return state.handsFree ? "没有听清，再说一次。" : "没有听清，再按住说一次。";
}

function setTurnLabel(text, userTurn = false) {
  // 元素默认带 hidden（开局没有内容时不占位），有文字才显示
  elements.turnLabel.textContent = text || "";
  elements.turnLabel.hidden = !text;
  elements.turnLabel.classList.toggle("user-turn", userTurn);
}

function expandDialogue() {
  // 旧版有个"对话区收拢"的动画，新版左栏本来就是常驻布局，这里只需清掉定时器
  clearTimeout(state.dialogueMotionTimer);
  state.dialogueMotionTimer = null;
}

function settleDialogue(delay = 680) {
  clearTimeout(state.dialogueMotionTimer);
  state.dialogueMotionTimer = setTimeout(() => {
    state.dialogueMotionTimer = null;
    if (
      state.responseOpen ||
      state.recording ||
      state.recordingRequested ||
      elements.messageInput.value.trim()
    ) {
      return;
    }
    if (elements.assistantReplies.children.length) {
    }
  }, delay);
}

function cleanAssistantText(text) {
  let clean = String(text || "");
  clean = clean.replace(
    /<(think|analysis|reasoning)\b[^>]*>[\s\S]*?<\/\1>/gi,
    "",
  );
  const unfinishedThought = clean.search(/<(think|analysis|reasoning)\b/i);
  if (unfinishedThought >= 0) clean = clean.slice(0, unfinishedThought);
  const finalAnswer = clean.match(
    /(?:最终回答|最终答复|最终台词)\s*[:：]\s*([\s\S]+)/i,
  );
  if (finalAnswer) clean = finalAnswer[1];
  clean = clean
    .replace(/\r\n?/g, "\n")
    .replace(/<\/?(?:think|analysis|reasoning)\b[^>]*>/gi, "")
    .replace(/!\[([^\]]*)\]\([^)]+\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/^[ \t]{0,3}(?:#{1,6}|>|[-+*][ \t])/gm, "")
    .replace(/[*_`~]/g, "")
    .replace(/[^\S\r\n]+/g, " ")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .join("\n");
  return clean;
}

function setAssistantText(text, updating = false) {
  const clean = cleanAssistantText(text);
  const length = Array.from(clean).length;
  elements.assistantText.textContent = clean || (updating ? "……" : "");
  elements.assistantText.title = clean;
  elements.assistantText.classList.toggle("updating", updating);
  elements.assistantText.classList.toggle("compact-response", length > 48);
  elements.assistantText.classList.toggle("dense-response", length > 96);
  fitAssistantLine(elements.assistantText);
}

function fitAssistantLine(line) {
  if (!line) return;
  line.style.removeProperty("font-size");
  requestAnimationFrame(() => {
    if (!line.isConnected || line.scrollWidth <= line.clientWidth) return;
    const currentSize = Number.parseFloat(getComputedStyle(line).fontSize);
    const fittedSize = Math.max(
      12,
      Math.floor((currentSize * line.clientWidth) / line.scrollWidth),
    );
    line.style.fontSize = `${fittedSize}px`;
  });
}

function beginAssistantTurn() {
  expandDialogue();
  // 只保留当前这一句。旧版会叠最多四条，在这版的排版里会并成四列；
  // 而且左栏本来就是"此刻她在说什么"，往回翻看对话记录就够了。
  const line = document.createElement("p");
  line.className = "assistant-reply current";
  line.setAttribute("aria-label", "本轮回复");
  elements.assistantReplies.replaceChildren(line);
  elements.assistantText = line;
  setAssistantText("", true);   // 不放省略号占位，等真的有字再显示
}

function addHistory(role, text) {
  const clean = String(text || "").trim();
  if (!clean) return;
  state.history.push({ role, text: clean });
  if (state.history.length > 12) state.history.shift();
  elements.historyCount.textContent = `${state.history.length} 条`;
  elements.historyList.replaceChildren(
    ...state.history.map((item) => {
      const row = document.createElement("div");
      row.className = "history-message";
      const label = document.createElement("b");
      label.textContent = item.role === "user" ? "你" : "她";
      const copy = document.createElement("span");
      copy.textContent = item.text;
      row.append(label, copy);
      return row;
    }),
  );
  elements.historyList.scrollTop = elements.historyList.scrollHeight;
}

function updateServices(services) {
  // 三项：语言模型（走 DSH bridge 到外部厂商）、语音管线、口型引擎
  ["llm", "realtime", "avatar_driver"].forEach((name) => {
    const online =
      name === "avatar_driver"
        ? Boolean(services?.avatar_driver_ready)
        : Boolean(services?.[name]);
    const detail = document.querySelector(`[data-service-text="${name}"]`);
    if (!detail) return;
    detail.textContent = online ? "已连接" : "未连接";
    detail.classList.toggle("online", online);
  });

  const memory = services?.memory;
  const modelDetail = document.querySelector('[data-service-text="llm"]');
  if (memory && modelDetail) {
    const labels = {
      error: "记忆恢复异常", pending: "记忆待恢复", ready: "历史已读取",
      restored: memory.fallback ? "记忆已回退恢复" : "记忆已恢复", fresh: "新会话",
    };
    modelDetail.textContent = labels[memory.status] || "记忆状态未知";
    modelDetail.title = memory.message || "";
    modelDetail.classList.toggle("online", Boolean(services.llm) && memory.status !== "error");
  }

  // 语言模型那一行顺带显示当前用的是哪家
  if (elements.llmServiceLabel) {
    const label = services?.llm_provider;
    elements.llmServiceLabel.textContent = label ? `语言模型 · ${label}` : "语言模型";
  }
  if (elements.avatarDriverServiceLabel) {
    elements.avatarDriverServiceLabel.textContent = "口型";
  }
}

function freezeAvatarOnFirstFrame(expectedSource) {
  const freeze = () => {
    if (
      expectedSource &&
      !elements.avatarVideo.src.includes(expectedSource) &&
      !elements.avatarVideo.currentSrc.includes(expectedSource)
    ) {
      return;
    }
    elements.avatarVideo.pause();
    elements.avatarVideo.currentTime = 0;
    elements.avatarVideo.classList.add("ready");
    elements.avatarPlaceholder.classList.add("hidden");
  };

  elements.avatarVideo.loop = false;
  elements.avatarVideo.muted = true;
  elements.avatarVideo.pause();
  if (elements.avatarVideo.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
    freeze();
  } else {
    elements.avatarVideo.addEventListener("loadeddata", freeze, { once: true });
  }
}

function playIdleVideo(expectedSource) {
  const reveal = () => {
    if (
      expectedSource &&
      !elements.avatarVideo.src.includes(expectedSource) &&
      !elements.avatarVideo.currentSrc.includes(expectedSource)
    ) {
      return;
    }
    elements.avatarVideo.loop = true;
    elements.avatarVideo.muted = true;
    elements.avatarVideo.classList.add("ready");
    elements.avatarPlaceholder.classList.add("hidden");
    elements.avatarVideo.play().catch(() => {});
  };

  if (elements.avatarVideo.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) {
    reveal();
  } else {
    elements.avatarVideo.addEventListener("loadeddata", reveal, { once: true });
  }
}

function currentAvatar() {
  return state.avatar;
}

function setAvatar(avatar) {
  state.avatar = avatar?.url ? avatar : null;
  if (avatar?.driver) state.avatarDriver = avatar.driver;
  restoreIdleAvatar();
}

// ── 画面焦点 ─────────────────────────────────────────────
// 舞台是竖高的，素材是横幅，object-fit: cover 默认居中裁，人物偏在一侧就会
// 被切到边上。服务端用人脸检测算出了焦点（media_focus），这里换算成
// object-position，让脸落在舞台中间。
//
// 待机层和成片层用同一个焦点，两段素材分辨率不同也不会在切换时"跳一下"。
function applyStageFocus(focus) {
  const x = Number.isFinite(focus?.x) ? focus.x : 0.5;
  const y = Number.isFinite(focus?.y) ? focus.y : 0.5;
  // 脸略微偏上更好看：把纵向焦点往上提一点，留出下巴和肩的空间
  const position = `${(x * 100).toFixed(1)}% ${(Math.max(0, y - 0.06) * 100).toFixed(1)}%`;
  for (const video of [elements.avatarVideo, elements.resultVideo, elements.resultVideoB]) {
    if (video) video.style.objectPosition = position;
  }
}

function restoreIdleAvatar() {
  state.playbackRequest += 1;
  elements.avatarVideo.classList.remove("underneath", "rendering");
  for (const video of [elements.resultVideo, elements.resultVideoB]) {
    if (!video) continue;
    video.pause();
    video.muted = true;
    video.classList.remove("ready", "front", "instant");
  }
  const avatar = currentAvatar();
  const idleVideo = state.idleVideo;
  // 待机用待机素材的焦点；没有待机素材就用角色素材的
  applyStageFocus(idleVideo?.focus || avatar?.focus);
  elements.avatarName.textContent = avatar?.name || "未选择";
  elements.idleVideoName.textContent = idleVideo?.name || "未选择";

  if (idleVideo?.url) {
    if (!elements.avatarVideo.src.includes(idleVideo.url)) {
      elements.avatarVideo.src = `${idleVideo.url}?v=${Date.now()}`;
    }
    playIdleVideo(idleVideo.url);
    return;
  }

  if (!avatar?.url) {
    elements.avatarVideo.pause();
    elements.avatarVideo.classList.remove("ready");
    elements.avatarPlaceholder.classList.remove("hidden");
    return;
  }

  if (avatar.kind === "image") {
    elements.avatarVideo.pause();
    elements.avatarVideo.classList.remove("ready");
    elements.avatarVideo.removeAttribute("src");
    elements.avatarPlaceholder.classList.add("hidden");
    return;
  }

  if (!elements.avatarVideo.src.includes(avatar.url)) {
    elements.avatarVideo.src = `${avatar.url}?v=${Date.now()}`;
  }
  playIdleVideo(avatar.url);
}

function updateAvatarDriverMode() {
  // 只保留视频驱动（图片驱动那套云端 LiveAct 我们不用）
  state.avatarDriver = "video";
  if (elements.avatarDriverServiceLabel) {
    elements.avatarDriverServiceLabel.textContent = "口型";
  }
}


function openSettings() {
  elements.settingsScrim.hidden = false;
  elements.settingsScrim.classList.add("show");
  elements.settingsPanel.classList.add("open");
  elements.settingsScrim.classList.add("open");
  elements.settingsPanel.setAttribute("aria-hidden", "false");
}

function closeSettings() {
  stopVoicePreview();
  elements.settingsScrim.hidden = true;
  elements.settingsScrim.classList.remove("show");
  elements.settingsPanel.classList.remove("open");
  elements.settingsScrim.classList.remove("open");
  elements.settingsPanel.setAttribute("aria-hidden", "true");
}

function setBusy(busy) {
  state.busy = Boolean(busy);
  $("#interrupt").hidden = !busy && !audioPlayer.sources.size && !(state.lipsyncEnabled && segmentState.turnActive);
  // 输入框始终可打字：她回应期间也能先把下一句写好，
  // 真正提交时再由 submitText 拦下来提示「等她说完」。
  elements.messageInput.disabled = false;
  elements.sendButton.disabled = false;
  elements.voiceButton.disabled = state.socket?.readyState !== WebSocket.OPEN;
  elements.composer.classList.toggle("busy", state.busy);
  elements.composerHint.textContent = state.busy
    ? "可随时打断，或先写好下一句"
    : "Enter 发送 · Shift + Enter 换行";
}

function socketUrl() {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${location.host}/ws/chat?client_id=${encodeURIComponent(socketClientId)}`;
}

function sendSocket(payload) {
  if (state.socket?.readyState !== WebSocket.OPEN) {
    showToast("声音服务尚未连接，请稍等。");
    return false;
  }
  state.socket.send(JSON.stringify(payload));
  return true;
}

function updateSystemPromptCount() {
  const count = readRole().prompt.length;
  elements.systemPromptCount.textContent = `${count} / 16000`;
}

function loadSystemPrompt(prompt) {
  state.systemPrompt = prompt || "";
  elements.systemPromptInput.value = state.systemPrompt;
  elements.systemPromptStatus.textContent = state.systemPrompt ? "已同步" : "未配置";
  updateSystemPromptCount();
}

// 语言模型多提供方与角色管理逻辑已分别拆至 providers-panel.js / characters-panel.js

function scheduleSocketReconnect() {
  if (state.reconnectTimer !== null) return;
  state.reconnectTimer = setTimeout(() => {
    state.reconnectTimer = null;
    connectSocket();
  }, 2500);
}

function connectSocket() {
  if (
    state.socket?.readyState === WebSocket.CONNECTING ||
    state.socket?.readyState === WebSocket.OPEN
  ) {
    return;
  }
  if (state.reconnectTimer !== null) {
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
  }

  const socket = new WebSocket(socketUrl());
  state.socket = socket;
  setPresence("正在连接", "listen");

  socket.addEventListener("open", () => {
    if (state.socket !== socket) return;
    setPresence("在线", "listen");
    setBusy(state.busy);
  });

  socket.addEventListener("close", (event) => {
    if (state.socket !== socket) return;
    clearVoiceResultTimeout();
    state.socket = null;
    setPresence("连接中断", "listen");
    elements.voiceButton.disabled = true;
    if (event.code === 4001) {
      setPresence("已在新窗口连接", "listen");
      return;
    }
    scheduleSocketReconnect();
  });

  socket.addEventListener("error", () => {
    if (state.socket !== socket) return;
    showToast("Realtime 服务连接失败。");
  });

  socket.addEventListener("message", async (message) => {
    if (state.socket !== socket) return;
    const event = JSON.parse(message.data);
    await handleRealtimeEvent(event);
  });
}

function responseIdFromEvent(event) {
  return String(event.response_id || event.response?.id || "").trim();
}

function isCurrentResponseEvent(event) {
  if (!state.responseOpen) return false;
  const responseId = responseIdFromEvent(event);
  return !state.activeResponseId || !responseId || responseId === state.activeResponseId;
}

function ensureResponseOpen(event) {
  const responseId = responseIdFromEvent(event);
  if (
    state.responseOpen &&
    (!state.activeResponseId || !responseId || responseId === state.activeResponseId)
  ) {
    return;
  }

  setBusy(true);
  state.activeResponseId = responseId || null;
  state.responseEventIds.clear();
  state.responseOpen = true;
  state.responseParts = [];
  state.responseRawText = "";
  state.responseText = "";
  state.latestResultUrl = null;
  stopPureAudioSubtitleSync();
  audioPlayer.resetTurn();
  elements.replayButton.classList.add("hidden");
  beginSegmentTurn();
  beginAssistantTurn();
}

let interrupted = false;
let timingStart = null;
const timingSteps = new Map();
function startTiming(label) {
  timingStart = performance.now();
  timingSteps.clear();
  markTiming(label);
}
function markTiming(step) {
  if (timingStart === null || timingSteps.has(step)) return;
  timingSteps.set(step, Math.round(performance.now() - timingStart));
  $("#turnTiming").textContent = [...timingSteps].map(([label, ms]) => label + "  " + ms + " ms").join("\n");
}
function isAssistantActive() {
  const videoPlaying = [elements.resultVideo, elements.resultVideoB].some(
    (v) => v && !v.paused && !v.ended,
  );
  return Boolean(
    state.busy ||
      state.responseOpen ||
      segmentState.turnActive ||
      audioPlayer.sources.size ||
      videoPlaying,
  );
}
function stopReply(notifyServer, { keepMic = false, focusInput = true } = {}) {
  interrupted = true;
  if (notifyServer) sendSocket({type:"response.cancel", playback_only: !state.responseOpen});
  state.responseOpen = false;
  state.mediaTurn = null;
  clearSegmentQueue();
  audioPlayer.resetTurn();
  stopPureAudioSubtitleSync();
  restoreIdleAvatar();
  elements.stageFrame.classList.remove("is-rendering");
  elements.replayButton.classList.add("hidden");
  setBusy(false);
  setPresence("在线", "listen");
  if (!keepMic) maybeResumeHandsFree();
  if (focusInput) elements.messageInput.focus();
}
$("#interrupt").addEventListener("click", () => stopReply(true));

async function handleRealtimeEvent(event) {
  const type = event.type || "";
  if (type === "input_audio_buffer.speech_started") {
    if (isAssistantActive()) {
      stopReply(true, { keepMic: true, focusInput: false });
      setPresence("正在倾听", "listen");
      setTurnLabel("我在听，继续说。");
    }
    return;
  }
  if (type === "input_audio_buffer.speech_stopped") startTiming("断句完成");
  if (type === "conversation.item.input_audio_transcription.completed") markTiming("转写返回");
  if (type === "response.created") {
    interrupted = false;
    state.mediaTurn = event.media_turn || null;
    markTiming("开始回应");
  }
  if (interrupted && /^(response|lipsync|heygem)\./.test(type)) return;
  if (event.media_turn && event.media_turn !== state.mediaTurn) return;
  if (type === "lipsync.cancelled") {
    stopReply(false);
    return;
  }

  if (type === "session.created") {
    setPresence("在线", "listen");
    refreshAffinity();
    return;
  }

  if (type === "system.prompt.changed") {
    elements.systemPromptStatus.textContent = "已热更新";
    showToast("人设已保存，下一轮对话立即生效。");
    return;
  }

  if (type === "conversation.item.input_audio_transcription.completed") {
    const transcript = event.transcript?.trim();
    if (transcript) {
      markVoiceTurnAnswered();
      expandDialogue();
      addHistory("user", transcript);
      setTurnLabel(`你刚刚说：“${transcript}”`, true);
      setPresence("她正在想怎么回复你", "think");
    } else {
      clearVoiceResultTimeout();
      setPresence("在线", "listen");
      // 免提模式下 VAD 会被咳嗽、键盘声这类动静触发，转写出来是空的。
      // 那不是"你说了我没听清"，是根本没人说话，弹提示只会显得神经质。
      if (!state.handsFree) showToast(notHeardMessage(), 4200);
    }
    return;
  }

  if (type === "response.created") {
    markVoiceTurnAnswered();
    ensureResponseOpen(event);
    setPresence("她正在想怎么回复你", "think");
    return;
  }

  if (type === "response.output_audio.delta" || type === "response.audio.delta") {
    markTiming("首包音频");
    markVoiceTurnAnswered();
    ensureResponseOpen(event);
    setPresence(state.lipsyncEnabled ? "她正在想怎么回复你" : "正在说话", state.lipsyncEnabled ? "think" : "voice");
    // 开着数字人时声音跟着成片走，这里不放，否则会和视频里的声音重叠；
    // 关掉数字人（纯对话）就得靠这条流直接发声。
    if (!state.lipsyncEnabled && event.delta) {
      audioPlayer.enqueue(event.delta, event.sentence_text).then(() => startPureAudioSubtitleSync()).catch(() => {});
    }
    return;
  }

  if (
    type === "response.output_audio_transcript.done" ||
    type === "response.audio_transcript.done"
  ) {
    ensureResponseOpen(event);
    if (!isCurrentResponseEvent(event)) return;
    const eventId = String(event.event_id || "").trim();
    if (eventId && state.responseEventIds.has(eventId)) return;
    if (eventId) state.responseEventIds.add(eventId);
    const part = cleanAssistantText(event.transcript || "");
    if (!part) return;
    state.responseParts.push(part);
    state.responseRawText = state.responseParts.join(" ");
    state.responseText = cleanAssistantText(state.responseRawText);
    // 无论是否开启数字人，字幕均与音频播放进度严格同步，不提前剧透
    return;
  }

  if (type === "response.done") {
    if (!isCurrentResponseEvent(event)) return;
    refreshAffinity();
    if (state.responseText) addHistory("assistant", state.responseText);
    state.responseOpen = false;
    if (!state.lipsyncEnabled) {
      // 若纯对话本轮未收到音频流，兜底直接展示文字避免空白
      if (!audioPlayer.getProgress().hasAudio && state.responseText) {
        setAssistantText(state.responseText, false);
      } else if (audioPlayer.hasRecordedTurn()) {
        elements.replayButton.classList.remove("hidden");
      }
      setPresence("在线", "listen");
      setBusy(false);
      maybeResumeHandsFree();
      return;
    }
    setPresence("她正在想怎么回复你", "think");
    settleDialogue();
    return;
  }

  if (type === "lipsync.queued" || type === "heygem.queued") {
    markTiming("渲染排队");
    if (!segmentState.turnActive) beginSegmentTurn();
    setPresence("她正在想怎么回复你", "think");
    elements.stageFrame.classList.add("is-rendering");
    elements.avatarVideo.classList.add("rendering");
    return;
  }

  if (
    type === "lipsync.started" ||
    type === "lipsync.progress" ||
    type === "heygem.started" ||
    type === "heygem.progress"
  ) {
    setPresence("她正在想怎么回复你", "think");
    return;
  }

  if (type === "lipsync.turn_end") {
    const lastSeg = Number.isInteger(event.last_segment) ? event.last_segment : null;
    markSegmentTurnEnd(lastSeg);
    return;
  }

  if (type === "lipsync.done" || type === "heygem.done") {
    markTiming("首段视频就绪");
    // 服务端按标点逐句切段渲染：每段带 segment 序号和 final 标记。
    // 双缓冲播放器按序预加载并无缝衔接，整轮所有段播完前绝不闪回原始视频。
    const url = `${event.url}?v=${Date.now()}`;
    const segIdx = Number.isInteger(event.segment) ? event.segment : null;
    const isFinal = event.final !== false;
    state.latestResultUrl = url;
    enqueueSegment(url, segIdx, isFinal, event.cues);

    elements.stageFrame.classList.remove("is-rendering");
    elements.avatarVideo.classList.remove("rendering");
    elements.replayButton.classList.remove("hidden");

    if (isFinal) refreshStatus();
    return;
  }

  if (type === "lipsync.skipped" || type === "heygem.skipped") {
    clearSegmentQueue();
    if (state.responseText) setAssistantText(state.responseText, false);
    elements.stageFrame.classList.remove("is-rendering");
    elements.avatarVideo.classList.remove("rendering");
    setPresence("在线", "listen");
    setBusy(false);
    restoreIdleAvatar();
    showToast(event.reason || "本轮没有生成口型。");
    return;
  }

  if (type === "lipsync.error" || type === "heygem.error") {
    clearSegmentQueue();
    if (state.responseText) setAssistantText(state.responseText, false);
    elements.stageFrame.classList.remove("is-rendering");
    elements.avatarVideo.classList.remove("rendering");
    setPresence("口型失败", "listen");
    setBusy(false);
    restoreIdleAvatar();
    showToast(`口型生成失败：${event.message}`, 5200);
    return;
  }

  if (type === "gateway.error" || type === "error") {
    clearVoiceResultTimeout();
    const error = event.error?.message || event.message || "服务发生错误。";
    showToast(error, 5200);
  }
}

// ── 双缓冲无缝分段播放队列 ───────────────────────────────────────────
// 使用两个 <video> 槽位乒乓交替：当前槽位播放时，空闲槽位在后台预加载下一段。
// 切段瞬间把新槽位以更高 z-index 无过渡直接覆盖上来，再隐藏旧槽位，
// 底层待机原始视频永远不会在段与段之间闪出；若下一段尚未渲染完成，
// 则停留在当前段尾帧等待，直到整轮最后一段（final）播完才柔和切回待机画面。
const segmentState = {
  turnId: 0,
  turnActive: false,
  playingTurnId: 0,
  activeSlotIndex: 0,
  nextExpectedIndex: 0,
  nextFallbackIndex: 0,
  finalSegmentIndex: null,
  readyMap: new Map(), // segmentIndex -> { url, final }
  lastTurnUrls: [],
  lastTurnCues: [],
  lastTurnSentences: [],
  subtitleCleanup: null,
  waiterResolve: null,
  preloadedSlotUrl: ["", ""],
};

function splitSubtitleSentences(text) {
  const clean = cleanAssistantText(text || "");
  if (!clean) return [];
  const matches = clean.match(/[^。！？!?…\n]+[。！？!?…]*|\S+/g);
  return (matches || [clean]).map((s) => s.trim()).filter(Boolean);
}

let pureAudioSubtitleTimer = null;
let pureAudioLastIndex = -1;

function stopPureAudioSubtitleSync() {
  if (pureAudioSubtitleTimer !== null) {
    window.clearInterval(pureAudioSubtitleTimer);
    pureAudioSubtitleTimer = null;
  }
  pureAudioLastIndex = -1;
}

function startPureAudioSubtitleSync({ isReplay = false } = {}) {
  if (!isReplay && state.lipsyncEnabled) return;
  if (pureAudioSubtitleTimer !== null) return;
  pureAudioLastIndex = -1;
  const tick = () => {
    if (!isReplay && state.lipsyncEnabled) {
      stopPureAudioSubtitleSync();
      return;
    }
    const progress = audioPlayer.getProgress();
    if (!progress.hasAudio) {
      if (!state.responseOpen) stopPureAudioSubtitleSync();
      return;
    }
    if (!progress.started) return;

    if (audioPlayer.cues.length) {
      showCueAt(audioPlayer.cues, progress.played);
      if (progress.finished && (isReplay || !state.responseOpen)) stopPureAudioSubtitleSync();
      return;
    }
    const sentences = splitSubtitleSentences(state.responseText);
    if (sentences.length) {
      const offsets = progress.segmentStartOffsets || [];
      let activeIdx = 0;

      if (offsets.length >= 2 && offsets.length === sentences.length) {
        // 音频分段数与句子数严格一致：直接按每句真实音频起始秒数精确切换
        for (let i = 0; i < offsets.length; i += 1) {
          if (progress.played >= offsets[i]) activeIdx = i;
        }
      } else if (!isReplay && state.responseOpen) {
        // 仍在流式合成后续句子中：优先按已到达的音频段边界推进，绝不用变动中的 total 乱估
        if (offsets.length >= 2) {
          for (let i = 0; i < offsets.length; i += 1) {
            if (progress.played >= offsets[i]) activeIdx = i;
          }
          activeIdx = Math.min(activeIdx, sentences.length - 1);
        } else {
          activeIdx = 0;
        }
      } else {
        // 整轮音频已全部收齐（总时长锁定）：按每句字数权重映射到真实总时长
        const weights = sentences.map((line) => Math.max(1, Array.from(line).length));
        const totalWeight = weights.reduce((a, b) => a + b, 0);
        const ratio = Math.min(1, Math.max(0, progress.played / progress.total));
        let acc = 0;
        for (let i = 0; i < weights.length; i += 1) {
          if (ratio >= acc / totalWeight) activeIdx = i;
          acc += weights[i];
        }
      }

      if (activeIdx >= pureAudioLastIndex) {
        pureAudioLastIndex = activeIdx;
        showSubtitleLine(sentences[activeIdx]);
      }
    }

    if (progress.finished && (isReplay || !state.responseOpen)) {
      stopPureAudioSubtitleSync();
    }
  };
  pureAudioSubtitleTimer = window.setInterval(tick, 30);
  tick();
}

function clearSubtitleSync() {
  stopPureAudioSubtitleSync();
  if (typeof segmentState.subtitleCleanup === "function") {
    segmentState.subtitleCleanup();
    segmentState.subtitleCleanup = null;
  }
}

function showSubtitleLine(text) {
  if (!text) return;
  if (elements.assistantText?.textContent === text) return;
  setAssistantText(text, false);
  if (elements.assistantText) {
    elements.assistantText.style.animation = "none";
    void elements.assistantText.offsetWidth;
    elements.assistantText.style.removeProperty("animation");
  }
}

function showCueAt(cues, seconds) {
  for (let i = cues.length - 1; i >= 0; i--) {
    if (seconds >= cues[i].start) {
      showSubtitleLine(cues[i].text);
      return;
    }
  }
}

function bindSubtitleForSegment(video, segIndex, isFinal, isWholeTurn = false, cues = []) {
  clearSubtitleSync();
  // Fragmented MP4 duration changes while rendering. PCM offsets stay fixed.
  if (cues.length) {
    const sync = () => showCueAt(cues, video.currentTime);
    sync();
    if (cues.length > 1) {
      const timer = window.setInterval(sync, 30);
      segmentState.subtitleCleanup = () => window.clearInterval(timer);
    }
    return;
  }
  const freshSentences = splitSubtitleSentences(state.responseText);
  const sentences = freshSentences.length ? freshSentences : segmentState.lastTurnSentences;
  if (!sentences.length) return;
  segmentState.lastTurnSentences = sentences;

  let lines = [];
  if (isWholeTurn) {
    lines = sentences.slice();
  } else if (isFinal) {
    lines = segIndex < sentences.length ? sentences.slice(segIndex) : [sentences[sentences.length - 1]];
  } else {
    lines = [sentences[Math.min(segIndex, sentences.length - 1)]];
  }
  lines = lines.filter(Boolean);
  if (!lines.length) return;

  showSubtitleLine(lines[0]);
  if (lines.length === 1 || !video) return;

  // 单段视频包含多句时，按字数权重映射到播放时间轴，说到哪句出哪句字幕
  const weights = lines.map((line) => Math.max(1, Array.from(line).length));
  const totalWeight = weights.reduce((a, b) => a + b, 0);
  const thresholds = [];
  let acc = 0;
  for (let i = 0; i < weights.length; i += 1) {
    thresholds.push(acc / totalWeight);
    acc += weights[i];
  }

  const onTimeUpdate = () => {
    const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
    if (!duration) return;
    const progress = Math.min(1, Math.max(0, video.currentTime / duration));
    let activeIdx = 0;
    for (let i = 0; i < thresholds.length; i += 1) {
      if (progress >= thresholds[i]) activeIdx = i;
    }
    showSubtitleLine(lines[activeIdx]);
  };
  video.addEventListener("timeupdate", onTimeUpdate);
  segmentState.subtitleCleanup = () => video.removeEventListener("timeupdate", onTimeUpdate);
}

function resultSlots() {
  return elements.resultVideoB
    ? [elements.resultVideo, elements.resultVideoB]
    : [elements.resultVideo];
}

function wakeSegmentWaiter() {
  if (segmentState.waiterResolve) {
    const fn = segmentState.waiterResolve;
    segmentState.waiterResolve = null;
    fn();
  }
}

function beginSegmentTurn() {
  clearSubtitleSync();
  segmentState.turnId += 1;
  segmentState.turnActive = true;
  segmentState.nextExpectedIndex = 0;
  segmentState.nextFallbackIndex = 0;
  segmentState.finalSegmentIndex = null;
  segmentState.readyMap.clear();
  segmentState.lastTurnUrls = [];
  segmentState.lastTurnCues = [];
  segmentState.lastTurnSentences = [];
  wakeSegmentWaiter();
}

function clearSegmentQueue() {
  clearSubtitleSync();
  segmentState.turnId += 1;
  segmentState.turnActive = false;
  segmentState.nextExpectedIndex = 0;
  segmentState.nextFallbackIndex = 0;
  segmentState.finalSegmentIndex = null;
  segmentState.readyMap.clear();
  wakeSegmentWaiter();
}

function markSegmentTurnEnd(lastSegment) {
  if (lastSegment !== null) {
    segmentState.finalSegmentIndex = lastSegment;
  } else {
    segmentState.turnActive = false;
  }
  // End of incoming PCM is not end of video playback.
  if (!segmentState.turnActive) setBusy(false);
  wakeSegmentWaiter();
}

function preloadStandbyIfReady() {
  const slots = resultSlots();
  if (slots.length < 2) return;
  const nextEntry = segmentState.readyMap.get(segmentState.nextExpectedIndex);
  if (!nextEntry) return;
  const standbyIndex = 1 - segmentState.activeSlotIndex;
  const standby = slots[standbyIndex];
  if (!standby || segmentState.preloadedSlotUrl[standbyIndex] === nextEntry.url) return;
  segmentState.preloadedSlotUrl[standbyIndex] = nextEntry.url;
  standby.pause();
  standby.classList.remove("ready", "front", "instant");
  standby.src = nextEntry.url;
  standby.load();
}

function enqueueSegment(url, segmentIndex = null, isFinal = true, cues = []) {
  if (!segmentState.turnActive) {
    beginSegmentTurn();
  }
  const idx = segmentIndex !== null ? segmentIndex : segmentState.nextFallbackIndex++;
  segmentState.readyMap.set(idx, { url, final: isFinal, cues });
  segmentState.lastTurnCues[idx] = cues;
  segmentState.lastTurnUrls[idx] = url;
  if (isFinal) {
    segmentState.finalSegmentIndex = idx;
  }
  if (segmentState.playingTurnId === segmentState.turnId) {
    preloadStandbyIfReady();
  }
  wakeSegmentWaiter();
  if (segmentState.playingTurnId !== segmentState.turnId) {
    void drainSegmentQueue(segmentState.turnId);
  }
}

function waitForNextSegment(turnId, timeoutMs = 45000) {
  return new Promise((resolve) => {
    if (
      turnId !== segmentState.turnId ||
      !segmentState.turnActive ||
      segmentState.readyMap.has(segmentState.nextExpectedIndex) ||
      (segmentState.finalSegmentIndex !== null &&
        segmentState.nextExpectedIndex > segmentState.finalSegmentIndex)
    ) {
      resolve();
      return;
    }
    const timer = window.setTimeout(() => {
      if (segmentState.waiterResolve === done) segmentState.waiterResolve = null;
      resolve("timeout");
    }, timeoutMs);
    const done = () => {
      window.clearTimeout(timer);
      resolve();
    };
    segmentState.waiterResolve = done;
  });
}

async function drainSegmentQueue(turnId) {
  segmentState.playingTurnId = turnId;
  let playedAny = false;
  try {
    while (turnId === segmentState.turnId && segmentState.turnActive) {
      const idx = segmentState.nextExpectedIndex;
      const entry = segmentState.readyMap.get(idx);
      if (!entry) {
        if (
          segmentState.finalSegmentIndex !== null &&
          idx > segmentState.finalSegmentIndex
        ) {
          break;
        }
        // 下一段仍在渲染中：保持当前段尾帧覆盖在屏幕上，绝不闪回原始视频
        const waitResult = await waitForNextSegment(turnId);
        if (turnId !== segmentState.turnId) return;
        if (waitResult !== "timeout") continue;
        if (!segmentState.readyMap.has(segmentState.nextExpectedIndex)) {
          // 超时或被外部结束
          if (
            segmentState.finalSegmentIndex !== null &&
            segmentState.nextExpectedIndex > segmentState.finalSegmentIndex
          ) {
            break;
          }
          // 兜底：若中间某段异常丢失但后续段已到，跳到最小可用段继续播
          const available = [...segmentState.readyMap.keys()].sort((a, b) => a - b);
          if (available.length) {
            segmentState.nextExpectedIndex = available[0];
            continue;
          }
          break;
        }
        continue;
      }

      segmentState.readyMap.delete(idx);
      segmentState.nextExpectedIndex = idx + 1;
      state.latestResultUrl = entry.url;

      const slots = resultSlots();
      const prevSlotIndex = segmentState.activeSlotIndex;
      const nextSlotIndex = playedAny && slots.length > 1 ? 1 - prevSlotIndex : prevSlotIndex;
      const nextVideo = slots[nextSlotIndex];
      const prevVideo = playedAny && nextSlotIndex !== prevSlotIndex ? slots[prevSlotIndex] : null;

      // 当前段开播的同时，提前把更后面的那一段预加载进另一个空闲槽位
      const onPlaying = () => {
        if (turnId === segmentState.turnId && entry.cues.length)
          bindSubtitleForSegment(nextVideo, idx, entry.final, false, entry.cues);
      };
      nextVideo.addEventListener("playing", onPlaying, { once: true });
      const ok = await playVideoInSlot(nextVideo, nextSlotIndex, entry.url, prevVideo, playedAny);
      nextVideo.removeEventListener("playing", onPlaying);
      if (turnId !== segmentState.turnId) return;
      if (ok) {
        const wasFirstSegment = !playedAny;
        segmentState.activeSlotIndex = nextSlotIndex;
        playedAny = true;
        const isLastSegment =
          entry.final ||
          (segmentState.finalSegmentIndex !== null &&
            idx >= segmentState.finalSegmentIndex);
        if (!entry.cues.length)
          bindSubtitleForSegment(nextVideo, idx, isLastSegment, wasFirstSegment && isLastSegment);
        preloadStandbyIfReady();
        await waitForVideoEnd(nextVideo);
        if (turnId === segmentState.turnId) clearSubtitleSync();
      }
      if (turnId !== segmentState.turnId) return;

      if (
        entry.final ||
        (segmentState.finalSegmentIndex !== null &&
          segmentState.nextExpectedIndex > segmentState.finalSegmentIndex)
      ) {
        break;
      }
    }
  } finally {
    if (segmentState.playingTurnId === turnId) {
      segmentState.playingTurnId = 0;
    }
    if (turnId === segmentState.turnId) {
      segmentState.turnActive = false;
      setBusy(false);
      maybeResumeHandsFree();
      $("#interrupt").hidden = true;
      setPresence("在线", "listen");
      restoreIdleAvatar();
    }
  }
}

function waitForVideoEnd(video) {
  return new Promise((resolve) => {
    if (!video || video.ended || video.paused) {
      resolve();
      return;
    }
    const done = () => {
      video.removeEventListener("ended", done);
      video.removeEventListener("error", done);
      video.removeEventListener("emptied", done);
      video.removeEventListener("pause", done);
      resolve();
    };
    video.addEventListener("ended", done);
    video.addEventListener("error", done);
    video.addEventListener("emptied", done);
    video.addEventListener("pause", done);
  });
}

async function playVideoInSlot(video, slotIndex, url, prevVideo, seamless) {
  if (!video || !url) return false;
  applyStageFocus(currentAvatar()?.focus || state.idleVideo?.focus);
  const request = ++state.playbackRequest;
  audioPlayer.stop();

  const alreadyLoaded =
    segmentState.preloadedSlotUrl[slotIndex] === url &&
    video.getAttribute("src") === url &&
    !video.error &&
    video.networkState !== HTMLMediaElement.NETWORK_NO_SOURCE;
  const loadFresh = () => {
    video.pause();
    video.classList.remove("ready", "front", "instant");
    video.src = url;
    segmentState.preloadedSlotUrl[slotIndex] = url;
    video.load();
  };
  if (!alreadyLoaded) {
    loadFresh();
  } else if (video.currentTime > 0.05) {
    video.currentTime = 0;
  }

  const waitCanPlay = () =>
    new Promise((resolve, reject) => {
      const timeout = window.setTimeout(() => {
        cleanup();
        reject(new Error("视频预加载超时"));
      }, 15000);
      const cleanup = () => {
        window.clearTimeout(timeout);
        video.removeEventListener("canplay", ready);
        video.removeEventListener("error", failed);
      };
      const ready = () => {
        cleanup();
        resolve();
      };
      const failed = () => {
        cleanup();
        reject(video.error || new Error("视频加载失败"));
      };
      video.addEventListener("canplay", ready, { once: true });
      video.addEventListener("error", failed, { once: true });
      if (video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) ready();
    });

  try {
    if (video.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) {
      try {
        await waitCanPlay();
      } catch (err) {
        if (!alreadyLoaded || request !== state.playbackRequest) throw err;
        // 预加载期间流式分片偶发异常时自动重建连接重试一次
        loadFresh();
        await waitCanPlay();
      }
    }
    if (request !== state.playbackRequest) return false;
    video.muted = state.muted;
    await video.play();
    if (typeof video.requestVideoFrameCallback === "function") {
      await new Promise((resolve) => {
        const timer = window.setTimeout(resolve, 200);
        video.requestVideoFrameCallback(() => {
          window.clearTimeout(timer);
          resolve();
        });
      });
    } else {
      await new Promise((resolve) => requestAnimationFrame(resolve));
    }
    if (request !== state.playbackRequest) return false;

    // 即时切换：新槽位直接置顶显示，同时隐藏底层待机视频和旧槽位，杜绝任何半透明重影
    video.classList.add("front", "ready");
    markTiming("视频首帧");
    setPresence("正在说话", "voice");
    elements.avatarVideo.classList.add("underneath");
    elements.avatarVideo.pause();
    if (prevVideo && prevVideo !== video) {
      prevVideo.pause();
      prevVideo.classList.remove("ready", "front", "instant");
    }
    return true;
  } catch {
    if (request !== state.playbackRequest) return false;
    elements.replayButton.classList.remove("hidden");
    showToast("点击“重播”开始有声回放。");
    return false;
  }
}

async function playRenderedVideo() {
  const urls = segmentState.lastTurnUrls.slice();
  const cues = segmentState.lastTurnCues.slice();
  const savedSentences = segmentState.lastTurnSentences.slice();
  if (state.lipsyncEnabled && (urls.length || state.latestResultUrl)) {
    if (state.busy || segmentState.turnActive) return;
    if (!urls.length) urls.push(state.latestResultUrl);
    beginSegmentTurn();
    segmentState.lastTurnSentences = savedSentences;
    urls.forEach((url, index) => {
      enqueueSegment(url, index, index === urls.length - 1, cues[index]);
    });
    return;
  }
  if (audioPlayer.hasRecordedTurn()) {
    stopPureAudioSubtitleSync();
    const ok = await audioPlayer.replay();
    if (ok) {
      startPureAudioSubtitleSync({ isReplay: true });
    }
  }
}

function textToPcm16(floatSamples, inputRate, outputRate = 16000) {
  if (inputRate === outputRate) {
    return Int16Array.from(floatSamples, (sample) =>
      Math.max(-32768, Math.min(32767, Math.round(sample * 32767))),
    );
  }
  const ratio = inputRate / outputRate;
  const outputLength = Math.round(floatSamples.length / ratio);
  const output = new Int16Array(outputLength);
  let outputIndex = 0;
  let inputIndex = 0;

  while (outputIndex < outputLength) {
    const nextInputIndex = Math.round((outputIndex + 1) * ratio);
    let sum = 0;
    let count = 0;
    for (let index = inputIndex; index < nextInputIndex && index < floatSamples.length; index += 1) {
      sum += floatSamples[index];
      count += 1;
    }
    const sample = count ? sum / count : 0;
    output[outputIndex] = Math.max(-32768, Math.min(32767, Math.round(sample * 32767)));
    outputIndex += 1;
    inputIndex = nextInputIndex;
  }
  return output;
}

function pcmToBase64(pcm) {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  let binary = "";
  for (let index = 0; index < bytes.length; index += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000));
  }
  return btoa(binary);
}

// ── 两个开关：数字人 / 免提 ───────────────────────────────
// 都存在 localStorage，刷新后保持上次的选择。

function applyMuteState() {
  const muted = Boolean(state.muted);
  for (const video of [elements.resultVideo, elements.resultVideoB]) {
    if (video) video.muted = muted;
  }
  audioPlayer.setMuted(muted);
  if (elements.muteButton) {
    elements.muteButton.classList.toggle("is-muted", muted);
    elements.muteButton.setAttribute("aria-pressed", String(muted));
    elements.muteButton.setAttribute("aria-label", muted ? "取消静音" : "静音");
    elements.muteButton.title = muted ? "已静音，点击恢复声音" : "点击静音";
    const label = elements.muteButton.querySelector("span");
    if (label) label.textContent = muted ? "已静音" : "声音";
  }
}

function toggleMute() {
  state.muted = !state.muted;
  localStorage.setItem("ag.muted", state.muted ? "1" : "0");
  applyMuteState();
  showToast(state.muted ? "已静音。" : "已恢复声音。");
}

function applyLipsyncToggle() {
  const on = state.lipsyncEnabled;
  elements.lipsyncToggle.setAttribute("aria-pressed", String(on));
  elements.lipsyncToggle.title = on
    ? "数字人开启：会生成口型画面，一轮十几秒"
    : "纯对话：只出声不生成画面，快很多";
  // 关掉数字人时让待机画面继续循环，不要停在某一帧
  if (!on) {
    clearSegmentQueue();
    restoreIdleAvatar();
  }
}

function toggleLipsync() {
  state.lipsyncEnabled = !state.lipsyncEnabled;
  localStorage.setItem("lipsyncEnabled", state.lipsyncEnabled ? "1" : "0");
  applyLipsyncToggle();
  // 告诉服务端这一轮之后要不要渲染口型
  fetch("/api/lipsync-enabled", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: state.lipsyncEnabled }),
  })
    .then(() => refreshStatus())
    .catch(() => {});
  showToast(state.lipsyncEnabled ? "数字人已开启。" : "已切到纯对话，响应会快很多。");
}

// 音色克隆与好感度面板逻辑已分别拆至 voices-panel.js / affinity-panel.js
elements.addVoice.addEventListener("click", openVoiceEditor);
elements.cancelVoice.addEventListener("click", closeVoiceEditor);
elements.saveVoice.addEventListener("click", submitVoice);
elements.voiceFile.addEventListener("change", (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  pendingVoiceFile = file;
  elements.voiceFileLabel.textContent = file.name;
  // 名字留空就拿文件名垫上，省一步输入
  if (!elements.voiceName.value.trim()) {
    elements.voiceName.value = file.name.replace(/\.[^.]+$/, "").slice(0, 40);
  }
});

function applyHandsFreeToggle() {
  const on = state.handsFree;
  elements.handsFreeToggle.setAttribute("aria-pressed", String(on));
  elements.voiceLabel.textContent = on
    ? (state.recording ? "正在聆听" : "点击开始聆听")
    : "按住说话";
  elements.micDock.classList.toggle("listening", Boolean(on && state.recording));
  elements.voiceButton.setAttribute("aria-label", on ? "点击停止聆听" : "按住说话");
}

function toggleHandsFree() {
  state.handsFree = !state.handsFree;
  localStorage.setItem("handsFree", state.handsFree ? "1" : "0");
  applyHandsFreeToggle();
  if (state.handsFree) {
    showToast("免提已开启：直接说就行，说完自动断句。");
    startHandsFree();
  } else {
    showToast("已关闭免提，恢复按住说话。");
    state.recordingRequested = false;
    stopRecording({ expectReply: false });
  }
}

function startHandsFree() {
  if (!state.handsFree || state.recording || state.recordingStarting) return;
  state.recordingRequested = true;
  // 高亮等录音真的起来了再点亮（见 startRecording 里 state.recording = true 之后），
  // 否则麦克风权限被拒时会一直亮着，看起来在听其实没有。
  startRecording();
}

/** 一轮结束后，免提模式要自动把麦克风重新打开继续听。 */
function maybeResumeHandsFree() {
  if (!state.handsFree) return;
  // 留一点间隔，避免把她自己的尾音当成新的一句
  setTimeout(startHandsFree, 400);
}

async function startRecording() {
  if (
    !state.recordingRequested ||
    state.recording ||
    state.recordingStarting ||
    state.stoppingRecording
  ) {
    return;
  }
  clearVoiceResultTimeout();
  state.voiceTurnAnswered = false;
  expandDialogue();
  state.recordingStarting = true;
  try {
    await audioPlayer.activate();
    const micConstraints = {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    };
    // 用户在设置里选过麦克风就用指定的，否则用浏览器默认设备
    const savedMicId = localStorage.getItem("ag.micDeviceId");
    if (savedMicId) micConstraints.deviceId = { exact: savedMicId };
    const stream = await navigator.mediaDevices.getUserMedia({ audio: micConstraints });
    if (!state.recordingRequested) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    const context = new AudioContext({ latencyHint: "interactive" });
    await context.resume();
    if (!state.recordingRequested) {
      stream.getTracks().forEach((track) => track.stop());
      await context.close();
      return;
    }
    const source = context.createMediaStreamSource(stream);
    const processor = context.createScriptProcessor(1024, 1, 1);
    const sink = context.createGain();
    sink.gain.value = 0;

    processor.onaudioprocess = (audioEvent) => {
      if (!state.recording || state.socket?.readyState !== WebSocket.OPEN) return;
      const input = audioEvent.inputBuffer.getChannelData(0);
      const pcm = textToPcm16(input, context.sampleRate);
      sendSocket({
        type: "input_audio_buffer.append",
        audio: pcmToBase64(pcm),
      });
    };

    state.microphoneStream = stream;
    state.inputContext = context;
    state.inputProcessor = processor;
    state.inputSource = source;
    state.inputSink = sink;
    state.recording = true;
    state.stoppingRecording = false;
    // 授权成功后才能拿到设备名，这时候刷新设置里的麦克风列表
    refreshMicDevices();
    if (state.handsFree) {
      elements.micDock.classList.add("listening");
      elements.voiceLabel.textContent = "正在聆听";
    }

    source.connect(processor);
    processor.connect(sink);
    sink.connect(context.destination);
    elements.voiceButton.classList.add("recording");
    elements.voiceOrbWrap.classList.add("recording");
    elements.voiceLabel.textContent = state.handsFree ? "正在聆听" : "松开结束录音";
    elements.voiceButton.setAttribute(
      "aria-label",
      state.handsFree ? "正在免提聆听，点击暂停" : "正在录音，松开结束",
    );
    elements.voiceButton.setAttribute("aria-pressed", "true");
    elements.voiceButton.title = state.handsFree ? "点击暂停聆听" : "松开结束";
    setPresence("正在倾听", "listen");
    setTurnLabel("我在听，慢慢说。");
  } catch (error) {
    state.recordingRequested = false;
    elements.voiceOrbWrap.classList.remove("holding");
    elements.composer.classList.add("attention");
    showToast("没有可用麦克风，已保留键盘输入。");
    elements.messageInput.focus();
  } finally {
    state.recordingStarting = false;
  }
}

/**
 * @param {{expectReply?: boolean}} [options] expectReply=false 表示这是"主动停止聆听"
 *   （关免提、点暂停），不是说完一句等回复，所以不该装超时提示。
 */
async function stopRecording({ expectReply = true } = {}) {
  state.recordingRequested = false;
  elements.voiceOrbWrap.classList.remove("holding");
  if (!state.recording || state.stoppingRecording) return;
  state.stoppingRecording = true;
  elements.voiceLabel.textContent = "正在收尾……";

  // Keep the graph alive for a few processing quanta so the samples spoken
  // immediately before release are delivered before disconnecting.
  await new Promise((resolve) => setTimeout(resolve, 90));
  state.recording = false;
  elements.micDock.classList.remove("listening");
  elements.voiceButton.classList.remove("recording");
  elements.voiceOrbWrap.classList.remove("recording");
  elements.voiceLabel.textContent = state.handsFree ? "已暂停聆听" : "按住说话";
  elements.voiceButton.setAttribute("aria-label", state.handsFree ? "点击继续聆听" : "按住说话");
  elements.voiceButton.setAttribute("aria-pressed", "false");
  elements.voiceButton.title = "按住说话";

  state.inputProcessor?.disconnect();
  state.inputSource?.disconnect();
  state.inputSink?.disconnect();
  state.microphoneStream?.getTracks().forEach((track) => track.stop());
  await state.inputContext?.close();

  state.inputProcessor = null;
  state.inputSource = null;
  state.inputSink = null;
  state.microphoneStream = null;
  state.inputContext = null;
  state.stoppingRecording = false;

  setPresence("她正在想怎么回复你", "think");
  // Keep a deliberate 0.5s tail after the user's last sample so the recognizer
  // does not clip the final syllable. The remaining silence flushes server VAD.
  const totalSilenceMs = RECORDING_TAIL_PADDING_MS + SERVER_VAD_FLUSH_MS;
  const silence = pcmToBase64(new Int16Array(Math.round((16000 * totalSilenceMs) / 1000)));
  const appended = sendSocket({ type: "input_audio_buffer.append", audio: silence });
  const committed = appended && sendSocket({ type: "input_audio_buffer.commit" });
  if (committed && expectReply) {
    armVoiceResultTimeout();
  }
}

async function uploadSceneImage(file) {
  if (!file) return;
  const validMime = ["image/jpeg", "image/png", "image/webp"].includes(file.type);
  const validSuffix = /\.(jpe?g|png|webp)$/i.test(file.name || "");
  if (!validMime && !validSuffix) {
    showToast("请选择 JPG、PNG 或 WebP 格式的图片。");
    return;
  }
  if (file.size > 15 * 1024 * 1024) {
    showToast("图片不能超过 15 MB。");
    return;
  }

  const seq = ++state.sceneUploadSeq;
  if (state.sceneObjectUrl) {
    URL.revokeObjectURL(state.sceneObjectUrl);
    state.sceneObjectUrl = null;
  }
  state.sceneObjectUrl = URL.createObjectURL(file);
  elements.sceneThumb.src = state.sceneObjectUrl;
  elements.sceneTitle.textContent = file.name || "当前场景照片";
  elements.sceneStatus.textContent = "正在静默看图，不会主动播报……";
  elements.scenePreview.classList.remove("error");
  elements.scenePreview.classList.add("loading");
  elements.scenePreview.hidden = false;
  elements.sceneImageButton.classList.add("has-scene");

  const task = (async () => {
    try {
      const response = await fetch("/api/scene-image", {
        method: "POST",
        headers: {
          "Content-Type": file.type || "application/octet-stream",
        },
        body: file,
      });
      const payload = await response.json().catch(() => ({}));
      if (seq !== state.sceneUploadSeq) return;
      if (!response.ok) {
        throw new Error(payload.detail || "图片理解失败");
      }
      elements.scenePreview.classList.remove("loading", "error");
      elements.sceneStatus.textContent = "她已看到这个画面 · 直接说话或打字即可";
    } catch (error) {
      if (seq !== state.sceneUploadSeq) return;
      elements.scenePreview.classList.remove("loading");
      elements.scenePreview.classList.add("error");
      elements.sceneStatus.textContent = error.message || "图片理解失败";
      showToast(error.message || "图片理解失败", 4500);
    } finally {
      if (seq === state.sceneUploadSeq) {
        state.sceneUploadPromise = null;
      }
    }
  })();

  state.sceneUploadPromise = task;
  await task;
}

async function clearSceneImage() {
  state.sceneUploadSeq += 1;
  state.sceneUploadPromise = null;
  if (state.sceneObjectUrl) {
    URL.revokeObjectURL(state.sceneObjectUrl);
    state.sceneObjectUrl = null;
  }
  elements.scenePreview.hidden = true;
  elements.scenePreview.classList.remove("loading", "error");
  elements.sceneThumb.removeAttribute("src");
  elements.sceneImageButton.classList.remove("has-scene");
  try {
    await fetch("/api/scene-image", { method: "DELETE" });
  } catch {
    // 忽略网络错误
  }
}

async function submitText() {
  const text = elements.messageInput.value.trim();
  if (!text) return;
  // 她还在回应时，先不发送——保留你已输入的内容，提示等这句说完再发。
  if (state.busy) {
    showToast("可以先点打断，再发送这句话。");
    elements.messageInput.focus();
    return;
  }
  if (state.sceneUploadPromise) {
    setPresence("正在看图", "think");
    await state.sceneUploadPromise;
  }
  clearVoiceResultTimeout();
  expandDialogue();
  audioPlayer.activate().catch(() => {});
  if (!sendSocket({ type: "user.text", text })) return;
  startTiming("文字发送");
  addHistory("user", text);
  setTurnLabel(`你说：“${text}”`, true);
  elements.messageInput.value = "";
  elements.messageInput.style.height = "auto";
  setPresence("她正在想怎么回复你", "think");
}

function uploadAvatar(file) {
  const isImage =
    ["image/jpeg", "image/png", "image/webp"].includes(file.type) ||
    /\.(jpe?g|png|webp)$/i.test(file.name);
  const isVideo =
    ["video/mp4", "video/quicktime", "video/webm"].includes(file.type) ||
    /\.(mp4|mov|m4v|webm)$/i.test(file.name);
  if (!isImage && !isVideo) {
    showToast("请选择 MP4/MOV/WebM 视频，或 JPG/PNG/WebP 单张照片。");
    return;
  }
  if (isImage && file.size > 20 * 1024 * 1024) {
    showToast("角色图片不能超过 20MB。");
    return;
  }

  const previewUrl = isVideo ? URL.createObjectURL(file) : null;
  if (previewUrl) {
    elements.avatarVideo.src = previewUrl;
    playIdleVideo(previewUrl);
  }
  elements.avatarName.textContent = file.name;
  elements.uploadProgress.style.width = "2%";

  const request = new XMLHttpRequest();
  request.open(
    "POST",
    `/api/avatar?driver=${encodeURIComponent(state.avatarDriver)}&filename=${encodeURIComponent(file.name)}`,
  );
  const uploadOwner = characterStore.activeId;
  request.setRequestHeader("X-Character-Id", uploadOwner);
  request.upload.addEventListener("progress", (event) => {
    if (event.lengthComputable) {
      elements.uploadProgress.style.width = `${Math.round((event.loaded / event.total) * 100)}%`;
    }
  });
  request.addEventListener("load", () => {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    elements.uploadProgress.style.width = "100%";
    setTimeout(() => (elements.uploadProgress.style.width = "0%"), 600);
    if (uploadOwner !== characterStore.activeId) return;
    if (request.status >= 200 && request.status < 300) {
      const payload = JSON.parse(request.responseText);
      state.avatarDriver = payload.driver;
      updateAvatarDriverMode();
      if (payload.idleVideo) {
        state.idleVideo = payload.idleVideo;
        if (state.config) state.config.idleVideo = payload.idleVideo;
        elements.idleVideoName.textContent = payload.idleVideo.name || file.name;
      }
      setAvatar(payload.avatar);
      restoreIdleAvatar();
      closeSettings();
      showToast(
        payload.isPhoto
          ? "单张照片已设为角色影像与待机画面，说话时会自动生成口型、眨眼与微动。"
          : "角色视频已更新，下一轮会使用它生成口型。",
        4000,
      );
    } else {
      let detail = request.statusText;
      try {
        detail = JSON.parse(request.responseText).detail || detail;
      } catch {
        // Keep the HTTP status text when the response is not JSON.
      }
      showToast(`上传失败：${detail}`);
    }
  });
  request.addEventListener("error", () => showToast("素材上传失败，请检查本地服务。"));
  request.send(file);
}

function uploadIdleVideo(file) {
  const isImage =
    ["image/jpeg", "image/png", "image/webp"].includes(file.type) ||
    /\.(jpe?g|png|webp)$/i.test(file.name);
  const isVideo =
    ["video/mp4", "video/quicktime", "video/webm"].includes(file.type) ||
    /\.(mp4|mov|m4v|webm)$/i.test(file.name);
  if (!isImage && !isVideo) {
    showToast("待机影像请选择 MP4/MOV/WebM 视频，或 JPG/PNG/WebP 图片。");
    return;
  }
  if (isImage && file.size > 20 * 1024 * 1024) {
    showToast("待机图片不能超过 20MB。");
    return;
  }
  if (file.size > 2 * 1024 * 1024 * 1024) {
    showToast("待机视频不能超过 2GB。");
    return;
  }

  const previous = state.idleVideo;
  const previewUrl = isVideo ? URL.createObjectURL(file) : null;
  elements.idleVideoName.textContent = file.name;
  if (previewUrl) {
    elements.avatarVideo.src = previewUrl;
    playIdleVideo(previewUrl);
  }
  elements.idleUploadProgress.style.width = "2%";

  const request = new XMLHttpRequest();
  request.open(
    "POST",
    `/api/idle-video?filename=${encodeURIComponent(file.name)}`,
  );
  const uploadOwner = characterStore.activeId;
  request.setRequestHeader("X-Character-Id", uploadOwner);
  request.upload.addEventListener("progress", (event) => {
    if (event.lengthComputable) {
      elements.idleUploadProgress.style.width =
        `${Math.round((event.loaded / event.total) * 100)}%`;
    }
  });
  request.addEventListener("load", () => {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    elements.idleUploadProgress.style.width = "100%";
    setTimeout(() => (elements.idleUploadProgress.style.width = "0%"), 600);
    if (uploadOwner !== characterStore.activeId) return;
    if (request.status >= 200 && request.status < 300) {
      const payload = JSON.parse(request.responseText);
      state.idleVideo = payload.idleVideo;
      if (state.config) state.config.idleVideo = payload.idleVideo;
      restoreIdleAvatar();
      closeSettings();
      showToast(isImage ? "待机图片已更新。" : "待机视频已更新，空闲时会自动循环播放。");
    } else {
      state.idleVideo = previous;
      restoreIdleAvatar();
      let detail = request.statusText;
      try {
        detail = JSON.parse(request.responseText).detail || detail;
      } catch {
        // Keep the HTTP status text when the response is not JSON.
      }
      showToast(`待机视频上传失败：${detail}`);
    }
    URL.revokeObjectURL(previewUrl);
  });
  request.addEventListener("error", () => {
    if (uploadOwner !== characterStore.activeId) { URL.revokeObjectURL(previewUrl); return; }
    state.idleVideo = previous;
    restoreIdleAvatar();
    elements.idleUploadProgress.style.width = "0%";
    URL.revokeObjectURL(previewUrl);
    showToast("待机视频上传失败，请检查本地服务。");
  });
  request.send(file);
}

async function refreshStatus() {
  try {
    const response = await fetch("/api/status");
    const services = await response.json();
    if (state.config) state.config.services = services;
    updateServices(services);
  } catch {
    showToast("无法读取本地服务状态。");
  }
}

async function initialize() {
  elements.voiceButton.disabled = true;
  // 好感度单独先拉一次：/api/config 要顺带体检各路服务，慢的时候要好几秒，
  // 不该让这条进度条陪着一起空在那儿。
  refreshAffinity();
  loadVoices();
  try {
    const response = await fetch("/api/config");
    const config = await response.json();
    state.config = config;
    state.avatarDriver = config.lipsync?.driver === "image" ? "image" : "video";
    updateAvatarDriverMode();
    if (typeof config.lipsync?.enabled === "boolean") {
      state.lipsyncEnabled = config.lipsync.enabled;
      localStorage.setItem("lipsyncEnabled", state.lipsyncEnabled ? "1" : "0");
    }
    state.avatar = config.avatar || null;
    state.idleVideo = config.idleVideo || null;
    loadLlmProvider(config.llmProvider || null);
    loadSystemPrompt(config.systemPrompt || "");
    if (config.characters) loadCharacters(config.characters);
    renderAffinity(config.affinity);
    restoreIdleAvatar();
  } catch (error) {
    showToast(`界面配置加载失败：${error.message}`);
    restoreIdleAvatar();
  }
  // 套用上次记住的开关
  applyLipsyncToggle();
  applyHandsFreeToggle();
  applyMuteState();

  connectSocket();
  setInterval(refreshStatus, 15000);
}

elements.composer.addEventListener("submit", (event) => {
  event.preventDefault();
  submitText();
});

elements.messageInput.addEventListener("input", () => {
  elements.messageInput.style.height = "auto";
  elements.messageInput.style.height = `${Math.min(elements.messageInput.scrollHeight, 110)}px`;
  if (elements.messageInput.value.trim()) {
    expandDialogue();
  } else if (!state.responseOpen) {
    settleDialogue(420);
  }
});

elements.messageInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    submitText();
  }
});

// ── 麦克风选择（设置面板）─────────────────────────────────
// 浏览器限制：麦克风授权之前 enumerateDevices 只给空名字。
// 所以列表在两处刷新：① 语音按钮授权成功后；② 用户点开这个下拉框时
// 主动请求一次授权（只拿权限，采到的音轨立即丢弃），刷新出真实设备名。
async function refreshMicDevices() {
  if (!elements.micSelect || !navigator.mediaDevices?.enumerateDevices) return;
  try {
    const devices = (await navigator.mediaDevices.enumerateDevices())
      .filter((d) => d.kind === "audioinput");
    const saved = localStorage.getItem("ag.micDeviceId") || "";
    const select = elements.micSelect;
    select.innerHTML = "";
    select.append(new Option("系统默认设备", ""));
    const hasNames = devices.some((d) => d.label);
    for (const device of devices) {
      const label = device.label || "（未授权，点开后允许麦克风即可显示）";
      select.append(new Option(label, device.deviceId));
    }
    // 保存过的设备可能已拔掉：找得到就选中，找不到回默认
    const exists = devices.some((d) => d.deviceId === saved);
    select.value = exists ? saved : "";
    if (saved && !exists) localStorage.removeItem("ag.micDeviceId");
    if (!devices.length) {
      elements.micStatus.textContent = "没检测到输入设备 —— 检查 Windows 声音设置。";
    } else if (!hasNames) {
      elements.micStatus.textContent = "浏览器还没授权：再点一次本下拉框并在弹窗里点「允许」，就会显示设备名。";
    } else {
      elements.micStatus.textContent = exists
        ? "当前使用上面选中的麦克风。"
        : "未指定：使用系统默认输入设备。";
    }
  } catch {
    elements.micStatus.textContent = "读不到麦克风列表，请检查浏览器权限。";
  }
}

let micPermissionRequested = false;
async function ensureMicPermissionThenRefresh() {
  if (micPermissionRequested) return;
  micPermissionRequested = true;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((track) => track.stop());
  } catch {
    /* 用户拒绝授权：列表保持占位，不影响键盘输入 */
  }
  await refreshMicDevices();
  micPermissionRequested = false;
}

elements.micSelect.addEventListener("mousedown", ensureMicPermissionThenRefresh);
elements.micSelect.addEventListener("focus", ensureMicPermissionThenRefresh);

elements.micSelect.addEventListener("change", () => {
  const id = elements.micSelect.value;
  if (id) localStorage.setItem("ag.micDeviceId", id);
  else localStorage.removeItem("ag.micDeviceId");
  elements.micStatus.textContent = id
    ? "已切换。下一次开始录音生效（正在录音就先松开再说一次）。"
    : "已恢复为系统默认输入设备，下一次开始录音生效。";
});

refreshMicDevices();

elements.voiceButton.addEventListener("pointerdown", (event) => {
  if (elements.voiceButton.disabled || (event.pointerType === "mouse" && event.button !== 0)) {
    return;
  }
  event.preventDefault();
  // 免提模式下按钮是"开/停聆听"的开关，不是按住说话
  if (state.handsFree) {
    if (state.recording) {
      state.recordingRequested = false;
      elements.micDock.classList.remove("listening");
      stopRecording({ expectReply: false });
    } else {
      startHandsFree();
    }
    return;
  }
  if (isAssistantActive()) {
    stopReply(true, { keepMic: true, focusInput: false });
  }
  state.recordingRequested = true;
  state.voicePointerId = event.pointerId;
  elements.voiceOrbWrap.classList.add("holding");
  try {
    elements.voiceButton.setPointerCapture(event.pointerId);
  } catch {
    // Pointer capture is optional; pointerup on the button still stops recording.
  }
  startRecording();
});

function endVoicePointer(event) {
  if (state.handsFree) return;     // 免提模式不靠松手断句，交给服务端 VAD
  if (state.voicePointerId !== event.pointerId) return;
  event.preventDefault();
  state.voicePointerId = null;
  stopRecording();
}

elements.voiceButton.addEventListener("pointerup", endVoicePointer);
elements.voiceButton.addEventListener("pointercancel", endVoicePointer);
elements.voiceButton.addEventListener("lostpointercapture", endVoicePointer);
elements.voiceButton.addEventListener("contextmenu", (event) => event.preventDefault());
elements.voiceButton.addEventListener("keydown", (event) => {
  if (
    !event.repeat &&
    (event.key === " " || event.key === "Enter") &&
    !elements.voiceButton.disabled
  ) {
    event.preventDefault();
    if (!state.handsFree && isAssistantActive()) {
      stopReply(true, { keepMic: true, focusInput: false });
    }
    state.recordingRequested = true;
    elements.voiceOrbWrap.classList.add("holding");
    startRecording();
  }
});
elements.voiceButton.addEventListener("keyup", (event) => {
  if (event.key === " " || event.key === "Enter") {
    event.preventDefault();
    stopRecording();
  }
});
window.addEventListener("blur", () => {
  if (state.handsFree) return;
  if (state.recordingRequested) {
    state.voicePointerId = null;
    stopRecording();
  }
});

elements.historyToggle.addEventListener("click", () => elements.history.classList.toggle("open"));
elements.lipsyncToggle.addEventListener("click", toggleLipsync);
elements.handsFreeToggle.addEventListener("click", toggleHandsFree);
elements.muteButton?.addEventListener("click", toggleMute);
elements.settingsButton.addEventListener("click", openSettings);
elements.settingsClose.addEventListener("click", closeSettings);
elements.settingsScrim.addEventListener("click", closeSettings);
elements.refreshStatus.addEventListener("click", refreshStatus);
elements.addProvider.addEventListener("click", () => openProviderEditor(null, false));
elements.addCustomProvider.addEventListener("click", () => openProviderEditor(null, true));
elements.cancelProvider.addEventListener("click", closeProviderEditor);
elements.providerKind.addEventListener("change", () => selectPreset(elements.providerKind.value));
elements.saveLlmProvider.addEventListener("click", saveLlmProvider);
elements.clearLlmApiKey.addEventListener("click", clearLlmApiKey);
elements.replayButton.addEventListener("click", playRenderedVideo);
elements.sceneImageButton.addEventListener("click", () => elements.sceneImageInput.click());
elements.sceneImageInput.addEventListener("change", () => {
  const [file] = elements.sceneImageInput.files;
  if (file) void uploadSceneImage(file);
  elements.sceneImageInput.value = "";
});
elements.sceneClear.addEventListener("click", () => void clearSceneImage());
elements.messageInput.addEventListener("paste", (event) => {
  const items = event.clipboardData?.items;
  if (!items) return;
  for (const item of items) {
    if (item.type && item.type.startsWith("image/")) {
      const file = item.getAsFile();
      if (file) {
        event.preventDefault();
        void uploadSceneImage(file);
        return;
      }
    }
  }
});
elements.composer.addEventListener("dragover", (event) => {
  if ([...(event.dataTransfer?.types || [])].includes("Files")) {
    event.preventDefault();
    elements.composer.classList.add("drag-over");
  }
});
elements.composer.addEventListener("dragleave", () => {
  elements.composer.classList.remove("drag-over");
});
elements.composer.addEventListener("drop", (event) => {
  elements.composer.classList.remove("drag-over");
  const file = [...(event.dataTransfer?.files || [])].find((f) =>
    f.type.startsWith("image/"),
  );
  if (file) {
    event.preventDefault();
    void uploadSceneImage(file);
  }
});
elements.avatarInput.addEventListener("change", () => {
  const [file] = elements.avatarInput.files;
  if (file) uploadAvatar(file);
  elements.avatarInput.value = "";
});
elements.idleVideoInput.addEventListener("change", () => {
  const [file] = elements.idleVideoInput.files;
  if (file) uploadIdleVideo(file);
  elements.idleVideoInput.value = "";
});
elements.systemPromptInput.addEventListener("input", () => {
  updateSystemPromptCount();
  elements.systemPromptStatus.textContent =
    elements.systemPromptInput.value.trim() === state.systemPrompt ? "已同步" : "有未保存修改";
});
elements.saveSystemPrompt.addEventListener("click", saveSystemPrompt);
elements.addCharacter?.addEventListener("click", startNewCharacter);
elements.cancelNewCharacter?.addEventListener("click", () => {
  loadCharacters(characterStore);
});

$$("[data-open-upload]").forEach((button) => button.addEventListener("click", openSettings));

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeSettings();
});

window.addEventListener("resize", () => {
  $$(".assistant-reply", elements.assistantReplies).forEach(fitAssistantLine);
});

fitAssistantLine(elements.assistantText);

window.addEventListener("pagehide", () => {
  if (typeof navigator.sendBeacon === "function") {
    navigator.sendBeacon("/api/client-bye");
  }
});

window.addEventListener("DOMContentLoaded", initialize, { once: true });
