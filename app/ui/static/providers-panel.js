// ── 语言模型：多提供方（从 app.js 拆分）──────────────────────────────
// 参考 DSH 的做法：列出若干提供方，每个存自己的 Base URL / Key / 模型，
// 点一个就切过去。密钥只在本机保存，界面上永远只显示"已保存"。
const PROVIDER_PRESETS = [
  {
    id: "deepseek",
    label: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    models: [
      { id: "deepseek-flash",  name: "Flash（快）" },
      { id: "deepseek-v4-pro", name: "V4 Pro（强）" },
    ],
  },
  {
    id: "kimi",
    label: "Kimi",
    baseUrl: "https://api.moonshot.cn/v1",
    models: [
      { id: "kimi-k3",   name: "Kimi K3" },
      { id: "kimi-k2.5", name: "Kimi K2.5" },
    ],
  },
  {
    id: "glm",
    label: "智谱 GLM",
    baseUrl: "https://open.bigmodel.cn/api/paas/v4",
    models: [
      { id: "GLM-5.3-Flash", name: "GLM-5.3 Flash（快）" },
      { id: "glm-5.3",       name: "GLM-5.3（强）" },
    ],
  },
];

let editingProviderId = null;   // null = 新建
let editingIsCustom = false;

function loadLlmProvider(config) {
  const payload = config || {};
  state.llmProvider = {
    active: payload.active || "",
    providers: Array.isArray(payload.providers) ? payload.providers : [],
    presets: Array.isArray(payload.presets) ? payload.presets : [],
  };
  renderProviderList();
  elements.llmModelPresets.replaceChildren(
    ...state.llmProvider.presets.map((model) => {
      const option = document.createElement("option");
      option.value = model;
      return option;
    }),
  );
}

function renderProviderList() {
  const { providers = [], active } = state.llmProvider || {};
  elements.providerList.replaceChildren(
    ...providers.map((provider) => {
      const row = document.createElement("div");
      row.className = "provider-row" + (provider.id === active ? " active" : "");

      const name = document.createElement("span");
      name.className = "name";
      name.textContent = provider.label;
      row.append(name);

      if (provider.custom) {
        const tag = document.createElement("span");
        tag.className = "tag";
        tag.textContent = "自定义";
        row.append(tag);
      }

      const dot = document.createElement("span");
      dot.className = "dot" + (provider.hasApiKey ? " on" : "");
      dot.title = provider.hasApiKey ? "已填写密钥" : "还没有密钥";
      row.append(dot);

      const grow = document.createElement("span");
      grow.className = "grow";
      row.append(grow);

      if (provider.id !== active) {
        const use = document.createElement("button");
        use.type = "button";
        use.textContent = "启用";
        use.addEventListener("click", () => activateProvider(provider.id));
        row.append(use);
      }

      const edit = document.createElement("button");
      edit.type = "button";
      edit.textContent = "编辑";
      edit.addEventListener("click", () => openProviderEditor(provider, provider.custom));
      row.append(edit);

      if (providers.length > 1) {
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "remove";
        remove.textContent = "删除";
        remove.addEventListener("click", () => removeProvider(provider.id));
        row.append(remove);
      }

      return row;
    }),
  );

  const current = providers.find((item) => item.id === active);
  elements.llmProviderStatus.textContent = current
    ? (current.hasApiKey ? `${current.label} · ${current.model}` : `${current.label} · 等待密钥`)
    : "未配置";
}

/** 换提供方：自动填地址、刷新可选模型。自定义的则放开名称和地址让用户自己写。 */
function selectPreset(presetId, keepModel) {
  const preset = PROVIDER_PRESETS.find((item) => item.id === presetId);
  editingProviderId = presetId;
  editingIsCustom = !preset;

  elements.providerKindField.hidden = false;
  elements.providerKind.value = preset ? preset.id : "custom";
  elements.providerLabelField.hidden = Boolean(preset);

  if (preset) {
    elements.providerLabel.value = preset.label;
    elements.llmBaseUrl.value = preset.baseUrl;
    elements.llmBaseUrl.readOnly = true;
    elements.llmModelSelect.hidden = false;
    elements.llmModel.hidden = true;
    elements.llmModelSelect.replaceChildren(
      ...preset.models.map((model) => {
        const option = document.createElement("option");
        option.value = model.id;
        option.textContent = `${model.name} · ${model.id}`;
        return option;
      }),
    );
    if (keepModel && preset.models.some((m) => m.id === keepModel)) {
      elements.llmModelSelect.value = keepModel;
    }
  } else {
    elements.llmBaseUrl.readOnly = false;
    elements.llmModelSelect.hidden = true;
    elements.llmModel.hidden = false;
  }
}

