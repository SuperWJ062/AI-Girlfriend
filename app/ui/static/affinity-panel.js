// ── 好感度展示与设置面板（从 app.js 拆分）──────────────────────────────
let bondLevelShown = null;

function renderAffinity(data) {
  if (!data || typeof data.level !== "number") return;
  state.affinity = data;
  const enabled = data.enabled !== false;

  const isMax = data.nextAt === null || data.nextAt === undefined;
  const progress = isMax ? 1 : Math.max(0, Math.min(1, data.progress || 0));

  elements.bond.hidden = !enabled;
  elements.bondFill.style.width = `${(progress * 100).toFixed(2)}%`;
  elements.bondTrack.setAttribute("aria-valuenow", Math.round(progress * 100));
  elements.bondTrack.setAttribute(
    "aria-valuetext",
    isMax ? `${data.levelName}，已满` : `${data.levelName}，距${data.nextName}还有${Math.ceil(data.nextAt - data.points)}分`,
  );
  elements.bondLevel.textContent = data.levelName || "";

  elements.bondNotches.replaceChildren();

  const bits = [`${data.turns} 轮`, `${data.days} 天`];
  if (isMax) {
    bits.push("已是最亲近的一档");
  } else {
    bits.push(`距「${data.nextName}」还差 ${Math.max(0, Math.ceil(data.nextAt - data.points))}`);
    if (data.dailyCapReached) bits.push("今天的聊天成长已满，明天继续");
  }
  elements.bondMeta.innerHTML = bits.map((t) => `<em>${t}</em>`).join(" · ");

  if (typeof data.personaLevel === "number" && data.personaLevel < data.level) {
    const hint = document.createElement("span");
    hint.className = "pending";
    hint.textContent = ` · 她还停在「${data.personaName}」，下次打开生效`;
    elements.bondMeta.append(hint);
  }

  if (enabled && bondLevelShown !== null && data.level > bondLevelShown) {
    elements.bond.classList.remove("levelled");
    void elements.bond.offsetWidth;   // 重启动画
    elements.bond.classList.add("levelled");
    showToast(`好感度升到「${data.levelName}」了。`, 5000);
  }
  bondLevelShown = data.level;
  renderAffinitySettings(data);
}

function renderAffinitySettings(data) {
  if (!elements.affinityLevelList || !data) return;
  const levels = Array.isArray(data.levels) ? data.levels : [];
  if (!levels.length) return;
  const enabled = data.enabled !== false;

  const toggleBtn = document.getElementById("affinityToggleBtn");
  if (toggleBtn) {
    toggleBtn.textContent = enabled ? "已开启" : "已关闭";
    toggleBtn.setAttribute("aria-pressed", String(enabled));
    toggleBtn.onclick = () => toggleAffinityEnabled(!enabled);
  }
  if (elements.affinitySettingMeta) {
    elements.affinitySettingMeta.textContent = enabled ? (data.levelName || "") : "已关闭";
  }
  const active = levels.find((item) => item.level === data.level) || levels[0];
  if (elements.affinityLevelDesc) {
    elements.affinityLevelDesc.textContent = enabled
      ? (active?.description || "")
      : "当前角色已关闭亲近度系统，对话完全按角色人设进行，不注入亲密阶段指令。";
  }

  elements.affinityLevelList.replaceChildren();
  for (const item of levels) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "affinity-level-btn" + (enabled && item.level === data.level ? " active" : "");
    btn.setAttribute("role", "radio");
    btn.setAttribute("aria-checked", String(enabled && item.level === data.level));
    const title = document.createElement("b");
    title.textContent = item.name;
    const sub = document.createElement("span");
    sub.textContent = `${item.threshold} 分`;
    btn.append(title, sub);
    btn.addEventListener("click", () => selectAffinityLevel(item.level));
    elements.affinityLevelList.append(btn);
  }
}

async function toggleAffinityEnabled(enabled) {
  const toggleBtn = document.getElementById("affinityToggleBtn");
  if (toggleBtn) toggleBtn.disabled = true;
  try {
    const response = await fetch("/api/affinity/enabled", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || `HTTP ${response.status}`);
    bondLevelShown = payload.level;
    renderAffinity(payload);
    showToast(enabled ? "已开启当前角色的亲近度系统。" : "已关闭当前角色的亲近度系统，完全按人设对话。", 3200);
  } catch (error) {
    showToast(`切换亲近度开关失败：${error.message}`);
  } finally {
    if (toggleBtn) toggleBtn.disabled = false;
  }
}

async function selectAffinityLevel(level) {
  if (
    state.affinity &&
    state.affinity.enabled !== false &&
    state.affinity.level === level &&
    state.affinity.personaLevel === level
  ) {
    return;
  }
  const buttons = elements.affinityLevelList
    ? [...elements.affinityLevelList.querySelectorAll("button")]
    : [];
  buttons.forEach((b) => { b.disabled = true; });
  try {
    const response = await fetch("/api/affinity/level", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ level }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.detail || `HTTP ${response.status}`);
    }
    bondLevelShown = payload.level;
    renderAffinity(payload);
    showToast(`亲近度已切换为「${payload.levelName}」，下一句立即生效。`, 3600);
  } catch (error) {
    showToast(`切换亲近度失败：${error.message}`);
  } finally {
    buttons.forEach((b) => { b.disabled = false; });
  }
}

async function refreshAffinity() {
  try {
    const response = await fetch("/api/affinity");
    if (response.ok) renderAffinity(await response.json());
  } catch {
    /* 好感度拿不到就先不动，不值得打扰用户 */
  }
}
