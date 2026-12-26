(() => {
  const get = (id) => document.getElementById(id);
  const summary = get('memorySummary');
  const date = (timestamp) => new Date(timestamp * 1000).toLocaleString('zh-CN');
  let generation = 0;
  let latest = 0;
  async function request(path, options) {
    const version = generation;
    const headers = {...options?.headers, 'X-Character-Id': characterStore.activeId};
    const response = await fetch('/api/memory' + path, {...options, headers});
    const result = await response.json();
    if (version !== generation) throw new Error("角色已更换");
    if (!response.ok) throw new Error(result.detail || '操作失败，请重试');
    return result;
  }
  const line = (text, className = 'block-note') => {
    const element = document.createElement('p');
    element.className = className;
    element.textContent = text;
    return element;
  };
  async function refresh() {
    const ticket = ++latest;
    const version = generation;
    try {
      const result = await request('');
      if (ticket !== latest) return;
      summary.textContent = `${result.stats.facts} 条事实 · ${result.stats.indexed}/${result.stats.total} 段历史可检索` +
        (result.message ? ` · ${result.message}` : '');
      get('memoryFacts').replaceChildren(...result.facts.map((fact) => {
        const row = document.createElement('div');
        row.className = 'memory-fact';
        row.append(
          line(`${fact.key}：${fact.value}`, 'memory-fact-value'),
          line(`${date(fact.updated)} · ${fact.manual ? '你已确认' : '来自你的原话'}`, 'memory-fact-meta'),
        );
        if (fact.quote) row.append(line(`来源：“${fact.quote}”`, 'memory-fact-source'));
        const edit = document.createElement('button');
        edit.type = 'button'; edit.className = 'quiet-button'; edit.textContent = '修改';
        edit.onclick = () => { get('memoryKey').value = fact.key; get('memoryKey').readOnly = true; get('memoryValue').value = fact.value; get('memoryValue').focus(); };
        const remove = document.createElement('button');
        remove.type = 'button'; remove.className = 'quiet-button'; remove.textContent = '移出记忆';
        remove.onclick = async () => {
          try { await request(`/facts/${fact.id}`, {method: 'DELETE'}); await refresh(); }
          catch (error) { if (version === generation) summary.textContent = error.message; }
        };
        const actions = document.createElement('div');
        actions.className = 'memory-fact-actions';
        actions.append(edit, remove);
        row.append(actions); return row;
      }));
    } catch (error) { if (version === generation) summary.textContent = error.message; }
  }
  function clear() { get('memoryForm').reset(); get('memoryKey').readOnly = false; }
  get('cancelMemoryEdit').onclick = clear;
  get('refreshMemory').onclick = refresh;
  get('settingsButton').addEventListener('click', refresh);
  window.addEventListener('memory-open', refresh);
  window.addEventListener('character-changed', () => {
    generation++;
    clear();
    get('memorySearchForm').reset();
    get('memoryResults').replaceChildren();
    get('memoryFacts').replaceChildren();
    summary.textContent = '正在读取记忆…';
    refresh();
  });
  get('memoryForm').onsubmit = async (event) => {
    event.preventDefault();
    const version = generation;
    try {
      await request('/facts', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({key: get('memoryKey').value, value: get('memoryValue').value})});
      clear(); await refresh();
    } catch (error) { if (version === generation) summary.textContent = error.message; }
  };
  get('memorySearchForm').onsubmit = async (event) => {
    event.preventDefault();
    const version = generation;
    const results = get('memoryResults'); results.replaceChildren(line('正在查找…'));
    try {
      const data = await request('/search?q=' + encodeURIComponent(get('memoryQuery').value));
      results.replaceChildren(...(data.results.length ? data.results.flatMap((r) => [
        line(date(r.created)), line('你：' + r.user), line('她：' + r.assistant),
      ]) : [line('没有找到足够相关的记录。')]));
    } catch (error) { if (version === generation) results.replaceChildren(line(error.message)); }
  };
  get('resetMemory').onclick = async () => {
    const version = generation;
    const button = get('resetMemory');
    if (!confirm('确定要清空当前角色的记忆吗？\n\n这会清空该角色的全部历史对话、长期记忆和好感度，其他角色不受影响，且不可恢复。')) return;
    button.disabled = true;
    summary.textContent = '正在清空当前角色记忆……';
    try {
      const response = await fetch('/api/reset', { method: 'POST', headers: {'X-Character-Id': characterStore.activeId} });
      const result = await response.json().catch(() => ({}));
      if (version !== generation) return;
      if (!response.ok) throw new Error(result.detail || '清空失败，请重试');
      clear();
      get('memorySearchForm').reset();
      get('memoryResults').replaceChildren();
      get('memoryFacts').replaceChildren();
      if (typeof clearBrowserConversationState === 'function') clearBrowserConversationState();
      if (result.affinity && typeof renderAffinity === 'function') {
        bondLevelShown = result.affinity.level;
        renderAffinity(result.affinity);
      } else if (typeof refreshAffinity === 'function') {
        void refreshAffinity();
      }
      await refresh();
      summary.textContent = '当前角色记忆已清空，历史对话、长期记忆与好感度已归零。';
      if (typeof showToast === 'function') showToast('已清空当前角色记忆。', 3200);
    } catch (error) {
      if (version === generation) summary.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
})();
