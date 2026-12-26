// Only a deliberate preview click contacts the configured API.
const traits = [...document.querySelectorAll("[data-trait]")];
const roleLabels = {
  background: "背景与性格", voice: "说话方式", bond: "关系与称呼",
  examples: "台词示例（学习口吻，不当作已发生的经历）", avoid: "避免的表达",
};
const studioPanels = [...document.querySelectorAll(".drawer-body > .block")];
const groups = ["角色设定", "API 模型", "设备与性能"];
const rolePanel = document.getElementById("characterEditor").closest(".block");
rolePanel.classList.add("role-panel");
let roleBaseline = "";
let auditionId = 0;
const drafts = new Map();
let rolePage = "人设";
const roleNav = document.getElementById("roleNav");

function showRolePage(name) {
  rolePage = name;
  const item = characterStore.items.find(c => c.id === editingCharacterId);
  const enabled = !!item && item.id === characterStore.activeId;
  const label = item ? item.name : "新建角色";
  const duplicate = item && characterStore.items.filter(c => c.name === label).length > 1;
  document.getElementById("roleOwner").textContent = label + (duplicate ? " · " + item.id.slice(-6) : "");
  for (const b of roleNav.children) b.setAttribute("aria-pressed", String(b.textContent === name));
  for (const el of rolePanel.querySelectorAll("#characterEditor,.studio-preview,.studio-save"))
    el.hidden = name !== "人设";
  rolePanel.querySelector(".role-content").hidden = name === "人设";
  for (const el of rolePanel.querySelectorAll("[data-role-section]"))
    el.hidden = !enabled || el.dataset.roleSection !== name;
  const gate = document.getElementById("roleGate");
  gate.hidden = enabled || name === "人设";
  gate.querySelector("p").textContent = item ? "启用这个角色后即可管理其" + name + "。" : "先保存人设并创建角色，再设置" + name + "。";
  const action = gate.querySelector("button");
  action.textContent = item ? "启用该角色" : "填写人设";
  action.onclick = () => item ? activateCharacter(item.id) : showRolePage("人设");
  if (name !== "音色" || !enabled) stopVoicePreview();
  if (enabled && state.config?.character?.id === item.id && name === "记忆") window.dispatchEvent(new Event("memory-open"));
  if (enabled && state.config?.character?.id === item.id && name === "音色") void loadVoices();
}
for (const name of ["人设", "音色", "记忆", "关系", "形象"]) {
  const b = document.createElement("button");
  b.type = "button";
  b.textContent = name;
  b.onclick = () => showRolePage(name);
  roleNav.append(b);
}

function showGroup(name) {
  stopVoicePreview();
  studioPanels.forEach((el, i) => { el.hidden = groups[i] !== name; });
  for (const button of document.querySelectorAll("#studioNav button")) {
    button.setAttribute("aria-pressed", String(button.textContent === name));
  }
  document.querySelector(".drawer-body").scrollTop = 0;
}

for (const name of groups) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = name;
  button.onclick = () => showGroup(name);
  document.getElementById("studioNav").append(button);
}
showGroup("角色设定");
document.querySelectorAll("[data-open-upload]").forEach(b => b.addEventListener("click", () => { showGroup("角色设定"); showRolePage("形象"); }));

function readRole() {
  const profile = { raw: elements.systemPromptInput.value.trim() };
  const parts = [profile.raw];
  for (const el of traits) {
    const key = el.dataset.trait;
    profile[key] = el.value.trim();
  }
  for (const [key, label] of Object.entries(roleLabels))
    if (profile[key]) parts.push("【" + label + "】\n" + profile[key]);
  const name = elements.characterNameInput.value.trim();
  if (!profile.raw && name && parts.length > 1) parts[0] = "你是" + name + "。";
  return { name, prompt: parts.join("\n\n").trim(), profile };
}

function refreshRole() {
  const role = readRole();
  document.getElementById("promptPreview").textContent = role.prompt || "请先填写人设";
  document.getElementById("auditionName").textContent = role.name || "新角色";
  elements.systemPromptCount.textContent = role.prompt.length + " / 16000";
  elements.saveSystemPrompt.disabled = role.prompt.length > 16000;
  auditionId++;
  document.getElementById("auditionReply").textContent = "试聊结果会显示在这里。";
}

function setRoleFields(item) {
  document.querySelector(".role-more").open = false;
  elements.characterNameInput.value = item?.name || "";
  elements.systemPromptInput.value = item?.profile?.raw ?? item?.prompt ?? "";
  for (const el of traits) el.value = item?.profile?.[el.dataset.trait] || "";
  refreshRole();
}

function loadRoleFields(item) {
  setRoleFields(item);
  roleBaseline = JSON.stringify(readRole());
  const draft = drafts.get(editingCharacterId);
  if (draft) setRoleFields(draft);
  const restore = document.getElementById("restoreRole");
  restore.disabled = !item?.previous;
  restore.onclick = () => {
    if (!canLeaveRole()) return;
    const prev = item.previous;
    setRoleFields({name: prev.label, prompt: prev.system_prompt, profile: prev.profile});
    elements.systemPromptStatus.textContent = "已载入上一版，保存后生效";
  };
}

function forgetRoleDraft() { drafts.delete(editingCharacterId); }
function canLeaveRole() {
  const value = JSON.stringify(readRole());
  return !roleBaseline || value === roleBaseline || value === JSON.stringify(drafts.get(editingCharacterId))
    || window.confirm("放弃尚未暂存的改动？");
}

elements.characterEditorTitle.closest(".character-editor").addEventListener("input", () => {
  refreshRole();
  elements.systemPromptStatus.textContent = "编辑中 · 未启用改动";
});
document.getElementById("roleDraft").onclick = () => {
  drafts.set(editingCharacterId, readRole());
  elements.systemPromptStatus.textContent = "已暂存 · 刷新后清除";
  showToast("草稿已暂存在本页，可切换角色。刷新页面后清除。");
};
document.getElementById("audition").onclick = async function () {
  const {prompt} = readRole();
  const line = document.getElementById("auditionLine").value.trim();
  if (prompt.length < 20 || prompt.length > 16000 || !line) return showToast("请填写 20 至 16000 字人设和试聊台词。");
  const id = ++auditionId;
  const reply = document.getElementById("auditionReply");
  this.disabled = true;
  reply.textContent = "等待 API 回复…";
  try {
    const r = await fetch("/api/role-preview", {method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({prompt, line})});
    const data = await r.json();
    if (id === auditionId) reply.textContent = r.ok ? data.reply : data.detail;
  } catch {
    if (id === auditionId) reply.textContent = "试聊服务暂时不可用。";
  } finally { this.disabled = false; }
};
