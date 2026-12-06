/* Мост между макетом Agora и реальным API стика.
   Макет остаётся визуальным слоем; здесь — данные, SSE и CRUD. */
(() => {
  'use strict';
  const A = window.AGORA, B = A && A.bridge;
  if (!B) { console.error('AGORA bridge is not available'); return; }

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const sleep = ms => new Promise(r => setTimeout(r, ms));

  async function api(path, opts = {}) {
    const init = { method: opts.method || 'GET', headers: {} };
    if (opts.json !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.json);
    }
    const res = await fetch(path, init);
    const text = await res.text();
    let data = null;
    if (text) { try { data = JSON.parse(text); } catch { data = text; } }
    if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
    return data;
  }

  let boot = null;
  let memoryItems = [];
  let stopRequested = false;
  let sendToken = 0;
  let providerDraft = null;

  const pad = n => String(n).padStart(2, '0');
  const hhmm = iso => {
    const d = iso ? new Date(iso) : new Date();
    return isNaN(d) ? '—' : pad(d.getHours()) + ':' + pad(d.getMinutes());
  };
  const hostOf = url => String(url || '').replace(/^https?:\/\//, '').replace(/\/$/, '');
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const short = (s, n = 70) => {
    s = String(s || '').replace(/\s+/g, ' ').trim();
    return s.length > n ? s.slice(0, n - 1) + '…' : s;
  };

  function mapProject(p) {
    return { id: p.id, name: p.name || 'без имени', folder: p.folder || '', full_access: !!p.full_access };
  }

  function mapChat(c) {
    return {
      id: c.id, project: c.project_id || c.project, title: c.title || 'новый диалог',
      preview: '', time: hhmm(c.updated_at || c.created_at), tokens: 0, messages: [],
      provider: c.provider || '', model: c.model || '', agent_id: c.agent_id || '',
      updated_at: c.updated_at || c.created_at || ''
    };
  }

  function mapProvider(p) {
    const models = Array.isArray(p.models) ? p.models.slice() : [];
    return {
      name: p.name, label: p.label || p.name, base: hostOf(p.base_url), base_url: p.base_url || '',
      models, picked: new Set(models), def: p.model_default || models[0] || '',
      total: models.length, status: p.has_key ? 'ok' : 'off',
      key: p.has_key ? 'ключ сохранён' : 'ключ не задан',
      synced: models.length ? 'из конфига' : 'не синхронизирован',
      syncing: false, custom: !!p.custom
    };
  }

  function mapAgent(a) {
    const main = !!a.is_main;
    return {
      id: a.id, name: a.name || 'агент', emoji: a.emoji || (main ? '✦' : '🤖'),
      main, provider: a.provider || A.cur.provider || '', model: a.model || A.cur.model || '',
      delegate: !!a.can_delegate, accepts: !!a.can_be_delegated,
      access: a.full_access === undefined ? true : !!a.full_access,
      prompt: a.system_prompt || '', temperature: a.temperature
    };
  }

  function applyBootstrap(data) {
    boot = data;
    const ver = $('#app-ver');
    if (ver && data.version) ver.textContent = 'v' + data.version;
    const projects = (data.projects || []).filter(p => !p.archived).map(mapProject);
    const chats = (data.chats || []).filter(c => !c.archived).map(mapChat);
    const providers = (data.providers || []).map(mapProvider);
    B.setProjects(projects);
    B.setChats(chats);
    B.setProviders(providers);
    B.setAccess(!!(projects[0] && projects[0].full_access));
    B.currentProject = chats[0] ? chats[0].project : (projects[0] ? projects[0].id : '');
    B.activeChat = chats[0] ? chats[0].id : '';
    settings = Object.assign({}, data.settings || {});
    if (settings.mascot === '0') {
      const m = document.getElementById('mascot'); if (m) m.style.display = 'none';
    }
    if (settings.sounds !== '1') { /* звук включается в настройках */ }
    try {
      renderSettings();
      loadPlugins();
    } catch (_) {}
  }

  async function ensureChat() {
    if (B.chats.length) return B.chats[0];
    if (!B.projects.length) throw new Error('в стике нет ни одного проекта');
    const row = await api('/api/chats', {
      method: 'POST',
      json: { project_id: B.projects[0].id, title: 'Новый чат' }
    });
    const c = mapChat(row);
    B.chats.unshift(c);
    B.activeChat = c.id;
    B.currentProject = c.project;
    return c;
  }

  async function loadAgents(projectId = B.currentProject, preferredId = '') {
    let rows = [];
    try {
      rows = await api('/api/agents?project=' + encodeURIComponent(projectId));
    } catch (err) {
      B.log('err', 'агенты · ' + short(err.message, 46));
    }
    if (!Array.isArray(rows) || !rows.length) {
      rows = [{ id: '', name: 'стик', emoji: '✦', is_main: 1, can_delegate: 1,
                can_be_delegated: 0, full_access: 1, provider: A.cur.provider, model: A.cur.model }];
    }
    const list = rows.map(mapAgent);
    B.setAgents(list);
    let idx = preferredId ? list.findIndex(a => a.id === preferredId) : -1;
    if (idx < 0) idx = list.findIndex(a => a.main);
    B.activeAgent = idx < 0 ? 0 : idx;
    const c = B.chats.find(x => x.id === B.activeChat);
    const a = list[B.activeAgent];
    if (c && c.provider) {
      A.cur.provider = c.provider;
      A.cur.model = c.model || a.model || '';
    } else {
      A.cur.provider = a.provider || A.cur.provider;
      A.cur.model = a.model || A.cur.model;
    }
    B.renderAgents();
    B.syncModelUI();
    B.syncStats();
  }

  async function loadMemories() {
    try {
      memoryItems = await api('/api/memory');
      if (!Array.isArray(memoryItems)) memoryItems = [];
      B.setMemories(memoryItems.map(m => m.text));
      B.renderMem();
      if (B.libTab === 'memory') B.renderLibrary();
    } catch (err) {
      B.log('err', 'память · ' + short(err.message, 40));
    }
  }

  function skillIcon(name) {
    const n = String(name || '').toLowerCase();
    if (n.includes('design') || n.includes('ui') || n.includes('visual')) return 'layers';
    if (n.includes('test') || n.includes('debug') || n.includes('review')) return 'target';
    if (n.includes('git') || n.includes('code') || n.includes('dev')) return 'pencil';
    if (n.includes('browser') || n.includes('web')) return 'compass';
    if (n.includes('write') || n.includes('doc') || n.includes('note')) return 'library';
    return 'spark';
  }

  async function loadSkills() {
    try {
      const rows = await api('/api/skills');
      const list = (rows || []).map(s => ({
        id: s.id, name: s.name || s.id, desc: short(s.description || 'без описания', 78),
        icon: skillIcon(s.name || s.id), on: true, uses: s.uses || 0
      }));
      B.setSkills(list);
      B.renderSkillPanel();
      if (B.libTab === 'skills') B.renderLibrary();
      const count = $('#skill-count');
      if (count) count.textContent = list.length + ' / ' + list.length;
    } catch (err) {
      B.log('err', 'скиллы · ' + short(err.message, 40));
    }
  }

  async function loadLogs() {
    try {
      const rows = await api('/api/logs?limit=6');
      const kinds = { error: 'err', warn: 'warn', warning: 'warn', info: 'info', debug: 'info' };
      B.setLogs((rows || []).slice().reverse().map(r => ({
        kind: kinds[r.level] || 'info',
        time: String(r.ts || '').slice(11, 16) || hhmm(),
        text: (r.event || '') + (r.payload ? ' · ' + short(r.payload, 54) : '')
      })));
      B.renderLogs();
    } catch (err) {
      B.log('err', 'логи · ' + short(err.message, 40));
    }
  }

  function attachmentView(a) {
    const isImg = a.kind === 'image' || String(a.mime || '').startsWith('image/');
    return {
      id: a.id, name: a.name || 'файл', image: isImg,
      url: '/api/attachment/' + encodeURIComponent(a.id) + '/raw'
    };
  }

  async function fetchChatData(id) {
    const [rows, ctx, atts] = await Promise.all([
      api('/api/chats/' + encodeURIComponent(id) + '/messages'),
      api('/api/chats/' + encodeURIComponent(id) + '/context').catch(() => null),
      api('/api/attachments?chat=' + encodeURIComponent(id)).catch(() => [])
    ]);
    const byMessage = {};
    (atts || []).forEach(a => {
      if (!byMessage[a.message_id]) byMessage[a.message_id] = [];
      byMessage[a.message_id].push(attachmentView(a));
    });
    const messages = [];
    const images = (atts || []).filter(a => a.kind === 'image' || String(a.mime || '').startsWith('image/'));
    (rows || []).forEach(m => {
      if (m.role === 'user') {
        messages.push({ k: 'user', t: m.content || '', attachments: byMessage[m.id] || [] });
      } else if (m.role === 'assistant' && String(m.content || '').trim()) {
        let text = String(m.content);
        text = text.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (all, alt, src) => {
          if (/^(\/api\/|https?:\/\/)/.test(src)) return all;
          const base = src.split('/').pop().toLowerCase();
          let hit = images.find(a => String(a.name || '').toLowerCase().includes(base));
          if (!hit) hit = images.filter(a => (a.message_id || 0) <= m.id).pop() || images[images.length - 1];
          return hit ? '![' + alt + '](/api/attachment/' + encodeURIComponent(hit.id) + '/raw)' : all;
        });
        messages.push({ k: 'agent', t: text, attachments: byMessage[m.id] || [] });
      }
    });
    const last = messages[messages.length - 1];
    return { messages, ctx: ctx || null, preview: last ? short(last.t || 'вложение', 64) : '' };
  }

  async function hydrateChat(id) {
    const c = B.chats.find(x => x.id === id);
    if (!c) return null;
    const data = await fetchChatData(id);
    c.messages = data.messages;
    c.ctx = data.ctx;
    c.tokens = data.ctx && data.ctx.used ? data.ctx.used : c.tokens;
    c.preview = data.preview;
    return c;
  }

  async function hydrateInBackground() {
    const list = B.chats.slice(0, 14);
    await Promise.all(list.map(async c => {
      if (c.messages && c.messages.length) return;
      try {
        const data = await fetchChatData(c.id);
        c.messages = data.messages;
        c.ctx = data.ctx;
        c.tokens = data.ctx && data.ctx.used ? data.ctx.used : c.tokens;
        c.preview = data.preview;
      } catch (_) { /* чат мог быть удалён */ }
    }));
    B.renderChatLibrary();
  }

  async function start() {
    try {
      const data = await api('/api/bootstrap');
      applyBootstrap(data);
      await ensureChat();
      const chat = B.chats.find(c => c.id === B.activeChat) || B.chats[0];
      await loadAgents(B.currentProject, chat ? chat.agent_id : '');
      await loadMemories();
      await loadSkills();
      await loadLogs();
      await hydrateChat(B.activeChat);
      B.renderAgents();
      B.renderProviderSheet();
      B.renderSkillPanel();
      B.renderMem();
      B.renderChat(B.activeChat);
      B.syncModelUI();
      B.syncStats();
      B.updateCrumb();
      B.log('info', 'подключено · ' + B.chats.length + ' диалогов · ' + B.providers.length + ' провайдеров');
      hydrateInBackground();
    } catch (err) {
      console.error(err);
      B.showToast('API: ' + short(err.message, 60));
      B.log('err', 'boot · ' + short(err.message, 54));
    }
  }

  async function pickChat(id) {
    if (!id) return;
    try {
      const c = B.chats.find(x => x.id === id);
      if (c) {
        await hydrateChat(id);
        await loadAgents(c.project, c.agent_id);
        B.renderChat(id);
        B.closeLibrary();
        $('#comp')?.focus();
      }
    } catch (err) {
      B.showToast('не удалось открыть диалог: ' + short(err.message, 45));
    }
  }

  async function createChat() {
    try {
      const project = B.libProject === 'all' || !B.libProject ? B.currentProject : B.libProject;
      const row = await api('/api/chats', {
        method: 'POST',
        json: { project_id: project, title: 'Новый чат', provider: A.cur.provider,
                model: A.cur.model,
                agent_id: (B.agents[B.activeAgent] || {}).id || '' }
      });
      const c = mapChat(row);
      B.chats.unshift(c);
      B.activeChat = c.id;
      B.currentProject = c.project;
      B.closeLibrary();
      await loadAgents(c.project, c.agent_id);
      B.renderChat(c.id);
      B.renderChatLibrary();
      B.log('info', 'новый диалог · ' + c.title);
      B.showToast('новый диалог');
      setTimeout(() => $('#comp')?.focus(), 80);
    } catch (err) {
      B.showToast('не удалось создать диалог: ' + short(err.message, 45));
    }
  }

  async function removeChat(id) {
    if (B.chats.length <= 1) { B.showToast('последний диалог удалять нельзя'); return; }
    try {
      await api('/api/chats/' + encodeURIComponent(id), { method: 'DELETE' });
      const i = B.chats.findIndex(c => c.id === id);
      if (i >= 0) B.chats.splice(i, 1);
      if (B.activeChat === id) {
        B.activeChat = B.chats[0].id;
        B.currentProject = B.chats[0].project;
        await hydrateChat(B.activeChat);
        await loadAgents(B.currentProject, B.chats[0].agent_id);
        B.renderChat(B.activeChat);
      }
      B.renderChatLibrary();
      B.log('warn', 'диалог удалён');
      B.showToast('диалог удалён');
    } catch (err) {
      B.showToast('не удалось удалить: ' + short(err.message, 45));
    }
  }

  async function saveMemory() {
    const input = $('#mem-input');
    const text = String(input?.value || '').trim();
    if (!text) return;
    try {
      await api('/api/memory', { method: 'POST', json: { text, kind: 'fact', scope: 'global' } });
      await loadMemories();
      input.value = '';
      const row = $('#mem-add'); if (row) row.hidden = true;
      B.showToast('запомнил');
      B.log('info', 'память · новый факт');
    } catch (err) {
      B.showToast('память: ' + short(err.message, 45));
    }
  }

  async function removeMemoryByText(text) {
    const item = memoryItems.find(m => m.text === text);
    if (!item) return;
    try {
      await api('/api/memory/' + encodeURIComponent(item.id), { method: 'DELETE' });
      await loadMemories();
      if (B.libTab === 'memory') B.renderLibrary();
      B.showToast('факт удалён');
      B.log('info', 'память · факт удалён');
    } catch (err) {
      B.showToast('память: ' + short(err.message, 45));
    }
  }

  async function saveAgent() {
    const name = String($('#sh-name')?.value || '').trim();
    if (!name) { B.showToast('дай агенту имя'); return; }
    if (B.agents.some((a, i) => i !== B.editing && a.name.toLowerCase() === name.toLowerCase())) {
      B.showToast('такое имя уже есть'); return;
    }
    const pair = String($('#sh-model')?.value || '').split('|');
    const provider = pair[0] || A.cur.provider;
    const model = pair[1] || A.cur.model;
    const payload = {
      name, emoji: String($('#sh-emoji')?.value || 'spark'),
      system_prompt: String($('#sh-prompt')?.value || '').trim(),
      provider, model,
      can_delegate: $('#sh-delegate')?.getAttribute('aria-pressed') === 'true',
      can_be_delegated: $('#sh-accepts')?.getAttribute('aria-pressed') === 'true',
      full_access: $('#sh-access')?.getAttribute('aria-pressed') === 'true'
    };
    try {
      let saved;
      if (B.editing >= 0) {
        const a = B.agents[B.editing];
        saved = await api('/api/agents/' + encodeURIComponent(a.id), { method: 'PATCH', json: payload });
      } else {
        saved = await api('/api/agents', {
          method: 'POST', json: Object.assign({ project_id: B.currentProject }, payload)
        });
      }
      B.closeEditor();
      await loadAgents(B.currentProject, (saved && saved.id) || '');
      B.log('info', 'агент · ' + name + ' · сохранён');
      B.showToast('агент сохранён');
    } catch (err) {
      B.showToast('агент: ' + short(err.message, 45));
    }
  }

  async function removeAgent() {
    if (B.editing < 0) return;
    const a = B.agents[B.editing];
    if (!a || a.main) return;
    try {
      await api('/api/agents/' + encodeURIComponent(a.id), { method: 'DELETE' });
      B.closeEditor();
      await loadAgents(B.currentProject);
      B.log('warn', 'агент · ' + a.name + ' · удалён');
      B.showToast('агент удалён');
    } catch (err) {
      B.showToast('агент: ' + short(err.message, 45));
    }
  }

  async function persistModel() {
    const c = B.chats.find(x => x.id === B.activeChat);
    if (!c) return;
    try {
      await api('/api/chats/' + encodeURIComponent(c.id), {
        method: 'PATCH', json: { provider: A.cur.provider, model: A.cur.model }
      });
      c.provider = A.cur.provider;
      c.model = A.cur.model;
    } catch (err) {
      B.log('err', 'модель · ' + short(err.message, 40));
    }
  }

  async function persistAgentChoice() {
    const c = B.chats.find(x => x.id === B.activeChat);
    const a = B.agents[B.activeAgent];
    if (!c || !a) return;
    try {
      await api('/api/chats/' + encodeURIComponent(c.id), {
        method: 'PATCH', json: { agent_id: a.id || '', provider: a.provider || A.cur.provider,
                                 model: a.model || A.cur.model }
      });
      c.agent_id = a.id || '';
    } catch (err) {
      B.log('err', 'агент чата · ' + short(err.message, 40));
    }
  }

  async function persistAccess() {
    const project = B.projects.find(p => p.id === B.currentProject);
    if (!project) return;
    const on = !!(A.state() && A.state().access);
    try {
      await api('/api/projects/' + encodeURIComponent(project.id), {
        method: 'PATCH', json: { full_access: on ? 1 : 0 }
      });
      project.full_access = on;
    } catch (err) {
      B.log('err', 'доступ · ' + short(err.message, 40));
    }
  }

  async function syncProvider(name) {
    const p = B.providers.find(x => x.name === name);
    if (!p || p.syncing) return;
    p.syncing = true; B.renderProviderSheet();
    try {
      const res = await api('/api/providers/models', { method: 'POST', json: { name } });
      const models = (res && res.models) || [];
      if (!models.length) throw new Error('список моделей пуст');
      p.models = models;
      p.picked = new Set(models);
      p.total = models.length;
      p.synced = 'только что';
      p.status = 'ok';
      await api('/api/providers/' + encodeURIComponent(name), {
        method: 'PATCH', json: { models }
      });
      B.showToast(p.label + ': модели обновлены');
      B.log('info', 'провайдер · ' + p.label + ' · ' + models.length + ' моделей');
    } catch (err) {
      B.showToast(p.label + ': ' + short(err.message, 42));
      B.log('warn', 'провайдер · ' + p.label + ' · ' + short(err.message, 40));
    } finally {
      p.syncing = false;
      B.renderProviderSheet();
    }
  }

  async function toggleProviderModel(provider, model) {
    const p = B.providers.find(x => x.name === provider);
    if (!p) return;
    if (p.picked.has(model)) {
      if (p.picked.size === 1) { B.showToast('нужна хотя бы одна модель'); return; }
      p.picked.delete(model);
    } else p.picked.add(model);
    B.renderProviderSheet();
    try {
      await api('/api/providers/' + encodeURIComponent(p.name), {
        method: 'PATCH', json: { models: [...p.picked] }
      });
      B.log('info', 'модели · ' + p.label + ' · ' + p.picked.size);
    } catch (err) {
      B.showToast('модели: ' + short(err.message, 45));
    }
  }

  /* ── лист редактирования провайдера ── */
  let provEditing = null;
  let peModels = [];
  let pePicked = new Set();
  let peDefault = '';

  function peStatus(text, kind) {
    const el = $('#pe-status'); if (!el) return;
    el.textContent = text || '';
    el.className = 'pe-status' + (kind ? ' ' + kind : '');
  }

  function renderPeModels() {
    const box = $('#pe-model-list'); if (!box) return;
    box.innerHTML = '';
    peModels.forEach(m => {
      const on = pePicked.has(m);
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'prov-pill';
      b.dataset.peModel = m;
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      const tick = document.createElement('span');
      tick.className = 'tick';
      if (on) tick.innerHTML = '<svg class="ico" aria-hidden="true"><use href="#i-check"/></svg>';
      b.appendChild(tick);
      b.appendChild(document.createTextNode(m));
      box.appendChild(b);
    });
    const sel = $('#pe-default'); if (!sel) return;
    const picked = [...pePicked];
    sel.innerHTML = '';
    picked.forEach(m => {
      const o = document.createElement('option');
      o.value = m; o.textContent = m;
      sel.appendChild(o);
    });
    if (!picked.length) {
      const o = document.createElement('option');
      o.value = ''; o.textContent = '— сначала отметь модели —';
      sel.appendChild(o);
    }
    sel.value = pePicked.has(peDefault) ? peDefault : (picked[0] || '');
    sel.disabled = !picked.length;
    const hint = $('#pe-models-hint');
    if (hint) hint.textContent = picked.length ? 'выбрано ' + picked.length : '';
  }

  function openProviderEdit(name) {
    A.closeProviders();
    provEditing = name || null;
    const p = name ? B.providers.find(x => x.name === name) : null;
    peModels = p ? p.models.slice() : [];
    pePicked = new Set(p ? p.picked : []);
    peDefault = p ? (p.def || p.models[0] || '') : '';
    const nameEl = $('#pe-name'), labelEl = $('#pe-label'), urlEl = $('#pe-url'), keyEl = $('#pe-key'), modeEl = $('#pe-mode');
    if (nameEl) { nameEl.value = p ? p.name : ''; nameEl.readOnly = !!p; }
    if (labelEl) labelEl.value = p ? p.label : '';
    if (urlEl) urlEl.value = p ? (p.base_url || '') : '';
    if (keyEl) { keyEl.value = ''; keyEl.placeholder = p ? p.key : 'api key'; keyEl.type = 'password'; }
    if (modeEl) modeEl.textContent = p ? 'изменение' : 'новый';
    const del = $('#pe-delete'); if (del) { del.hidden = !(p && p.custom); delete del.dataset.armed; del.textContent = 'удалить'; }
    const check = $('#pe-check'); if (check) check.hidden = !p;
    const save = $('#pe-save'); if (save) save.textContent = p ? 'сохранить' : 'создать';
    renderPeModels();
    peStatus('');
    $('#pe-sheet').classList.add('open');
    $('#pe-bg').classList.add('open');
    setTimeout(() => (p ? $('#pe-url') : $('#pe-name')).focus(), 90);
  }

  function closeProviderEdit() {
    $('#pe-sheet').classList.remove('open');
    $('#pe-bg').classList.remove('open');
    provEditing = null;
    A.openProviders();
  }

  async function peSync() {
    const base_url = $('#pe-url').value.trim();
    const api_key = $('#pe-key').value.trim();
    if (!/^https?:\/\//.test(base_url)) { peStatus('впиши base_url: http:// или https://', 'err'); return; }
    const btn = $('#pe-sync'); btn.disabled = true;
    peStatus('спрашиваю API, какие модели есть…');
    try {
      const payload = { base_url, api_key };
      if (provEditing) payload.name = provEditing;
      const r = await api('/api/providers/models', { method: 'POST', json: payload });
      const live = (r.models || []).map(m => String(m).trim()).filter(Boolean);
      if (!live.length) throw new Error('API не вернул ни одной модели');
      if (!pePicked.size) live.forEach(m => pePicked.add(m));
      peModels = [...new Set([...peModels, ...live])];
      renderPeModels();
      peStatus('API отдал ' + live.length + ' моделей · отметь нужные', 'ok');
    } catch (err) {
      peStatus(err.message, 'err');
    } finally {
      btn.disabled = false;
    }
  }

  async function peCheck() {
    if (!provEditing) return;
    const key = $('#pe-key').value.trim();
    const btn = $('#pe-check'); btn.disabled = true;
    peStatus('проверяю ключ…');
    try {
      const r = await api('/api/providers/' + encodeURIComponent(provEditing) + '/check', { method: 'POST', json: { api_key: key, save: !!key } });
      peStatus('ключ работает · моделей: ' + r.count + (r.saved ? ' · ключ сохранён' : ''), 'ok');
      if (r.saved) {
        const p = B.providers.find(x => x.name === provEditing);
        if (p) { p.status = 'ok'; p.key = 'ключ сохранён'; }
        $('#pe-key').value = '';
        $('#pe-key').placeholder = 'ключ сохранён';
        B.renderProviderSheet();
      }
    } catch (err) {
      peStatus(err.message, 'err');
    } finally {
      btn.disabled = false;
    }
  }

  async function peSave() {
    const name = $('#pe-name').value.trim();
    const label = $('#pe-label').value.trim();
    const base_url = $('#pe-url').value.trim();
    const api_key = $('#pe-key').value.trim();
    const picked = [...pePicked];
    const def = $('#pe-default').value;

    if (provEditing) {
      if (!picked.length) { peStatus('отметь хотя бы одну модель', 'err'); return; }
      const body = { label, base_url, model_default: def || picked[0], models: picked };
      if (api_key) body.api_key = api_key;
      peStatus('сохраняю…');
      try {
        await api('/api/providers/' + encodeURIComponent(provEditing), { method: 'PATCH', json: body });
        const p = B.providers.find(x => x.name === provEditing);
        if (p) {
          p.label = label || provEditing;
          p.base_url = base_url;
          p.base = hostOf(base_url);
          p.models = picked;
          p.picked = new Set(picked);
          p.total = picked.length;
          p.def = def || picked[0];
          p.synced = 'из конфига';
        }
        $('#pe-key').value = '';
        B.renderProviderSheet();
        closeProviderEdit();
        B.showToast((label || provEditing) + ' · сохранено');
        B.log('info', 'провайдер · ' + provEditing + ' · сохранён');
      } catch (err) { peStatus(err.message, 'err'); }
    } else {
      if (!/^[a-z0-9][a-z0-9_-]{0,40}$/.test(name)) { peStatus('имя: латиница, цифры, дефис или подчёркивание', 'err'); return; }
      if (!/^https?:\/\//.test(base_url)) { peStatus('base_url: http:// или https://', 'err'); return; }
      if (!picked.length) { peStatus('сначала «синхронизировать» и отметь модели', 'err'); return; }
      peStatus('добавляю…');
      try {
        const saved = await api('/api/providers', { method: 'POST', json: { name, label, base_url, api_key, model_default: def || picked[0], models: picked } });
        B.providers.push(mapProvider(saved));
        B.renderProviderSheet();
        B.syncStats();
        closeProviderEdit();
        B.showToast((label || name) + ' · добавлен');
        B.log('info', 'провайдер · ' + name + ' · добавлен');
      } catch (err) { peStatus(err.message, 'err'); }
    }
  }

  async function peDelete() {
    if (!provEditing) return;
    const p = B.providers.find(x => x.name === provEditing);
    if (!p || !p.custom) return;
    const btn = $('#pe-delete');
    if (btn.dataset.armed !== '1') {
      btn.dataset.armed = '1';
      btn.textContent = 'точно удалить?';
      setTimeout(() => { btn.dataset.armed = ''; btn.textContent = 'удалить'; }, 3000);
      return;
    }
    btn.disabled = true;
    try {
      await api('/api/providers/' + encodeURIComponent(provEditing), { method: 'DELETE' });
      const i = B.providers.findIndex(x => x.name === provEditing);
      if (i >= 0) B.providers.splice(i, 1);
      B.renderProviderSheet();
      B.syncStats();
      closeProviderEdit();
      B.showToast(p.label + ' · удалён');
      B.log('warn', 'провайдер · ' + provEditing + ' · удалён');
    } catch (err) {
      btn.disabled = false;
      peStatus(err.message, 'err');
    }
  }

  /* OCR: включён — картинки распознаются локально (Tesseract) и модель получает
     текст; выключен — изображение уходит в модель как image_url, если она умеет
     смотреть. Выбор запоминается между перезапусками. */
  const OCR_KEY = 'stick.ocr';
  let ocrOn = localStorage.getItem(OCR_KEY) !== '0';

  function renderOcr() {
    const btn = $('#ocr-btn');
    if (!btn) return;
    btn.classList.toggle('on', ocrOn);
    btn.setAttribute('aria-pressed', ocrOn ? 'true' : 'false');
    btn.title = ocrOn
      ? 'OCR включён: текст с картинок распознаётся локально. Выключите — и vision-модель посмотрит на фото сама.'
      : 'OCR выключен: картинка уходит модели напрямую, если она умеет смотреть. Текстовая модель получит OCR автоматически.';
  }

  function toggleOcr() {
    ocrOn = !ocrOn;
    localStorage.setItem(OCR_KEY, ocrOn ? '1' : '0');
    renderOcr();
    B.showToast(ocrOn ? 'OCR включён · текст локально' : 'OCR выключен · смотрит модель');
  }

  renderOcr();

  async function uploadFiles(files, chat) {
    const ids = [];
    for (const f of files) {
      if (!f.raw) continue;
      const q = new URLSearchParams({ name: f.name, chat: chat.id, ocr: ocrOn ? '1' : '0' });
      const res = await fetch('/api/upload?' + q.toString(), { method: 'POST', body: f.raw });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data || !data.ok) throw new Error((data && data.error) || 'не удалось загрузить ' + f.name);
      ids.push(data.id);
    }
    return ids;
  }

  function plural(n, one, few, many) {
    const a = Math.abs(n) % 100, b = a % 10;
    if (a > 10 && a < 20) return many;
    if (b === 1) return one;
    if (b >= 2 && b <= 4) return few;
    return many;
  }

  /* «память: N узлов» под ответом — видно, что граф реально ушёл в контекст.
     Клик по чипу — оценка «пригодилось?»; она уходит в /api/graph/feedback
     вместе с injection_id и закрывает петлю обучения графа. */
  function memChip(holder, p) {
    const old = holder.querySelector('.mem-chip');
    if (old) old.remove();
    const chip = document.createElement('div');
    chip.className = 'mem-chip';
    const n = p.nodes || 0;
    const txt = 'память · ' + n + ' ' + plural(n, 'узел', 'узла', 'узлов') +
      ' · ' + (p.tokens || 0) + ' ток' +
      (p.truncated ? ' · усечено' : '');
    chip.title = 'подграф памяти ушёл в контекст: ' + n + ' узлов, ' +
      (p.edges || 0) + ' связей, ~' + (p.tokens || 0) + ' токенов' +
      (p.dropped_low ? ', отсеяно слабых: ' + p.dropped_low : '') +
      (p.injection_id ? '. Клик — оценить, пригодилась ли память' : '');
    chip.textContent = txt;
    if (p.injection_id) {
      chip.classList.add('askable');
      chip.addEventListener('click', function (ev) {
        if (chip.dataset.done) return;
        ev.stopPropagation();
        chip.dataset.done = '1';
        chip.classList.add('ask');
        chip.textContent = '';
        const q = document.createElement('span');
        q.textContent = 'пригодилось?';
        const yes = document.createElement('button');
        yes.type = 'button'; yes.textContent = 'да';
        const no = document.createElement('button');
        no.type = 'button'; no.textContent = 'нет';
        chip.append(q, yes, no);
        const rate = function (good) {
          fetch('/api/graph/feedback', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ injection_id: p.injection_id,
                                   action: good ? 'useful' : 'useless' })
          }).catch(function () {});
          chip.classList.remove('ask');
          chip.classList.add(good ? 'good' : 'bad');
          chip.textContent = txt + ' · ' + (good ? 'полезно' : 'не помогло');
        };
        yes.addEventListener('click', function (e) { e.stopPropagation(); rate(true); });
        no.addEventListener('click', function (e) { e.stopPropagation(); rate(false); });
      });
    }
    holder.appendChild(chip);
  }

  function runRow(label) {
    const runs = document.createElement('div'); runs.className = 'subruns';
    const run = document.createElement('div'); run.className = 'run';
    const rd = document.createElement('span'); rd.className = 'rd';
    const lab = document.createElement('span'); lab.textContent = label;
    run.append(rd, lab); runs.appendChild(run);
    return { runs, run, lab };
  }

  function questionCard(parent, payload, finish) {
    const wrap = document.createElement('div');
    wrap.className = 'q-card';
    wrap.style.cssText = 'margin-top:10px;padding:12px;border:1px solid rgba(201,162,75,.28);border-radius:10px;background:rgba(201,162,75,.05)';
    if (payload.intro) {
      const intro = document.createElement('div');
      intro.textContent = payload.intro;
      intro.style.cssText = 'color:var(--dim);font-size:12px;margin-bottom:8px';
      wrap.appendChild(intro);
    }
    const inputs = {};
    (payload.questions || []).forEach((q, i) => {
      const id = q.id || 'q' + (i + 1);
      const label = document.createElement('label');
      label.style.cssText = 'display:block;margin:8px 0 4px;font:600 10px/1.3 var(--mono);color:var(--gold)';
      label.textContent = q.label || ('вопрос ' + (i + 1));
      wrap.appendChild(label);
      let input;
      if (Array.isArray(q.options) && q.options.length) {
        input = document.createElement('select');
        q.options.forEach(o => {
          const opt = document.createElement('option');
          opt.value = typeof o === 'string' ? o : (o.value || o.label || '');
          opt.textContent = typeof o === 'string' ? o : (o.label || o.value || '');
          input.appendChild(opt);
        });
      } else {
        input = document.createElement('input');
        input.type = q.kind === 'number' ? 'number' : 'text';
        input.placeholder = q.placeholder || 'ответ';
      }
      input.style.cssText = 'width:100%;box-sizing:border-box;background:rgba(10,12,10,.5);border:1px solid var(--line);border-radius:7px;color:var(--ivory);padding:8px 9px;font:400 12px/1.4 var(--sans);outline:none';
      inputs[id] = input;
      wrap.appendChild(input);
    });
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'pill'; btn.textContent = 'ответить';
    btn.style.cssText = 'margin-top:10px;height:30px;padding:0 13px';
    btn.addEventListener('click', async () => {
      const answers = {};
      Object.entries(inputs).forEach(([k, el]) => { answers[k] = el.value; });
      btn.disabled = true;
      try {
        await api('/api/chats/' + encodeURIComponent(B.activeChat) + '/answer', {
          method: 'POST', json: { request_id: payload.request_id, answers }
        });
        wrap.remove();
        finish();
      } catch (err) {
        btn.disabled = false;
        B.showToast('ответ: ' + short(err.message, 40));
      }
    });
    wrap.appendChild(btn);
    parent.appendChild(wrap);
    parent.scrollTop = parent.scrollHeight;
  }

  async function realSend() {
    if (B.busy) return stopGeneration();
    const comp = $('#comp');
    const text = String(comp?.value || '').trim();
    const files = B.selectedFiles.slice();
    if (!text && !files.length) return;

    const c = B.chats.find(x => x.id === B.activeChat) || await ensureChat();
    let ids = [];
    try {
      ids = await uploadFiles(files, c);
    } catch (err) {
      B.showToast('вложение: ' + short(err.message, 50));
      return;
    }
    const localAtts = ids.map((id, i) => {
      const f = files[i] || {};
      return { id, name: f.name || 'файл', image: !!f.image,
               url: '/api/attachment/' + encodeURIComponent(id) + '/raw' };
    });

    const token = ++sendToken;
    stopRequested = false;
    B.pushChatMessage({ k: 'user', t: text, attachments: localAtts });
    B.addMsg('user', text, 'вы', { attachments: localAtts });
    if (comp) {
      comp.value = '';
      comp.dispatchEvent(new Event('input', { bubbles: true })); // сбросить авто-высоту поля
    }
    B.clearAttachments();
    B.mascotMood('thinking');
    B.log('user', (text || 'вложение').replace(/\s+/g, ' ').slice(0, 54));
    B.setBusy(true);

    const a = B.agents[B.activeAgent] || {};
    const holder = B.addMsg('agent', '', a.name || 'стик');
    const txt = holder.querySelector('.txt');
    txt.textContent = '';
    const caret = document.createElement('span'); caret.className = 'caret'; txt.appendChild(caret);
    let full = '';
    let runs = null;
    let runLast = null;
    let errored = false;
    let finished = false;

    const finish = (stopped) => {
      if (finished) return;
      finished = true;
      if (caret) caret.remove();
      if (full.trim()) {
        txt.innerHTML = B.fmtText(full);
        B.pushChatMessage({ k: 'agent', t: full });
      } else if (errored) {
        txt.textContent = 'не удалось получить ответ';
      } else if (stopped) {
        txt.textContent = 'остановлено';
      }
      if (stopped) {
        const st = document.createElement('span'); st.className = 'stopped'; st.textContent = 'остановлено';
        holder.appendChild(st);
      }
      B.setBusy(false);
      B.mascotMood(errored ? 'idle' : 'happy', 1600);
      B.syncStats();
      const chatBox = $('#chat-body');
      if (chatBox) chatBox.scrollTop = chatBox.scrollHeight;
      if (full.trim()) B.log('agent', full.replace(/\s+/g, ' ').slice(0, 54));
      refreshChatHeads();
    };

    try {
      const res = await fetch('/api/chats/' + encodeURIComponent(c.id) + '/send', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, attachment_ids: ids, ocr: ocrOn })
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.error || ('HTTP ' + res.status));
      }
      if (!res.body) throw new Error('поток недоступен');
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      let eventName = 'message';
      let dataLines = [];

      const dispatch = (name, raw) => {
        if (!raw) return;
        let p = null;
        try { p = JSON.parse(raw); } catch (_) { return; }
        if (name === 'delta' && p.kind === 'text') {
          full += p.text || '';
          txt.textContent = full;
          const chatBox = $('#chat-body');
          if (chatBox) chatBox.scrollTop = chatBox.scrollHeight;
        } else if (name === 'tool_start') {
          if (!runs) {
            const made = runRow((p.name || 'инструмент') + ' · выполняется…');
            runs = made.runs; runLast = made;
            holder.appendChild(runs);
          } else {
            const made = runRow((p.name || 'инструмент') + ' · выполняется…');
            runs.appendChild(made.runs.firstChild);
            runLast = made;
          }
        } else if (name === 'tool_result') {
          if (runLast) {
            runLast.run.classList.add('done');
            runLast.lab.textContent = (p.name || 'инструмент') + ' · готово';
          }
          B.log('info', 'инструмент · ' + (p.name || '') + ' · ' + short(p.result || '', 38));
        } else if (name === 'vision') {
          if (p.fallback) B.showToast('модель не видит картинки · включил OCR');
          else if (p.memory) B.log('info', 'vision · ' + p.memory + ' из истории чата');
          else B.log('info', 'vision · ' + (p.images || 1) + ' изображение смотрит модель');
        } else if (name === 'graph' && (p.nodes || p.edges)) {
          memChip(holder, p);
          B.log('info', 'память · ' + (p.nodes || 0) + ' узлов · ' + (p.tokens || 0) + ' ток');
        } else if (name === 'context' && p.used) {
          c.ctx = p;
          c.tokens = p.used;
          B.syncStats();
        } else if (name === 'question') {
          questionCard(holder, p, () => {});
        } else if (name === 'error') {
          errored = true;
          const msg = String(p.message || 'ошибка агента');
          full += (full ? '\n\n' : '') + '⚠ ' + msg;
          txt.textContent = full;
          B.log('err', short(msg, 54));
        } else if (name === 'agent_offer' || name === 'skill_offer') {
          B.showToast((p.name || 'предложение') + ' · можно принять в классическом UI');
        } else if (name === 'repeat_hint') {
          B.log('warn', 'повтор · ' + short(p || '', 40));
        } else if (name === 'stopped') {
          if (!full && p.text) full = p.text;
          finish(true);
        } else if (name === 'done') {
          finish(false);
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, idx); buf = buf.slice(idx + 2);
          eventName = 'message'; dataLines = [];
          block.split('\n').forEach(line => {
            if (line.startsWith('event:')) eventName = line.slice(6).trim();
            else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
          });
          dispatch(eventName, dataLines.join('\n'));
        }
      }
      finish(!!stopRequested);
    } catch (err) {
      errored = true;
      const msg = short(err.message || String(err), 90);
      full += (full ? '\n\n' : '') + '⚠ ' + msg;
      txt.textContent = full;
      B.log('err', short(msg, 54));
      finish(false);
    } finally {
      if (token === sendToken) B.setBusy(false);
    }
  }

  async function stopGeneration() {
    stopRequested = true;
    try {
      await api('/api/chats/' + encodeURIComponent(B.activeChat) + '/stop', { method: 'POST', json: {} });
      B.showToast('останавливаю…');
    } catch (err) {
      B.showToast('стоп: ' + short(err.message, 40));
    }
  }

  async function refreshChatHeads() {
    try {
      const rows = await api('/api/chats');
      (rows || []).forEach(row => {
        const c = B.chats.find(x => x.id === row.id);
        if (!c) return;
        c.title = row.title || c.title;
        c.updated_at = row.updated_at;
        c.time = hhmm(row.updated_at);
        c.provider = row.provider || c.provider;
        c.model = row.model || c.model;
      });
      if ($('#library')?.classList.contains('open') && B.libTab === 'chats') B.renderChatLibrary();
    } catch (_) {}
  }

  let settings = {};
  let plugins = [];
  let gigaState = null;
  let gigaKeys = [];
  let pluginConfigOpen = '';

  function playTick() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      window.__agoraAudio = window.__agoraAudio || new Ctx();
      const ctx = window.__agoraAudio;
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.type = 'sine'; o.frequency.value = 880;
      g.gain.setValueAtTime(0.0001, ctx.currentTime);
      g.gain.exponentialRampToValueAtTime(0.04, ctx.currentTime + 0.01);
      g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.09);
      o.connect(g); g.connect(ctx.destination);
      o.start(); o.stop(ctx.currentTime + 0.1);
    } catch (_) {}
  }

  function pluginIcon() {
    return '<svg class="ico" aria-hidden="true"><use href="#i-plug"/></svg>';
  }

  async function saveSettings(patch) {
    Object.assign(settings, patch);
    try {
      await api('/api/settings', { method: 'POST', json: patch });
    } catch (err) {
      B.showToast('настройки: ' + short(err.message, 45));
    }
  }

  function openSettings(pane = 'view') {
    setSettingsPane(pane);
    renderSettings();
    $('#set-bg')?.classList.add('open');
    $('#settings-sheet')?.classList.add('open');
    document.documentElement.style.overflow = 'hidden';
    if (pane === 'plugins') loadPlugins();
    if (pane === 'giga') loadGiga();
    if (pane === 'update') loadUpdate();
    setTimeout(() => $('#settings-sheet .set-nav button.on')?.focus(), 80);
  }

  function closeSettings() {
    $('#set-bg')?.classList.remove('open');
    $('#settings-sheet')?.classList.remove('open');
    document.documentElement.style.overflow = '';
  }

  function setSettingsPane(pane) {
    $$('#set-nav button').forEach(b => b.classList.toggle('on', b.dataset.pane === pane));
    $$('#settings-sheet .set-pane').forEach(p => p.classList.toggle('on', p.dataset.pane === pane));
    if (pane === 'plugins') loadPlugins();
    if (pane === 'giga') loadGiga();
    if (pane === 'storage') renderStorage();
    if (pane === 'providers') renderProviderHint();
    if (pane === 'update') loadUpdate();
  }

  function renderSettings() {
    const main = B.agents.find(a => a.main) || B.agents[0] || {};
    const name = settings.agent_name || main.name || '';
    const nameInput = $('#ss-agent-name'); if (nameInput) nameInput.value = name;
    const dp = $('#ss-default-provider');
    let dpName = settings.default_provider || main.provider || (B.providers[0] && B.providers[0].name) || '';
    if (dp) {
      dp.innerHTML = '';
      B.providers.forEach(p => {
        const o = document.createElement('option');
        o.value = p.name; o.textContent = p.label || p.name;
        dp.appendChild(o);
      });
      dp.value = dpName;
    }
    renderDefaultModel(dpName);
    const lang = $('#ss-lang');
    if (lang) lang.value = settings.lang || 'ru';
    const subMode = $('#ss-sub-mode');
    if (subMode) subMode.value = settings.subagents_mode || 'main';
    const subLimit = $('#ss-sub-limit'); if (subLimit) subLimit.value = settings.subagents_limit || '4';
    const subTimeout = $('#ss-sub-timeout'); if (subTimeout) subTimeout.value = settings.subagents_timeout || '180';
    const subWrite = $('#ss-sub-write'); if (subWrite) subWrite.setAttribute('aria-pressed', settings.subagents_write === '1' ? 'true' : 'false');
    const attach = $('#ss-attach-any'); if (attach) attach.setAttribute('aria-pressed', settings.attach_allow_any === '0' ? 'false' : 'true');
    const vmem = $('#ss-vision-memory'); if (vmem) vmem.setAttribute('aria-pressed', settings.vision_memory === '0' ? 'false' : 'true');
    const sounds = $('#ss-sounds'); if (sounds) sounds.setAttribute('aria-pressed', settings.sounds === '1' ? 'true' : 'false');
    const auto = $('#ss-auto-proxy'); if (auto) auto.setAttribute('aria-pressed', settings.auto_proxy === '0' ? 'false' : 'true');
    ['anim', 'depth', 'snap'].forEach(k => {
      const a = $('#ss-' + k), b = $('#tg-' + k);
      if (a && b) a.setAttribute('aria-pressed', b.getAttribute('aria-pressed') || 'true');
    });
    const mascot = $('#ss-mascot');
    if (mascot) mascot.setAttribute('aria-pressed', settings.mascot === '0' ? 'false' : 'true');
    const ver = $('#set-ver'); if (ver) ver.textContent = 'v' + ((boot && boot.version) || '1.1');
    renderProviderHint();
    renderStorage();
    const count = $('#ss-plug-count');
    if (count) count.textContent = plugins.length ? plugins.length + ' / ' + plugins.filter(p => p.enabled).length : '—';
  }

  function renderProviderHint() {
    const hint = $('#ss-prov-hint');
    if (!hint) return;
    const models = B.providers.reduce((n, p) => n + ((p.picked && p.picked.size) || (p.models || []).length), 0);
    hint.textContent = B.providers.length + ' провайдеров · ' + models + ' моделей в выборе';
  }

  function renderDefaultModel(provName) {
    const dm = $('#ss-default-model'); if (!dm) return;
    dm.innerHTML = '';
    const p = B.providers.find(x => x.name === provName);
    const models = p ? [...(p.picked || p.models || [])] : [];
    const auto = document.createElement('option');
    auto.value = '';
    auto.textContent = (p && p.def && !models.includes(p.def)) ? ('авто · ' + p.def) : 'авто · модель провайдера';
    dm.appendChild(auto);
    models.forEach(m => {
      const o = document.createElement('option');
      o.value = m; o.textContent = m;
      dm.appendChild(o);
    });
    const cur = settings.default_model;
    dm.value = (cur && models.includes(cur)) ? cur : '';
  }

  function renderStorage() {
    const size = $('#ss-data-size');
    if (size) size.textContent = (boot.data_size || '—') + ' · data/';
  }

  async function loadPlugins() {
    try {
      plugins = await api('/api/plugins');
      if (!Array.isArray(plugins)) plugins = [];
      renderPlugins();
      const count = $('#ss-plug-count');
      if (count) count.textContent = plugins.length + ' / ' + plugins.filter(p => p.enabled).length;
    } catch (err) {
      const list = $('#ss-plugins');
      if (list) list.textContent = 'не удалось загрузить плагины: ' + short(err.message, 60);
      B.log('err', 'плагины · ' + short(err.message, 44));
    }
  }

  function renderPlugins() {
    const list = $('#ss-plugins');
    if (!list) return;
    list.innerHTML = '';
    if (!plugins.length) {
      const empty = document.createElement('div');
      empty.className = 'set-item';
      empty.textContent = 'плагинов нет — положи папку в plugins/';
      list.appendChild(empty);
      return;
    }
    plugins.forEach(p => {
      const row = document.createElement('div');
      row.className = 'set-item';
      row.dataset.plugin = p.name;
      row.innerHTML =
        pluginIcon() +
        '<div class="ib"><div class="nm">' + esc(p.name) + '<span class="ver">' + esc(p.version || '') + '</span></div>' +
        '<div class="ds">' + esc(p.description || p.dir || '') + '</div>' +
        (p.error ? '<div class="ds" style="color:#d99188">' + esc(p.error) + '</div>' : '') +
        '</div>' +
        '<button type="button" class="pill ghost mini" data-plugin-config="' + esc(p.name) + '">настроить</button>' +
        '<button type="button" class="toggle" data-plugin-toggle="' + esc(p.name) + '" aria-pressed="' + (p.enabled ? 'true' : 'false') + '" aria-label="Плагин ' + esc(p.name) + '"><i></i></button>';
      list.appendChild(row);
    });
  }

  async function togglePlugin(name, enabled) {
    try {
      const res = await api('/api/plugins/' + encodeURIComponent(name) + '/' + (enabled ? 'enable' : 'disable'), {
        method: 'POST', json: {}
      });
      if (res && res.ok === false) throw new Error(res.error || 'не удалось переключить');
      await loadPlugins();
      B.showToast(name + (enabled ? ' · включён' : ' · выключен'));
      B.log('info', 'плагин · ' + name + (enabled ? ' · on' : ' · off'));
    } catch (err) {
      B.showToast('плагин: ' + short(err.message, 45));
      await loadPlugins();
    }
  }

  async function openPluginConfig(name) {
    pluginConfigOpen = name;
    const list = $('#ss-plugins');
    if (!list) return;
    list.textContent = 'загружаю настройки…';
    try {
      const data = await api('/api/plugins/' + encodeURIComponent(name) + '/config');
      const cfg = data.config || {};
      const schema = data.schema || [];
      list.innerHTML = '';
      const card = document.createElement('div');
      card.className = 'set-card';
      card.dataset.pluginForm = name;
      schema.forEach(field => {
        const label = document.createElement('label');
        label.className = 'set-field';
        const title = document.createElement('span');
        title.textContent = field.label || field.key;
        label.appendChild(title);
        let input;
        if (field.type === 'select') {
          input = document.createElement('select');
          (field.options || []).forEach(o => {
            const opt = document.createElement('option');
            opt.value = o.value !== undefined ? o.value : o;
            opt.textContent = o.label !== undefined ? o.label : o;
            input.appendChild(opt);
          });
        } else if (field.type === 'bool' || field.type === 'flag') {
          input = document.createElement('select');
          [['1', 'да'], ['0', 'нет']].forEach(([v, l]) => {
            const opt = document.createElement('option'); opt.value = v; opt.textContent = l; input.appendChild(opt);
          });
        } else {
          input = document.createElement('input');
          input.type = field.type === 'secret' ? 'password' : field.type === 'number' ? 'number' : 'text';
          input.autocomplete = 'off';
        }
        input.dataset.cfgKey = field.key;
        const rawVal = cfg[field.key];
        if (input.tagName === 'SELECT' && (field.type === 'bool' || field.type === 'flag')) {
          const on = rawVal === true || rawVal === 1 || rawVal === '1' ||
                     rawVal === 'true' || rawVal === 'да' || rawVal === 'on';
          input.value = on ? '1' : '0';
        } else {
          input.value = rawVal !== undefined && rawVal !== null ? String(rawVal) : '';
        }
        input.style.width = '300px';
        label.appendChild(input);
        if (field.check && field.check.path) {
          const check = document.createElement('button');
          check.type = 'button'; check.className = 'pill ghost mini';
          check.textContent = field.check.label || 'проверить';
          check.dataset.pluginCheck = field.check.path || '';
          check.dataset.pluginCheckField = field.key;
          check.style.marginLeft = '6px';
          label.appendChild(check);
        }
        card.appendChild(label);
      });
      const actions = document.createElement('div');
      actions.className = 'set-actions';
      actions.style.padding = '12px 15px';
      actions.innerHTML = '<button type="button" class="pill gold" data-plugin-save>сохранить</button>' +
        '<button type="button" class="pill ghost" data-plugin-back>назад</button>' +
        '<span class="set-status" data-plugin-msg></span>';
      card.appendChild(actions);
      list.appendChild(card);
    } catch (err) {
      list.textContent = 'ошибка настроек: ' + short(err.message, 70);
    }
  }

  function configValues(card) {
    const out = {};
    $$('[data-cfg-key]', card).forEach(el => { out[el.dataset.cfgKey] = el.value; });
    return out;
  }

  async function savePluginConfig(card) {
    const name = card.dataset.pluginForm;
    try {
      const res = await api('/api/plugins/' + encodeURIComponent(name) + '/config', {
        method: 'POST', json: { config: configValues(card) }
      });
      if (res && res.ok === false) throw new Error(res.error || 'не сохранилось');
      B.showToast(name + ' · настройки сохранены');
      B.log('info', 'плагин · ' + name + ' · config');
      await loadPlugins();
    } catch (err) {
      const msg = card.querySelector('[data-plugin-msg]');
      if (msg) msg.textContent = short(err.message, 60);
      B.showToast('плагин: ' + short(err.message, 45));
    }
  }

  async function checkPluginField(btn, card) {
    const path = btn.dataset.pluginCheck;
    const key = btn.dataset.pluginCheckField;
    const input = $('[data-cfg-key="' + key + '"]', card);
    const msg = card.querySelector('[data-plugin-msg]');
    if (!path || !input) return;
    btn.disabled = true;
    if (msg) msg.textContent = 'проверяю…';
    try {
      const res = await api('/api/plugin/' + encodeURIComponent(card.dataset.pluginForm) + path, {
        method: 'POST', json: { value: input.value }
      });
      if (msg) msg.textContent = res && res.ok
        ? 'ок · ' + (res.username ? '@' + res.username : res.name || 'токен рабочий')
        : 'ошибка · ' + ((res && (res.error || res.detail)) || 'нет ответа');
    } catch (err) {
      if (msg) msg.textContent = 'ошибка · ' + short(err.message, 55);
    } finally {
      btn.disabled = false;
    }
  }

  async function loadGiga() {
    try {
      const data = await api('/api/gigachat/keys');
      gigaKeys = data.keys || [];
      gigaState = data.status || null;
      renderGiga();
    } catch (err) {
      B.log('err', 'gigachat · ' + short(err.message, 44));
      const state = $('#ss-giga-state');
      if (state) state.textContent = 'ошибка';
    }
  }

  function renderGiga() {
    const badge = $('#ss-giga-state');
    if (badge) badge.textContent = gigaState && gigaState.running ? 'работает' : 'остановлен';
    const list = $('#ss-giga-keys');
    if (list) {
      list.innerHTML = '';
      if (!gigaKeys.length) {
        const empty = document.createElement('div');
        empty.className = 'set-item';
        empty.textContent = 'ключей нет — добавь GigaChat key ниже';
        list.appendChild(empty);
      }
      gigaKeys.forEach(k => {
        const row = document.createElement('div');
        row.className = 'set-item';
        row.dataset.gkey = String(k.id);
        row.innerHTML = '<div class="ib"><div class="nm">' + esc(k.title || ('ключ ' + k.id)) +
          (k.active ? ' · активный' : '') + '</div><div class="ds">' + esc(k.scope_label || k.scope || '') +
          ' · ' + esc(k.hint || '') + (k.last_error ? ' · ' + esc(k.last_error) : '') +
          '</div><div class="keyline"><i class="' + (k.enabled ? 'on' : '') + '"></i>' +
          (k.enabled ? 'включён' : 'выключен') + (k.last_ok_at ? ' · ok ' + esc(k.last_ok_at) : '') + '</div></div>' +
          '<button type="button" class="pill ghost mini" data-gkey-use="' + k.id + '">использовать</button>' +
          '<button type="button" class="pill ghost mini" data-gkey-check="' + k.id + '">проверить</button>' +
          '<button type="button" class="pill ghost mini" data-gkey-toggle="' + k.id + '" data-on="' + (k.enabled ? '1' : '0') + '">' + (k.enabled ? 'выкл' : 'вкл') + '</button>' +
          '<button type="button" class="pill ghost mini" data-gkey-del="' + k.id + '">удалить</button>';
        list.appendChild(row);
      });
    }
    const auto = $('#ss-auto-proxy');
    if (auto) auto.setAttribute('aria-pressed', settings.auto_proxy === '0' ? 'false' : 'true');
  }

  async function gigaAction(path, body) {
    try {
      const res = await api(path, { method: 'POST', json: body || {} });
      if (res && res.ok === false) throw new Error(res.error || 'не получилось');
      await loadGiga();
      B.log('info', 'gigachat · ' + path.split('/').slice(-2).join('/'));
      return res;
    } catch (err) {
      B.showToast('gigachat: ' + short(err.message, 50));
      throw err;
    }
  }

  async function addGigaKey() {
    const title = String($('#ss-giga-title')?.value || '').trim();
    const key = String($('#ss-giga-key')?.value || '').trim();
    const scope = String($('#ss-giga-scope')?.value || 'GIGACHAT_API_PERS');
    const msg = $('#ss-giga-msg');
    if (!key) { if (msg) msg.textContent = 'вставь ключ'; return; }
    const btn = $('#ss-giga-add'); if (btn) btn.disabled = true;
    if (msg) msg.textContent = 'проверяю ключ…';
    try {
      const res = await gigaAction('/api/gigachat/keys', { title, key, scope });
      if (res && res.ok === false) throw new Error(res.error || 'ключ не принят');
      if (msg) msg.textContent = 'ключ добавлен и проверен';
      $('#ss-giga-key').value = '';
      $('#ss-giga-title').value = '';
      B.showToast('GigaChat · ключ добавлен');
    } catch (err) {
      if (msg) msg.textContent = short(err.message, 70);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function isTextInput(el) {
    return el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable);
  }

  function bind() {
    document.addEventListener('keydown', e => {
      if (e.key !== 'Escape') return;
      if ($('#settings-sheet')?.classList.contains('open')) {
        e.preventDefault(); e.stopImmediatePropagation();
        closeSettings();
      }
    }, true);

    document.addEventListener('change', e => {
      const t = e.target;
      if (t.id === 'ss-agent-name') {
        const name = String(t.value || '').trim() || 'Стик';
        saveSettings({ agent_name: name });
        const main = B.agents.find(a => a.main) || B.agents[0];
        if (main) {
          api('/api/agents/' + encodeURIComponent(main.id), { method: 'PATCH', json: { name } })
            .then(() => { main.name = name; A.setAgents(B.agents); })
            .catch(() => {});
        }
        B.showToast('имя агента · ' + name);
        return;
      }
      if (t.id === 'ss-default-provider') {
        saveSettings({ default_provider: t.value, default_model: '' });
        renderDefaultModel(t.value);
        B.showToast('провайдер по умолчанию · ' + t.value);
        return;
      }
      if (t.id === 'ss-default-model') { saveSettings({ default_model: t.value }); B.showToast(t.value ? 'модель по умолчанию · ' + t.value : 'модель по умолчанию · авто'); return; }
      if (t.id === 'ss-lang') { saveSettings({ lang: t.value }); B.showToast('язык · ' + (t.value === 'ru' ? 'русский' : 'английский')); return; }
      if (t.id === 'ss-sub-mode') { saveSettings({ subagents_mode: t.value }); return; }
      if (t.id === 'ss-sub-limit') { saveSettings({ subagents_limit: String(t.value || '4') }); return; }
      if (t.id === 'ss-sub-timeout') { saveSettings({ subagents_timeout: String(t.value || '180') }); return; }
    }, true);

    document.addEventListener('click', e => {
      const t = e.target;

      if (t.closest('#agent-pop-list .arow') || (t.closest('#agents-list .agent-row') && !t.closest('.edit'))) {
        setTimeout(persistAgentChoice, 0);
        return;
      }

      if (t.closest('#settings-open')) {
        e.preventDefault(); e.stopImmediatePropagation();
        openSettings('view');
        return;
      }
      if (t.closest('#set-close')) {
        e.preventDefault(); e.stopImmediatePropagation();
        closeSettings();
        return;
      }
      if (t.closest('#set-bg')) {
        e.preventDefault(); e.stopImmediatePropagation();
        closeSettings();
        return;
      }
      const navBtn = t.closest('#set-nav button');
      if (navBtn) {
        e.preventDefault(); e.stopImmediatePropagation();
        setSettingsPane(navBtn.dataset.pane);
        return;
      }
      if (t.closest('#ss-open-providers') || t.closest('#ss-add-provider')) {
        e.preventDefault(); e.stopImmediatePropagation();
        closeSettings();
        A.openProviders();
        return;
      }
      if (t.closest('#ss-open-data')) {
        e.preventDefault(); e.stopImmediatePropagation();
        api('/api/open-data', { method: 'POST', json: {} }).catch(() => B.showToast('data: ' + (boot.root || '') + '/data'));
        return;
      }
      if (t.closest('#ss-shutdown')) {
        e.preventDefault(); e.stopImmediatePropagation();
        if (!confirm('Остановить стик?')) return;
        api('/api/shutdown', { method: 'POST', json: {} }).catch(() => {});
        B.showToast('стик остановлен');
        return;
      }

      const pt = t.closest('[data-plugin-toggle]');
      if (pt) {
        e.preventDefault(); e.stopImmediatePropagation();
        togglePlugin(pt.dataset.pluginToggle, pt.getAttribute('aria-pressed') !== 'true');
        return;
      }
      const pc = t.closest('[data-plugin-config]');
      if (pc) {
        e.preventDefault(); e.stopImmediatePropagation();
        openPluginConfig(pc.dataset.pluginConfig);
        return;
      }
      if (t.closest('[data-plugin-back]')) {
        e.preventDefault(); e.stopImmediatePropagation();
        loadPlugins();
        return;
      }
      if (t.closest('[data-plugin-save]')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const card = t.closest('[data-plugin-form]');
        if (card) savePluginConfig(card);
        return;
      }
      const check = t.closest('[data-plugin-check]');
      if (check) {
        e.preventDefault(); e.stopImmediatePropagation();
        const card = t.closest('[data-plugin-form]');
        if (card) checkPluginField(check, card);
        return;
      }

      if (t.closest('#ss-anim')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const b = $('#tg-anim'); if (b) b.click();
        const a = $('#ss-anim'); if (a && b) a.setAttribute('aria-pressed', b.getAttribute('aria-pressed'));
        return;
      }
      if (t.closest('#ss-depth')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const b = $('#tg-depth'); if (b) b.click();
        const a = $('#ss-depth'); if (a && b) a.setAttribute('aria-pressed', b.getAttribute('aria-pressed'));
        return;
      }
      if (t.closest('#ss-snap')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const b = $('#tg-snap'); if (b) b.click();
        const a = $('#ss-snap'); if (a && b) a.setAttribute('aria-pressed', b.getAttribute('aria-pressed'));
        return;
      }
      if (t.closest('#ss-mascot')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const btn = $('#ss-mascot');
        const on = btn.getAttribute('aria-pressed') !== 'true';
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        const m = $('#mascot'); if (m) m.style.display = on ? '' : 'none';
        saveSettings({ mascot: on ? '1' : '0' });
        return;
      }
      if (t.closest('#ss-sounds')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const btn = $('#ss-sounds');
        const on = btn.getAttribute('aria-pressed') !== 'true';
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        saveSettings({ sounds: on ? '1' : '0' });
        if (on) playTick();
        return;
      }
      if (t.closest('#ss-sub-write')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const btn = $('#ss-sub-write');
        const on = btn.getAttribute('aria-pressed') !== 'true';
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        saveSettings({ subagents_write: on ? '1' : '0' });
        return;
      }
      if (t.closest('#ss-attach-any')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const btn = $('#ss-attach-any');
        const on = btn.getAttribute('aria-pressed') !== 'true';
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        saveSettings({ attach_allow_any: on ? '1' : '0' });
        return;
      }
      if (t.closest('#ss-vision-memory')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const btn = $('#ss-vision-memory');
        const on = btn.getAttribute('aria-pressed') !== 'true';
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        saveSettings({ vision_memory: on ? '1' : '0' });
        B.showToast(on ? 'картинки из истории прикладываются' : 'картинки из истории не прикладываются');
        return;
      }
      if (t.closest('#ss-auto-proxy')) {
        e.preventDefault(); e.stopImmediatePropagation();
        const btn = $('#ss-auto-proxy');
        const on = btn.getAttribute('aria-pressed') !== 'true';
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        saveSettings({ auto_proxy: on ? '1' : '0' });
        return;
      }
      if (t.closest('#ss-giga-refresh')) {
        e.preventDefault(); e.stopImmediatePropagation();
        loadGiga(); B.showToast('GigaChat · обновлено');
        return;
      }
      if (t.closest('#ss-giga-start')) {
        e.preventDefault(); e.stopImmediatePropagation();
        gigaAction('/api/gigachat/start', {}).then(() => B.showToast('GigaChat · прокси запущен')).catch(() => {});
        return;
      }
      if (t.closest('#ss-giga-stop')) {
        e.preventDefault(); e.stopImmediatePropagation();
        gigaAction('/api/gigachat/stop', {}).then(() => B.showToast('GigaChat · прокси остановлен')).catch(() => {});
        return;
      }
      if (t.closest('#ss-giga-add')) {
        e.preventDefault(); e.stopImmediatePropagation();
        addGigaKey();
        return;
      }
      const use = t.closest('[data-gkey-use]');
      if (use) {
        e.preventDefault(); e.stopImmediatePropagation();
        gigaAction('/api/gigachat/keys/' + use.dataset.gkeyUse + '/use', {}).catch(() => {});
        return;
      }
      const chk = t.closest('[data-gkey-check]');
      if (chk) {
        e.preventDefault(); e.stopImmediatePropagation();
        gigaAction('/api/gigachat/keys/' + chk.dataset.gkeyCheck + '/check', {}).catch(() => {});
        return;
      }
      const tg = t.closest('[data-gkey-toggle]');
      if (tg) {
        e.preventDefault(); e.stopImmediatePropagation();
        gigaAction('/api/gigachat/keys/' + tg.dataset.gkeyToggle + '/toggle', { enabled: tg.dataset.on !== '1' }).catch(() => {});
        return;
      }
      const del = t.closest('[data-gkey-del]');
      if (del) {
        if (del.dataset.armed !== '1') { del.dataset.armed = '1'; del.textContent = 'точно?'; setTimeout(() => { del.dataset.armed = ''; del.textContent = 'удалить'; }, 3000); return; }
        e.preventDefault(); e.stopImmediatePropagation();
        gigaAction('/api/gigachat/keys/' + del.dataset.gkeyDel + '/delete', {}).catch(() => {});
        return;
      }

      if (t.closest('#ocr-btn')) {
        e.preventDefault(); e.stopImmediatePropagation();
        toggleOcr();
        return;
      }

      if (t.closest('#send')) {
        e.preventDefault(); e.stopImmediatePropagation();
        realSend();
        return;
      }

      if (t.closest('#sh-save')) {
        e.preventDefault(); e.stopImmediatePropagation();
        saveAgent();
        return;
      }

      if (t.closest('#sh-delete')) {
        const btn = t.closest('#sh-delete');
        if (btn.dataset.armed === '1') {
          e.preventDefault(); e.stopImmediatePropagation();
          removeAgent();
        }
        return;
      }

      if (t.closest('#mem-save')) {
        e.preventDefault(); e.stopImmediatePropagation();
        saveMemory();
        return;
      }

      const memDel = t.closest('#mem-list .mem-del');
      if (memDel) {
        e.preventDefault(); e.stopImmediatePropagation();
        const text = memDel.closest('.mem-line')?.querySelector('.mt')?.textContent || '';
        removeMemoryByText(text);
        return;
      }

      if (t.closest('#lib-new')) {
        e.preventDefault(); e.stopImmediatePropagation();
        createChat();
        return;
      }

      const libDel = t.closest('#lib-list .lib-act.danger');
      if (libDel) {
        if (B.libTab === 'chats') {
          if (libDel.dataset.armed === '1') {
            e.preventDefault(); e.stopImmediatePropagation();
            removeChat(libDel.closest('.lib-row')?.dataset.id || '');
          }
          return;
        }
        if (B.libTab === 'memory') {
          e.preventDefault(); e.stopImmediatePropagation();
          const text = libDel.closest('.lib-row')?.querySelector('.t')?.textContent || '';
          removeMemoryByText(text);
          return;
        }
      }

      const chatRow = t.closest('#lib-list .lib-row');
      if (chatRow && B.libTab === 'chats' && chatRow.dataset.id && !t.closest('.lib-act')) {
        e.preventDefault(); e.stopImmediatePropagation();
        pickChat(chatRow.dataset.id);
        return;
      }

      const sync = t.closest('#prov-list [data-sync]');
      if (sync) {
        e.preventDefault(); e.stopImmediatePropagation();
        syncProvider(sync.dataset.sync);
        return;
      }

      const pill = t.closest('#prov-list [data-p][data-m]');
      if (pill) {
        e.preventDefault(); e.stopImmediatePropagation();
        toggleProviderModel(pill.dataset.p, pill.dataset.m);
        return;
      }

      if (t.closest('#prov-add')) {
        e.preventDefault(); e.stopImmediatePropagation();
        openProviderEdit(null);
        return;
      }

      const edit = t.closest('#prov-list [data-prov-edit]');
      if (edit) {
        e.preventDefault(); e.stopImmediatePropagation();
        openProviderEdit(edit.dataset.provEdit);
        return;
      }

      const peModel = t.closest('#pe-model-list [data-pe-model]');
      if (peModel) {
        e.preventDefault(); e.stopImmediatePropagation();
        const m = peModel.dataset.peModel;
        if (pePicked.has(m)) pePicked.delete(m); else pePicked.add(m);
        renderPeModels();
        return;
      }

      if (t.closest('#pe-sync')) { e.preventDefault(); e.stopImmediatePropagation(); peSync(); return; }
      if (t.closest('#pe-check')) { e.preventDefault(); e.stopImmediatePropagation(); peCheck(); return; }
      if (t.closest('#pe-save')) { e.preventDefault(); e.stopImmediatePropagation(); peSave(); return; }
      if (t.closest('#pe-delete')) { e.preventDefault(); e.stopImmediatePropagation(); peDelete(); return; }
      if (t.closest('#pe-cancel') || t.closest('#pe-close') || t.closest('#pe-bg')) {
        e.preventDefault(); e.stopImmediatePropagation();
        closeProviderEdit();
        return;
      }
    }, true);

    $('#comp')?.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault(); e.stopImmediatePropagation();
        realSend();
      }
    }, true);

    document.addEventListener('click', e => {
      if (e.target.closest('#mp-list .mrow')) setTimeout(persistModel, 0);
      else if (e.target.closest('#access')) setTimeout(persistAccess, 0);
      else if (e.target.closest('#tg-proxy')) {
        const on = $('#tg-proxy').getAttribute('aria-pressed') === 'true';
        api('/api/settings', { method: 'PATCH', json: { auto_proxy: on ? '1' : '0' } })
          .catch(err => B.log('warn', 'прокси · ' + short(err.message, 36)));
      }
    }, false);

    document.addEventListener('keydown', e => {
      if (e.key === 'Escape') {
        stopRequested = false;
        if ($('#pe-sheet').classList.contains('open')) closeProviderEdit();
      }
    });
  }

  /* ── обновление из github ── */
  let updState = null;

  function updPaint(data) {
    if (!data) return;
    const badge = $('#ss-upd-badge'), cur = $('#ss-upd-current');
    const lat = $('#ss-upd-latest'), apply = $('#ss-upd-apply'), notes = $('#ss-upd-notes');
    if (badge) badge.textContent = data.current || '—';
    if (cur) cur.textContent = 'версия ' + (data.current || '?') + (data.repo ? ' · ' + data.repo : '');
    if (!data.latest) return;
    const cmp = (a, b) => {
      const n = s => (String(s).match(/\d+/g) || []).map(Number);
      const x = n(a), y = n(b);
      for (let i = 0; i < Math.max(x.length, y.length); i++) {
        const d = (x[i] || 0) - (y[i] || 0);
        if (d) return d;
      }
      return 0;
    };
    if (lat) lat.textContent = data.has_update
      ? data.latest + ' — есть обновление'
      : (cmp(data.current, data.latest) > 0 ? data.latest + ' — github отстаёт' : data.latest + ' — актуальная версия');
    if (apply) {
      apply.disabled = !data.has_update;
      apply.textContent = data.has_update ? 'обновить' : 'обновлено';
    }
    if (notes) {
      let text = (data.notes || '').trim();
      if (text.length > 900) text = text.slice(0, 900).replace(/\s+\S*$/, '') + '…';
      notes.hidden = !text;
      notes.textContent = text;
    }
  }

  async function loadUpdate() {
    try {
      const data = await api('/api/update');
      updState = updState || data;
      updPaint({ ...data, latest: (updState && updState.latest) || '', has_update: !!(updState && updState.has_update), notes: (updState && updState.notes) || '' });
    } catch (err) {
      B.showToast('обновление: ' + short(err.message, 50));
    }
  }

  async function checkUpdate() {
    const btn = $('#ss-upd-check');
    if (btn) { btn.disabled = true; btn.textContent = 'проверяю…'; }
    try {
      const data = await api('/api/update/check', { method: 'POST', json: {} });
      updState = data;
      updPaint(data);
      B.showToast(data.has_update ? 'доступно ' + data.latest : 'обновлений нет');
    } catch (err) {
      const lat = $('#ss-upd-latest');
      if (lat) lat.textContent = 'проверить не вышло';
      B.showToast('github: ' + short(err.message, 60));
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'проверить'; }
    }
  }

  async function waitRestart(expected) {
    const lat = $('#ss-upd-latest');
    if (lat) lat.textContent = 'перезапускаюсь…';
    for (let i = 0; i < 90; i++) {
      await sleep(1000);
      try {
        const res = await fetch('/api/ping', { cache: 'no-store' });
        if (!res.ok) continue;
        const ping = await res.json();
        if (!expected || ping.version === expected) { location.reload(); return; }
      } catch (_) { /* сервер ещё лежит — ждём дальше */ }
    }
    B.showToast('перезапуск затянулся — обнови страницу');
  }

  async function applyUpdate() {
    if (!updState || !updState.has_update) return;
    if (!window.confirm('Обновить стик до ' + updState.latest + '? Приложение перезапустится.')) return;
    const btn = $('#ss-upd-apply');
    if (btn) { btn.disabled = true; btn.textContent = 'ставлю…'; }
    try {
      const res = await api('/api/update/apply', { method: 'POST', json: { tag: updState.tag } });
      if (!res.updated) { B.showToast(res.reason || 'уже актуально'); if (btn) { btn.disabled = false; btn.textContent = 'обновить'; } return; }
      B.showToast('обновлено до ' + (res.to || res.tag) + ' · перезапуск');
      await waitRestart(res.to || '');
    } catch (err) {
      B.showToast('обновление: ' + short(err.message, 60));
      if (btn) { btn.disabled = false; btn.textContent = 'обновить'; }
    }
  }

  function bindUpdate() {
    const on = (sel, fn) => { const n = $(sel); if (n) n.addEventListener('click', fn); };
    on('#ss-upd-check', checkUpdate);
    on('#ss-upd-apply', applyUpdate);
  }

  bindUpdate();

  bind();
  start();
})();