function openProviderEditor(provider, custom) {
  const preset = provider && PROVIDER_PRESETS.find((item) => item.id === provider.id);

  if (!provider && !custom) {
    const used = new Set((state.llmProvider?.providers || []).map((item) => item.id));
    const next = PROVIDER_PRESETS.find((item) => !used.has(item.id)) || PROVIDER_PRESETS[0];
    selectPreset(next.id);
  } else if (preset) {
    selectPreset(preset.id, provider.model);
    elements.llmBaseUrl.value = provider.baseUrl || preset.baseUrl;
  } else {
    selectPreset("custom");
    editingProviderId = provider?.id || null;
    elements.providerLabel.value = provider?.label || "";
    elements.llmBaseUrl.value = provider?.baseUrl || "";
    elements.llmModel.value = provider?.model || "";
  }

  elements.llmApiKey.value = "";
  elements.llmApiKey.placeholder = provider?.hasApiKey ? "已保存，留空则保持不变" : "在这里填密钥";
  elements.clearLlmApiKey.disabled = !provider?.hasApiKey;
  elements.providerEditor.hidden = false;
  elements.llmApiKey.focus();
}

function closeProviderEditor() {
  elements.providerEditor.hidden = true;
  editingProviderId = null;
  editingIsCustom = false;
}

async function putProviders(body, successMessage) {
  const response = await fetch("/api/llm-provider", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.detail || `HTTP ${response.status}`);
  loadLlmProvider(payload.llmProvider);
  if (state.config) state.config.llmProvider = payload.llmProvider;
  await refreshStatus();
  if (successMessage) showToast(successMessage);
}

async function activateProvider(id) {
  try {
    await putProviders({ action: "activate", id }, "已切换，下一轮生效。");
  } catch (error) {
    showToast(`切换失败：${error.message}`);
  }
}

async function removeProvider(id) {
  try {
    await putProviders({ action: "remove", id }, "已删除。");
  } catch (error) {
    showToast(`删除失败：${error.message}`);
  }
}

async function saveLlmProvider() {
  const label = elements.providerLabel.value.trim();
  const baseUrl = elements.llmBaseUrl.value.trim();
  const model = elements.llmModelSelect.hidden
    ? elements.llmModel.value.trim()
    : elements.llmModelSelect.value;
  const apiKey = elements.llmApiKey.value.trim();

  if (editingIsCustom && !label) {
    showToast("自定义提供方需要一个名称。");
    elements.providerLabel.focus();
    return;
  }
  if (!baseUrl || !model) {
    showToast("Base URL 和模型都要填。");
    return;
  }
  const existing = (state.llmProvider?.providers || []).find((item) => item.id === editingProviderId);
  if (!apiKey && !existing?.hasApiKey) {
    showToast("请先填写 API Key。");
    elements.llmApiKey.focus();
    return;
  }

  elements.saveLlmProvider.disabled = true;
  elements.saveLlmProvider.textContent = "保存中";
  try {
    await putProviders(
      {
        action: "upsert",
        id: editingProviderId,
        label: label || undefined,
        baseUrl,
        model,
        apiKey: apiKey || undefined,
        custom: editingIsCustom,
        activate: true,
      },
      "已保存并启用，下一轮生效。",
    );
    closeProviderEditor();
  } catch (error) {
    showToast(`保存失败：${error.message}`);
  } finally {
    elements.saveLlmProvider.disabled = false;
    elements.saveLlmProvider.textContent = "保存并启用";
  }
}

async function clearLlmApiKey() {
  if (!editingProviderId) return;
  try {
    await putProviders({ action: "clear-key", id: editingProviderId }, "密钥已清除。");
    closeProviderEditor();
  } catch (error) {
    showToast(`清除失败：${error.message}`);
  }
}