/* ===== wiring: endpoints that had no UI surface ===== */
(function(){
  function whenReady(fn){
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn);
    else fn();
  }
  function el(id){ return document.getElementById(id); }
  function toast(m){ if (window.B && B.showToast) B.showToast(m); else if (window.showToast) showToast(m); }

  /* generic text overlay (giga log / skill file / drafts) */
  window.openTextView = function openTextView(title, text){
    const scrim = document.createElement('div'); scrim.className = 'logview-scrim';
    const box = document.createElement('div'); box.className = 'logview';
    const head = document.createElement('div'); head.className = 'lv-top';
    const h = document.createElement('div'); h.className = 'lv-title'; h.textContent = title || 'просмотр';
    const tally = document.createElement('div'); tally.className = 'lv-count';
    const lines = (text||'').split('\n');
    tally.textContent = lines.length + ' строк';
    const close = document.createElement('button'); close.className = 'lv-close'; close.textContent = 'закрыть';
    head.appendChild(h); head.appendChild(tally);
    const wrap = document.createElement('div'); wrap.className = 'lv-wrap';
    const body = document.createElement('div'); body.className = 'lv-body';
    body.style.whiteSpace = 'pre'; body.style.overflow = 'auto'; body.style.flex = '1'; body.style.minHeight = '0';
    const pre = document.createElement('pre'); pre.style.margin = '0'; pre.style.whiteSpace = 'pre-wrap'; pre.style.wordBreak = 'break-word';
    pre.textContent = text || 'пусто';
    body.appendChild(pre); wrap.appendChild(body); box.appendChild(head); box.appendChild(close); box.appendChild(wrap);
    scrim.appendChild(box);
    function done(){ if (scrim.parentNode) scrim.parentNode.removeChild(scrim); }
    close.addEventListener('click', done);
    scrim.addEventListener('click', e => { if (e.target === scrim) done(); });
    const kd = e => { if (e.key === 'Escape'){ done(); document.removeEventListener('keydown', kd); } };
    document.addEventListener('keydown', kd);
    document.body.appendChild(scrim);
    requestAnimationFrame(() => body.scrollTop = body.scrollHeight);
    return done;
  };

  /* giga log */
  window.openGigaLog = function openGigaLog(){
    const btn = el('ss-giga-log'); if (btn) btn.disabled = true;
    fetch('/api/gigachat/log?lines=900').then(r => r.ok ? r.text() : Promise.reject(r.status)).then(t => {
      openTextView('Журнал GigaChat · gpt2giga :8090', t);
    }).catch(() => toast('не удалось прочитать журнал GigaChat')).finally(() => { if (btn) btn.disabled = false; });
  };

  /* fs/check */
  window.fsCheck = function fsCheck(){
    const inp = el('ss-folder'); const v = (inp && inp.value) || 'F:/DEV/data';
    fetch('/api/fs/check', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({folder: v})})
      .then(r => r.json()).then(j => {
        const s = 'папка ' + v + ' · существует=' + (j.exists?'да':'нет') + ' · каталог=' + (j.is_dir?'да':'нет') + ' · элементов=' + (j.items||0);
        toast(s); const h = el('ss-data-size'); if (h) h.textContent = v + ' · ' + (j.items||0) + ' эл.';
      }).catch(() => toast('fs/check недоступен'));
  };

  /* server-side search into library results rail */
  window.libServerSearch = function libServerSearch(q){
    const out = el('lib-search-res'); if (!out) return;
    q = (q||'').trim();
    if (!q || q.length < 2){ out.style.display = 'none'; out.innerHTML = ''; return; }
    fetch('/api/search?q=' + encodeURIComponent(q)).then(r => r.json()).then(j => {
      out.style.display = 'block';
      if (!j.chats.length && !j.messages.length && !j.agents.length){ out.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>на сервере ничего</div>'; return; }
      const frag = document.createDocumentFragment();
      (j.chats||[]).forEach(c => { const d=document.createElement('div'); d.className='pick'; d.style.cssText='padding:7px 8px;cursor:pointer;border-bottom:1px solid rgba(237,230,214,.10)'; d.textContent = 'диалог · ' + (c.title||c.id); d.addEventListener('click', () => { if (window.pickChat) pickChat(c.id); }); frag.appendChild(d); });
      (j.agents||[]).forEach(a => { const d=document.createElement('div'); d.className='pick'; d.style.cssText='padding:7px 8px;cursor:pointer;border-bottom:1px solid rgba(237,230,214,.10)'; d.textContent = 'агент · ' + (a.name||a.id); frag.appendChild(d); });
      (j.messages||[]).forEach(m => { const d=document.createElement('div'); d.className='pick'; d.style.cssText='padding:7px 8px;border-bottom:1px solid rgba(237,230,214,.10);color:var(--faint)'; d.textContent = (m.chat_title||'чат') + ' · ' + (m.snippet||'').slice(0, 90); frag.appendChild(d); });
      out.textContent = ''; out.appendChild(frag);
    }).catch(() => { out.style.display = 'block'; out.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>поиск недоступен</div>'; });
  };

  /* proposals (skill drafts) */
  window.openProposals = function openProposals(){
    fetch('/api/proposals').then(r => r.json()).then(list => {
      if (!list.length){ toast('нет заявок-черновиков'); return; }
      const scrim = document.createElement('div'); scrim.className = 'logview-scrim';
      const box = document.createElement('div'); box.className = 'logview'; box.style.width = 'min(640px, 92vw)';
      const head = document.createElement('div'); head.className = 'lv-top';
      const h = document.createElement('div'); h.className = 'lv-title'; h.textContent = 'Заявки · черновики скиллов (' + list.length + ')';
      head.appendChild(h);
      const wrap = document.createElement('div'); wrap.className = 'lv-wrap';
      const listEl = document.createElement('div'); listEl.style.cssText = 'padding:8px 12px;overflow:auto;flex:1;min-height:0;display:flex;flex-direction:column;gap:6px';
      list.forEach(p => {
        const d = document.createElement('div'); d.style.cssText = 'border:1px solid rgba(237,230,214,.14);border-radius:8px;padding:7px 10px;display:flex;gap:8px;align-items:center;background:rgba(8,11,8,.35)';
        const t = document.createElement('div'); t.style.cssText='flex:1;min-width:0;font:400 12px/1.25 var(--sans);color:var(--ivory)'; t.textContent = (p.title||p.id) + (p.chat_id ? ' · чат ' + p.chat_id : '');
        const acc = document.createElement('button'); acc.className='pill gold'; acc.textContent='принять'; acc.style.fontSize='10px'; acc.style.height='24px';
        const rej = document.createElement('button'); rej.className='pill ghost'; rej.textContent='отклонить'; rej.style.fontSize='10px'; rej.style.height='24px';
        acc.addEventListener('click', () => fetch('/api/proposals/' + encodeURIComponent(p.id) + '/accept', {method:'POST'}).then(r => r.json()).then(() => toast('принято: ' + (p.title||p.id)), () => toast('ошибка принятия')) );
        rej.addEventListener('click', () => fetch('/api/proposals/' + encodeURIComponent(p.id) + '/reject', {method:'POST'}).then(r => r.json()).then(() => toast('отклонено: ' + (p.title||p.id)), () => toast('ошибка отклонения')) );
        d.appendChild(t); d.appendChild(acc); d.appendChild(rej); listEl.appendChild(d);
      });
      wrap.appendChild(listEl); box.appendChild(head); box.appendChild(wrap);
      const c = document.createElement('button'); c.className='lv-close'; c.textContent='закрыть';
      c.addEventListener('click', () => scrim.remove()); box.appendChild(c);
      scrim.addEventListener('click', e => { if (e.target === scrim) scrim.remove(); });
      document.body.appendChild(scrim);
    }).catch(() => toast('заявки недоступны'));
  };

  /* agent-proposals per project */
  window.refreshAgentProposals = function refreshAgentProposals(){
    const pid = (window.__projectId) || (el('crumb-project') ? (el('crumb-project').textContent||'').split('·')[0].trim() : '');
    const box = el('agent-proposals'); if (!box) return;
    if (!pid){ box.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>выберите проект</div>'; return; }
    fetch('/api/agent-proposals?project=' + encodeURIComponent(pid)).then(r => r.json()).then(list => {
      box.textContent = ''; if (!list.length){ box.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>заявок нет</div>'; return; }
      list.forEach(p => {
        const d = document.createElement('div'); d.style.cssText='display:flex;gap:8px;align-items:center;padding:5px 6px;border-bottom:1px solid rgba(237,230,214,.10)';
        const t = document.createElement('div'); t.style.cssText='flex:1;min-width:0;font:500 11.5px var(--sans);color:var(--ivory)'; t.textContent = (p.payload && p.payload.name) || p.id || '';
        const acc = document.createElement('button'); acc.className='pill gold'; acc.textContent='принять'; acc.style.fontSize='10px'; acc.style.height='24px';
        const rej = document.createElement('button'); rej.className='pill ghost'; rej.textContent='нет'; rej.style.fontSize='10px'; rej.style.height='24px';
        acc.addEventListener('click', () => fetch('/api/agent-proposals/' + encodeURIComponent(p.id) + '/accept', {method:'POST'}).then(r => r.json()).then(() => toast('агент принят'), () => toast('ошибка')) );
        rej.addEventListener('click', () => fetch('/api/agent-proposals/' + encodeURIComponent(p.id) + '/reject', {method:'POST'}).then(r => r.json()).then(() => toast('агент отклонён'), () => toast('ошибка')) );
        d.appendChild(t); d.appendChild(acc); d.appendChild(rej); box.appendChild(d);
      });
    }).catch(() => { box.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>недоступно</div>'; });
  };

  /* subagent runs (per current chat) */
  window.refreshSubRuns = function refreshSubRuns(){
    const cid = (window.currentChat) || (el('crumb-chat') ? (el('crumb-chat').dataset && el('crumb-chat').dataset.cid) : '');
    const box = el('ss-sub-runs'); if (!box) return;
    if (!cid){ box.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>запуски привязаны к текущему чату</div>'; return; }
    fetch('/api/subagent-runs?chat=' + encodeURIComponent(cid)).then(r => r.json()).then(list => {
      box.textContent = ''; if (!list.length){ box.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>запусков нет</div>'; return; }
      list.forEach(r => { const d=document.createElement('div'); d.style.cssText='font:400 11px/1.3 var(--mono);color:var(--faint);padding:3px 6px;border-bottom:1px solid rgba(237,230,214,.08)'; d.textContent = (r.id||'') + ' · ' + (r.state||'') + ' · ' + (r.started_at||''); box.appendChild(d); });
    }).catch(() => { box.innerHTML = '<div class=pick style=padding:8px;color:var(--faint)>недоступно</div>'; });
  };

  whenReady(() => {
    const one = (sel, fn) => { const n = typeof sel === 'string' ? el(sel) : sel; if (n) n.addEventListener('click', fn); };
    one('ss-giga-log', () => openGigaLog());
    one('ss-fs-check', fsCheck);
    one('ss-sub-runs-refresh', refreshSubRuns);
    one('skill-drafts', openProposals);
    one('agent-proposals-refresh', refreshAgentProposals);

    document.addEventListener('click', e => {
      const sk = e.target.closest && e.target.closest('button.sk-file');
      if (sk) { const row = sk.closest('.lib-row'); const id = row && row.dataset && row.dataset.id; if (!id) return; e.stopPropagation(); fetch('/api/skills/' + encodeURIComponent(id) + '/file').then(r => r.ok ? r.text() : Promise.reject(r.status)).then(t => openTextView('Скилл · ' + id, t)).catch(() => toast('файл скилла недоступен')); return; }
      if (e.target.closest && e.target.closest('#ss-giga-log')) openGigaLog();
    });

    document.addEventListener('dblclick', e => {
      const row = e.target.closest && e.target.closest('.lib-row');
      if (!row || !row.dataset || !row.dataset.id) return;
      if (!(window.B) || B.libTab !== 'chats') return;
      const t = row.querySelector('.t'); if (!t) return;
      e.preventDefault();
      const inp = document.createElement('input'); inp.value = (t.textContent||'').replace(/^дружище\s*/i,'').trim();
      inp.style.cssText = 'width:100%;background:rgba(201,162,75,.10);border:1px solid rgba(237,230,214,.22);border-radius:6px;padding:3px 7px;font:500 12px var(--sans);color:var(--ivory)';
      const done = (save) => { if (save && inp.value) fetch('/api/chats/' + encodeURIComponent(row.dataset.id), {method:'PATCH', headers:{'Content-Type':'application/json'}, body: JSON.stringify({title: inp.value})}).then(() => { if (B && B.renderChatLibrary) B.renderChatLibrary(); }).catch(() => toast('не переименовано')); else if (B && B.renderChatLibrary) B.renderChatLibrary(); };
      inp.addEventListener('keydown', ev => { if (ev.key === 'Enter'){ done(true); } else if (ev.key === 'Escape'){ done(false); } });
      inp.addEventListener('blur', () => done(false));
      row.replaceChildren(inp); inp.focus(); inp.select();
    });

    const ls = el('lib-search');
    if (ls) ls.addEventListener('input', e => libServerSearch(e.target.value));
  });
})();
// --- ПИН: сохранение/восстановление раскладки окон ---
(function(){
  function lsKey(){return 'layout.pin';}
  /* реальная геометрия панелей: живое состояние из agora.html, атрибуты — только запасной путь */
  function pinPanels(){
    var api=window.__stickLayout;
    if(api&&api.get){try{var r=api.get();if(r&&r.length)return r;}catch(e){}}
    return [].map.call(document.querySelectorAll('.panel[data-z]'),function(el){return{
      i:el.getAttribute('aria-label'),x:el.getAttribute('data-x'),y:el.getAttribute('data-y'),
      w:el.getAttribute('data-w'),h:el.getAttribute('data-h'),z:el.getAttribute('data-z')};});
  }
  function pinSnap(){
    var s={v:2,panels:pinPanels(),
      wnd:{w:Math.round(window.innerWidth||0),h:Math.round(window.innerHeight||0),
           x:Math.round(window.screenX||0),y:Math.round(window.screenY||0)}};
    var js=JSON.stringify(s);
    try{localStorage.setItem(lsKey(),js);}catch(e){}
    try{var x=new XMLHttpRequest();x.open('POST','/api/settings',true);x.setRequestHeader('Content-Type','application/json');
      x.send(JSON.stringify({layout_pin:js,window_bounds:JSON.stringify(s.wnd)}));}catch(e){}
    if(window.toast)toast('раскладка сохранена — ПИН');
  }
  function applyPin(s){
    if(!s)return false;
    var n=0,api=window.__stickLayout;
    if(api&&api.set&&Array.isArray(s.panels)){try{n=api.set(s.panels)||0;}catch(e){}}
    if(!n&&Array.isArray(s.panels)){
      /* старый формат пина: пишем прямо в атрибуты (сработает только до первого кадра) */
      [].forEach.call(s.panels,function(o){
        var name=String(o.i||''),el=null;
        [].forEach.call(document.querySelectorAll('.panel[data-z]'),function(c){if(!el&&c.getAttribute('aria-label')===name)el=c;});
        if(!el)return;
        ['x','y','w','h','z'].forEach(function(k){if(o[k]!=null&&o[k]!=='')el.setAttribute('data-'+k,String(o[k]));});
        n++;
      });
    }
    return n>0;
  }
  /* ПИН — единственная точка: кнопка рамки окна (правый верхний угол) в стеклянной группе
     вместе со «свернуть» и «закрыть»; внутри панели настроек кнопка скрыта (CSS). */
  function winApi(path){
    try{
      var x=new XMLHttpRequest(); x.open('POST',path,true);
      x.setRequestHeader('Content-Type','application/json'); x.send('{}'); return true;
    }catch(e){ return false; }
  }
  function winIcon(id){
    var NS='http://www.w3.org/2000/svg';
    var svg=document.createElementNS(NS,'svg'); svg.setAttribute('class','ico'); svg.setAttribute('aria-hidden','true');
    var use=document.createElementNS(NS,'use'); use.setAttribute('href','#i-'+id); svg.appendChild(use);
    return svg;
  }
  function buildWinCtl(){
    if(document.getElementById('win-ctl'))return;
    var wrap=document.createElement('div');
    wrap.id='win-ctl'; wrap.setAttribute('role','toolbar'); wrap.setAttribute('aria-label','окно');
    function mk(id,icon,title){
      var b=document.createElement('button');
      b.id=id; b.type='button'; b.title=title; b.setAttribute('aria-label',title);
      b.appendChild(winIcon(icon)); wrap.appendChild(b); return b;
    }
    var bMin=mk('wc-min','min','Свернуть');
    var bClose=mk('wc-close','x','Закрыть');
    bMin.addEventListener('click',function(e){e.stopPropagation();winApi('/api/window/minimize');});
    bClose.addEventListener('click',function(e){e.stopPropagation();winApi('/api/window/close');});
    document.body.appendChild(wrap);
  }
  /* ПИН — правый нижний угол ВНУТРИ сцены (#stage). Сцена масштабируется целиком,
     поэтому кнопка едет вместе с интерфейсом, а не висит отдельно над ним. */
  function buildDock(){
    if(document.getElementById('ui-dock'))return;
    var stage=document.getElementById('stage')||document.body;
    var dock=document.createElement('div');
    dock.id='ui-dock'; dock.setAttribute('role','toolbar'); dock.setAttribute('aria-label','раскладка');
    /* «файлы» — открыть/убрать правую панель рабочего пространства */
    var wsb=document.createElement('button');
    wsb.id='dock-ws'; wsb.type='button'; wsb.className='dock-btn';
    wsb.title='рабочее пространство — файлы проекта · Ctrl+Shift+E';
    wsb.setAttribute('aria-label','рабочее пространство');
    wsb.appendChild(winIcon('layers'));
    wsb.addEventListener('click',function(e){
      e.stopPropagation();
      if(window.StickWS) window.StickWS.toggle();
    });
    dock.appendChild(wsb);

    var b=document.createElement('button');
    b.id='dock-pin'; b.type='button'; b.className='dock-btn';
    b.title='ПИН — запомнить раскладку окон'; b.setAttribute('aria-label','Запомнить раскладку окон');
    b.appendChild(winIcon('pin'));
    b.addEventListener('click',function(e){e.stopPropagation();pinSnap();pinSync();});
    dock.appendChild(b);
    stage.appendChild(dock);
  }
  window.__stickBuildDock=buildDock;
  /* состояние пина только подсвечивает кнопку */
  function pinSync(){
    var b=document.getElementById('dock-pin'); if(!b)return;
    var has=false;
    try{has=!!localStorage.getItem(lsKey());}catch(e){}
    if(has)b.classList.add('is-pinned'); else b.classList.remove('is-pinned');
  }
  window.__stickPinSync=pinSync;

  /* состояние панелей создаётся в inline-скрипте agora.html: если моста ещё нет — ждём */
  function pinApplySoon(s){
    if(!s)return;
    var tries=0;
    (function go(){
      if(window.__stickLayout&&window.__stickLayout.set){try{applyPin(s);}catch(e){}return;}
      if(tries++<60)setTimeout(go,100);
    })();
  }
  function pinRestore(){
    var s=null;
    try{s=JSON.parse(localStorage.getItem(lsKey())||'null');}catch(e){}
    if(s&&Array.isArray(s.panels)&&s.panels.length){pinApplySoon(s);return;}
    try{var x=new XMLHttpRequest();x.open('GET','/api/settings',true);x.onload=function(){
      try{var j=JSON.parse(x.responseText||'{}');
        var r=j.layout_pin||(j.settings&&j.settings.layout_pin);
        if(r){pinApplySoon(JSON.parse(r));}}catch(e){}};x.send();}catch(e){}
  }

  /* просмотр всех скиллов/памяти — через библиотеку, вызов из Ctrl+K и настроек */
  function openAllSkillsView(){
    if (typeof openLibrary === 'function'){ openLibrary('skills'); return; }
    fetch('/api/skills').then(function(r){return r.json();}).then(function(rows){
      rows=rows||[]; var lines=rows.map(function(s){ var t=(s.on?'●':'○')+' '+(s.id||s.name||'—'); if(s.project)t+=' ['+s.project+']'; if(s.desc)t+='  '+s.desc; return t; });
      openTextView('Скиллы · '+rows.length, lines.join('\n')||'пусто');
    }).catch(function(){ toast('скиллы недоступны'); });
  }
  function openMemoryView(){
    if (typeof openLibrary === 'function'){ openLibrary('memory'); return; }
    var arr = window.__memories || [];
    openTextView('Память · '+arr.length, arr.map(function(m,i){ return (i+1)+'. '+m; }).join('\n')||'пусто');
  }
  function addMemoryPrompt(){
    if (typeof openLibrary === 'function') openLibrary('memory');
    var v = window.prompt('новый факт в память:'); if (!v) return;
    if (typeof addMemory === 'function') addMemory(v);
    fetch('/api/memory',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:v,kind:'fact'})})
      .then(function(){ toast('запомнил'); if (typeof renderLibrary==='function') try{ renderLibrary(); }catch(e){} })
      .catch(function(){ toast(window.__err?'не вышло':'не вышло'); });
  }
  window.openAllSkillsView = openAllSkillsView; window.openMemoryView = openMemoryView; window.addMemoryPrompt = addMemoryPrompt;

  function wire(){
    var b=document.getElementById('ss-pin-layout');
    if(b&&!b.__wired){b.__wired=true;b.addEventListener('click',function(e){e.stopPropagation();pinSnap();});}
    var bs=document.getElementById('btn-all-skills');
    if(bs&&!bs.__w){bs.__w=1;bs.addEventListener('click',openAllSkillsView);}
    var bm=document.getElementById('btn-all-memory');
    if(bm&&!bm.__w){bm.__w=1;bm.addEventListener('click',openMemoryView);}
    buildWinCtl();
    buildDock();
    pinSync();
    if(!window.__pinSyncBound){
      window.__pinSyncBound=1;
      setInterval(pinSync,700);
      document.addEventListener('pointerup',pinSync,true);
      document.addEventListener('keyup',pinSync,true);
    }
    pinRestore();
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',wire);else wire();

  /* ссылки из чата открываем в системном браузере: в app-окне target=_blank плодит app-окна */
  document.addEventListener('click', function(e){
    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if(!a) return;
    var href = a.getAttribute('href') || '';
    if(!/^https?:\/\//i.test(href)) return;
    e.preventDefault();
    e.stopPropagation();
    fetch('/api/open-link?u=' + encodeURIComponent(href)).catch(function(){
      try{ window.open(href, '_blank', 'noopener'); }catch(err){}
    });
  }, true);

  /* автообновление UI: сервер отдаёт отпечаток статики, страница сама перезагружается,
     чтобы правки HTML/CSS/JS доезжали без ручного Ctrl+R (и без «съехавшей» вёрстки). */
  (function autoUpdate(){
    var seen = '', t = Date.now();
    ['pointerdown','keydown','wheel','input','touchstart'].forEach(function(ev){
      document.addEventListener(ev, function(){ t = Date.now(); }, {passive:true, capture:true});
    });
    function tick(){
      fetch('/api/ui/version', {cache:'no-store'}).then(function(r){return r.json();}).then(function(d){
        if(!d || !d.v) return;
        if(!seen){ seen = d.v; return; }
        var busy = document.querySelector('#kgState.busy,.kgState.busy');
        if(d.v !== seen && !busy && Date.now() - t > 3000){
          seen = d.v;
          location.reload();
        }
      }).catch(function(){});
    }
    setTimeout(tick, 2500);
    setInterval(tick, 6000);
  })();
  window.addEventListener('load',function(){setTimeout(pinRestore,60);});
  setTimeout(pinRestore,450);
  document.addEventListener('dblclick',function(e){
    var t=e.target;
    if(!t||!t.closest)return;
    if(t.closest('[aria-label="Скиллы"]')){
      e.preventDefault();
      try{ if(typeof loadSkillLibrary==='function')loadSkillLibrary(''); }catch(err){}
    }
  },true);
})();
