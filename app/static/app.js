'use strict';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const S = {
  boot: null, project: null, chat: null, messages: [], busy: false,
  view: 'chat', i18n: {}, lang: 'ru', providers: [], models: {}, proposals: [],
};

/* ---------- api ---------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) throw new Error((await res.text()).slice(0, 300));
  const ct = res.headers.get('content-type') || '';
  return ct.includes('json') ? res.json() : res.text();
}

/* ---------- i18n ---------- */
function t(key, fallback) {
  return S.i18n[key] ?? fallback ?? key;
}
async function loadLang(lang) {
  try { S.i18n = await api('/api/i18n/' + lang); } catch { S.i18n = {}; }
  document.documentElement.lang = lang;
  for (const el of $$('[data-i18n]')) el.textContent = t(el.dataset.i18n, el.textContent);
  for (const el of $$('[data-i18n-ph]')) el.placeholder = t(el.dataset.i18nPh, el.placeholder);
}

/* ---------- theme ---------- */
function applyTheme(theme, hue) {
  document.documentElement.dataset.theme = theme || 'dark';
  document.documentElement.style.setProperty('--h', hue ?? 152);
  $('#set-theme').value = theme || 'dark';
  $('#set-hue').value = hue ?? 152;
  $('#hue-val').value = hue ?? 152;
}

/* ---------- markdown ---------- */
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function md(src) {
  const blocks = [];
  let s = String(src ?? '').replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(`<pre><code>${esc(code.replace(/\n$/, ''))}</code></pre>`);
    return `\u0000${blocks.length - 1}\u0000`;
  });
  s = esc(s);
  s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[\s(])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (_, alt, src) => {
    const url = /^https?:\/\//i.test(src) ? src : '/api/file?path=' + encodeURIComponent(src);
    const label = esc(alt || src).replace(/"/g, '&quot;');
    return `<a class="img-link" href="${url}" target="_blank" rel="noreferrer"><img class="msg-img" src="${url}" alt="${label}" loading="eager" decoding="async"></a>`;
  });
  s = s.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  s = s.replace(/^#{1,4} (.+)$/gm, '<h3>$1</h3>');
  s = s.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>');
  s = s.replace(/^\s*[-*•] (.+)$/gm, '<li>$1</li>');
  s = s.replace(/(?:<li>[\s\S]*?<\/li>\s*)+/g, (m) => '<ul>' + m + '</ul>');
  s = s.split(/\n{2,}/).map((p) => {
    const trimmed = p.trim();
    if (!trimmed) return '';
    if (/^<(h3|ul|pre|blockquote|table|\u0000)/.test(trimmed)) return trimmed;
    return '<p>' + trimmed.replace(/\n/g, '<br>') + '</p>';
  }).join('\n');
  s = s.replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[+i]);
  return s;
}

/* ---------- rail ---------- */
function renderProjects() {
  const box = $('#projects');
  box.innerHTML = '';
  for (const p of S.boot.projects) {
    const el = document.createElement('div');
    el.className = 'p-item' + (S.project && S.project.id === p.id ? ' on' : '');
    el.innerHTML = `<svg class="lock" viewBox="0 0 24 24" style="${p.full_access ? 'display:none' : ''}">
        <rect x="6" y="11" width="12" height="9" rx="2"/><path d="M9 11V8a3 3 0 0 1 6 0v3"/></svg>
      <span class="p-name"></span>`;
    el.querySelector('.p-name').textContent = p.name;
    el.onclick = () => selectProject(p.id);
    el.oncontextmenu = (e) => { e.preventDefault(); projectModal(p); };
    box.appendChild(el);
  }
}

function chatsOf(projectId) {
  return S.boot.chats.filter((c) => c.project_id === projectId);
}

function renderChats() {
  const box = $('#chats');
  box.innerHTML = '';
  if (!S.project) return;
  for (const c of chatsOf(S.project.id)) {
    const el = document.createElement('div');
    el.className = 'c-item' + (S.chat && S.chat.id === c.id ? ' on' : '');
    el.innerHTML = `<span class="dot"></span><span class="c-name"></span>
      <button class="more" title="ещё"><svg viewBox="0 0 24 24"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg></button>`;
    el.querySelector('.c-name').textContent = c.title || 'чат';
    el.onclick = () => openChat(c.id);
    el.querySelector('.more').onclick = (e) => { e.stopPropagation(); chatMenu(c, e.currentTarget); };
    box.appendChild(el);
  }
}

async function selectProject(id) {
  S.project = S.boot.projects.find((p) => p.id === id) || null;
  S.chat = null;
  renderProjects(); renderChats();
  updateTopbar();
  const chats = chatsOf(id);
  if (chats.length) await openChat(chats[0].id);
  else openView('chat');
  localStorage.setItem('stick.project', id);
}

/* ---------- chat ---------- */
async function openChat(id) {
  const chat = S.boot.chats.find((c) => c.id === id) || { id, title: 'чат' };
  S.chat = chat;
  localStorage.setItem('stick.chat', id);
  S.messages = await api(`/api/chats/${id}/messages`);
  renderChats(); updateTopbar(); renderThread(); openView('chat');
  refreshContext();
}

/* ---------- контекст: сколько занято и сжатие ---------- */
function fmtTok(n) {
  if (!n) return '0';
  if (n >= 100000) return Math.round(n / 1000) + 'k';
  if (n >= 1000) return (n / 1000).toFixed(n >= 10000 ? 0 : 1) + 'k';
  return String(n);
}

function renderContext(st) {
  const el = $('#ctx');
  if (!el) return;
  if (!st || !st.limit) { el.hidden = true; return; }
  el.hidden = false;
  el.classList.toggle('warn', st.pct >= 70 && st.pct < 90);
  el.classList.toggle('danger', st.pct >= 90);
  el.classList.toggle('working', !!st.working);
  el.textContent = st.working
    ? t('ctx_working', 'сжимаю контекст…')
    : `${st.pct}% · ${fmtTok(st.used)}/${fmtTok(st.limit)}`;
  el.title = st.working ? t('ctx_working', 'сжимаю контекст…')
    : `${t('context', 'контекст')}: ${st.used} / ${st.limit} ${t('tokens', 'токенов')}`
      + ` · ${st.messages} ${t('messages_short', 'сообщ.')}`
      + (st.summary_chars ? `\n${t('ctx_summary', 'старая часть сжата в конспект')}: ${st.summary_chars} ${t('chars', 'симв.')}` : '')
      + `\n${t('ctx_click', 'нажми, чтобы сжать историю')}`;
}

async function refreshContext() {
  const el = $('#ctx');
  if (!S.chat) { if (el) el.hidden = true; return; }
  try { renderContext(await api(`/api/chats/${S.chat.id}/context`)); }
  catch (err) { if (el) el.hidden = true; }
}

async function compressContext() {
  if (!S.chat || S.busy) return;
  const el = $('#ctx');
  if (el) { el.classList.add('working'); el.textContent = t('ctx_working', 'сжимаю контекст…'); }
  try {
    const res = await api(`/api/chats/${S.chat.id}/compress`, { method: 'POST', body: {} });
    renderContext(res);
    $('#composer-hint').textContent = res.noop
      ? t('ctx_nothing', 'сжимать нечего: в этом чате ещё мало сообщений')
      : t('ctx_done', 'контекст сжат: старые реплики заменены конспектом');
  } catch (err) {
    $('#composer-hint').textContent = String(err.message || err).slice(0, 160);
    refreshContext();
  }
}

function updateTopbar() {
  $('#title').textContent = S.chat?.title || S.project?.name || '—';
  const chip = $('#project-chip');
  const folder = S.project?.folder || '';
  const parts = folder.split(/[\\/]/).filter(Boolean);
  chip.textContent = folder ? (parts.length > 2 ? '…\\' + parts.slice(-2).join('\\') : folder) : 'папка не задана';
  chip.title = folder;
  const acc = $('#access-pill');
  if (S.project) {
    acc.hidden = false;
    acc.textContent = S.project.full_access ? t('full_access', 'полный доступ') : t('read_only', 'только чтение');
    acc.classList.toggle('on', !!S.project.full_access);
    acc.onclick = async () => {
      const value = !S.project.full_access;
      if (value && !confirm(t('confirm_full', 'Полный доступ разрешит агенту писать файлы и выполнять команды. Включить?'))) return;
      S.project = await api('/api/projects/' + S.project.id, { method: 'PATCH', body: { full_access: value } });
      const row = S.boot.projects.find((p) => p.id === S.project.id);
      if (row) row.full_access = S.project.full_access;
      renderProjects(); updateTopbar();
    };
  }
  renderModelSelect();
  hostHint(S.chat?.provider || S.boot.settings?.default_provider || '—',
           S.chat?.model || S.boot.settings?.default_model || '');
}

function hostHint(prov, model) {
  const hint = $('#composer-hint');
  if (!hint) return;
  const tools = S.boot.tools || 0;
  const acc = S.project?.full_access ? t('full_access', 'полный доступ') : t('read_only', 'только чтение');
  hint.textContent = [prov, model, tools ? tools + ' ' + t('tools', 'инстр.') : null, acc].filter(Boolean).join(' · ');
  hint.title = hint.textContent;
}

function renderModelSelect() {
  const sel = $('#model-select');
  sel.innerHTML = '';
  const currentProvider = S.chat?.provider || S.boot.settings.default_provider || 'deepseek';
  const currentModel = S.chat?.model || '';
  for (const p of S.providers) {
    const group = document.createElement('optgroup');
    group.label = p.label || p.name;
    const models = [...new Set([p.model_default, ...(S.models[p.name] || [])].filter(Boolean))];
    for (const m of models) {
      const opt = document.createElement('option');
      opt.value = `${p.name}|${m}`;
      opt.textContent = m;
      if (p.name === currentProvider && m === currentModel) opt.selected = true;
      group.appendChild(opt);
    }
    sel.appendChild(group);
  }
  const custom = document.createElement('optgroup');
  custom.label = 'другая модель';
  const opt = document.createElement('option');
  opt.value = '__custom__';
  opt.textContent = 'ввести имя…';
  custom.appendChild(opt);
  sel.appendChild(custom);
  if (!currentModel) {
    const def = S.providers.find((p) => p.name === currentProvider);
    if (def) sel.value = `${currentProvider}|${def.model_default}`;
  }
  sel.onchange = async () => {
    if (sel.value === '__custom__') {
      const name = prompt('provider|model', `${currentProvider}|`);
      if (!name || !name.includes('|')) { renderModelSelect(); return; }
      const [provider, ...rest] = name.split('|');
      const model = rest.join('|');
      await saveChatModel(provider, model);
      return;
    }
    const [provider, model] = sel.value.split('|');
    await saveChatModel(provider, model);
  };
}

async function saveChatModel(provider, model) {
  if (!S.chat) return;
  S.chat = await api('/api/chats/' + S.chat.id, { method: 'PATCH', body: { provider, model } });
  const row = S.boot.chats.find((c) => c.id === S.chat.id);
  if (row) { row.provider = provider; row.model = model; }
  renderModelSelect();
}

function msgNode(m) {
  const el = document.createElement('article');
  el.className = 'msg ' + m.role;
  const label = m.role === 'user' ? t('you', 'вы') : (m.role === 'assistant' ? (S.boot.settings.agent_name || 'стик') : m.role);
  const head = document.createElement('div');
  head.className = 'msg-head';
  head.textContent = label;
  if (m.role === 'assistant' && (m.tin || m.tout)) {
    const meta = document.createElement('span');
    meta.style.cssText = 'margin-left:auto;font-family:var(--mono);font-size:10px;color:var(--faint)';
    meta.textContent = `${m.tin || 0}→${m.tout || 0}`;
    head.appendChild(meta);
  }
  const body = document.createElement('div');
  body.className = 'msg-body';
  body.innerHTML = md(m.content || '');
  el.appendChild(head);
  if (m.reasoning) {
    const r = document.createElement('details');
    r.className = 'reasoning';
    r.innerHTML = `<summary style="cursor:pointer;font-size:11px;color:var(--faint)">${t('reasoning', 'рассуждение')}</summary>` + esc(m.reasoning.slice(0, 4000));
    body.prepend(r);
  }
  el.appendChild(body);
  if (m.tools) {
    try {
      for (const call of JSON.parse(m.tools)) {
        const d = document.createElement('details');
        d.className = 'tool';
        d.innerHTML = `<summary>⚙ <b>${esc(call.function?.name || 'tool')}</b> ${esc((call.function?.arguments || '').slice(0, 120))}</summary>`;
        el.appendChild(d);
      }
    } catch { /* ignore */ }
  }
  return el;
}

function renderThread() {
  const thread = $('#thread');
  thread.innerHTML = '';
  if (!S.messages.length) {
    thread.appendChild(buildEmpty());
    return;
  }
  for (const m of S.messages) thread.appendChild(msgNode(m));
  thread.scrollTop = thread.scrollHeight;
}

function buildEmpty() {
  const d = document.createElement('div');
  d.className = 'empty';
  d.innerHTML = `<svg class="empty-mark" viewBox="0 0 64 64"><circle cx="32" cy="32" r="6" fill="currentColor" opacity=".9"/><g fill="none" stroke="currentColor" stroke-width="1.2" opacity=".5"><circle cx="32" cy="32" r="18"/><circle cx="32" cy="32" r="27" stroke-dasharray="2 5"/></g></svg>
    <p></p><div class="suggests" id="suggests"></div>`;
  d.querySelector('p').textContent = t('empty_hint', 'Задача, папка, инструменты. Всё лежит на флешке.');
  const box = d.querySelector('#suggests');
  if (box) {
    const items = [
      ['что умеешь', t('sug1', 'что ты умеешь и что лежит в папке проекта')],
      ['скилл', t('sug2', 'сделай из этой задачи скилл')],
      ['память', t('sug3', 'запомни, что я живу в UTC+3 и пишу по-русски')],
    ];
    for (const [tag, text] of items) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'suggest';
      b.innerHTML = '<span class="n"></span><span></span>';
      b.children[0].textContent = tag;
      b.children[1].textContent = text;
      b.onclick = () => {
        const input = $('#input');
        input.value = text;
        input.focus();
        input.dispatchEvent(new Event('input'));
      };
      box.appendChild(b);
    }
  }
  return d;
}

/* ---------- streaming ---------- */
function setBusy(on) {
  S.busy = on;
  S.stopping = false;
  const btn = $('#send');
  if (!btn) return;
  // кнопка никогда не остаётся «мёртвой»: во время генерации она превращается в «стоп»
  btn.disabled = false;
  btn.classList.toggle('stop', on);
  if (!on) btn.classList.remove('stopping');
  btn.title = on ? t('stop', 'остановить генерацию') : t('send', 'отправить');
  btn.setAttribute('aria-label', btn.title);
  const dot = $('#live-dot');
  if (dot) dot.classList.toggle('on', on);
}

async function stopGeneration() {
  if (!S.busy || S.stopping) return;
  S.stopping = true;
  const btn = $('#send');
  if (btn) btn.classList.add('stopping');
  try {
    if (S.chat) await api(`/api/chats/${S.chat.id}/stop`, { method: 'POST', body: {} });
  } catch (err) { /* ход мог уже закончиться сам */ }
  try { S.ctrl?.abort(); } catch (err) {}
}

async function send() {
  const input = $('#input');
  const text = input.value.trim();
  if (!text || S.busy) return;
  if (!S.chat) {
    if (!S.project) return;
    const chat = await api('/api/chats', { method: 'POST', body: { project_id: S.project.id } });
    S.boot.chats.unshift(chat);
    S.chat = chat;
    renderChats();
  }
  S.busy = true;
  setBusy(true);
  input.value = '';
  autosize(input);
  $('#empty')?.remove();
  const userMsg = { role: 'user', content: text };
  S.messages.push(userMsg);
  $('#thread').appendChild(msgNode(userMsg));
  const art = document.createElement('article');
  art.className = 'msg assistant';
  art.innerHTML = `<div class="msg-head">${esc(S.boot.settings.agent_name || 'стик')}</div><div class="msg-body"></div>`;
  $('#thread').appendChild(art);
  const body = art.querySelector('.msg-body');
  let buffer = '', reasonBuf = '', frame = 0, reasonEl = null;
  const paint = () => {
    frame = 0;
    body.innerHTML = (reasonEl ? reasonEl.outerHTML : '') + md(buffer) + '<span class="cursor"></span>';
    $('#thread').scrollTop = $('#thread').scrollHeight;
  };
  const schedule = () => { if (!frame) frame = requestAnimationFrame(paint); };
  const toolBox = document.createElement('div');

  let ctrl = null, watchdog = 0, lastEvent = Date.now();
  try {
    ctrl = new AbortController();
    S.ctrl = ctrl;
    // сервер замолчал надолго (модель повисла) — снимаем блокировку, чтобы кнопка не залипла
    watchdog = setInterval(() => {
      if (Date.now() - lastEvent > 180000) {
        lastEvent = Date.now();
        ctrl.abort();
      }
    }, 15000);
    const res = await fetch(`/api/chats/${S.chat.id}/send`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }), signal: ctrl.signal,
    });
    if (!res.ok) throw new Error((await res.text()).slice(0, 300));
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      lastEvent = Date.now();
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const chunk = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        let ev = 'message', data = '';
        for (const line of chunk.split('\n')) {
          if (line.startsWith('event:')) ev = line.slice(6).trim();
          else if (line.startsWith('data:')) data += line.slice(5).trim();
        }
        if (!data) continue;
        let payload = {};
        try { payload = JSON.parse(data); } catch { continue; }
        if (ev === 'delta') {
          if (payload.kind === 'reasoning') {
            reasonBuf += payload.text;
            if (!reasonEl) {
              reasonEl = document.createElement('details');
              reasonEl.className = 'reasoning';
              reasonEl.open = true;
            }
            reasonEl.innerHTML = `<summary style="cursor:pointer;font-size:11px;color:var(--faint)">${esc(t('reasoning', 'рассуждение'))}</summary>` + esc(reasonBuf.slice(0, 4000));
          } else {
            buffer += payload.text;
          }
          schedule();
        } else if (ev === 'tool_start') {
          const d = document.createElement('details');
          d.className = 'tool';
          d.open = true;
          d.innerHTML = `<summary>⚙ <b>${esc(payload.name)}</b> ${esc((payload.args || '').slice(0, 140))}</summary><pre>…</pre>`;
          toolBox.appendChild(d);
          art.appendChild(toolBox);
          $('#thread').scrollTop = $('#thread').scrollHeight;
        } else if (ev === 'tool_result') {
          const last = toolBox.lastElementChild;
          if (last) last.querySelector('pre').textContent = payload.result || '';
          $('#thread').scrollTop = $('#thread').scrollHeight;
        } else if (ev === 'done') {
          body.innerHTML = (reasonEl ? reasonEl.outerHTML : '') + md(buffer);
          S.messages.push({ role: 'assistant', content: buffer, reasoning: reasonBuf });
          if (payload.usage) {
            const meta = art.querySelector('.msg-head');
            const span = document.createElement('span');
            span.style.cssText = 'margin-left:auto;font-family:var(--mono);font-size:10px;color:var(--faint)';
            span.textContent = `${payload.usage.prompt_tokens || 0}→${payload.usage.completion_tokens || 0} · ${payload.ms || 0}ms`;
            meta.appendChild(span);
          }
          refreshContext();
        } else if (ev === 'context') {
          renderContext(payload);
        } else if (ev === 'stopped') {
          buffer = buffer || (payload.text || '');
          body.innerHTML = (reasonEl ? reasonEl.outerHTML : '') + md(buffer) + '<p class="hint">⏹ остановлено</p>';
          if (S.messages[S.messages.length - 1]?.role !== 'assistant') {
            S.messages.push({ role: 'assistant', content: buffer });
          }
        } else if (ev === 'error') {
          body.innerHTML = `<p style="color:#d97a6e">${esc(payload.message || 'ошибка')}</p>`;
        } else if (ev === 'repeat_hint') {
          $('#composer-hint').textContent = t('repeat_hint', `похожая задача уже была (совпадение ${Math.round((payload.similarity || 0) * 100)}%)`);
        } else if (ev === 'skill_offer') {
          art.appendChild(offerNode(payload));
        }
      }
    }
    if (!buffer && !body.textContent.trim()) body.innerHTML = '<p class="hint">(пустой ответ)</p>';
    await refreshChats();
    const row = S.boot.chats.find((c) => c.id === S.chat.id);
    if (row) $('#title').textContent = row.title;
  } catch (err) {
    if (S.stopping || err.name === 'AbortError') {
      body.innerHTML = (reasonEl ? reasonEl.outerHTML : '') + md(buffer) + '<p class="hint">⏹ остановлено</p>';
      if (buffer && S.messages[S.messages.length - 1]?.role !== 'assistant') {
        S.messages.push({ role: 'assistant', content: buffer });
      }
    } else {
      body.innerHTML = `<p style="color:#d97a6e">${esc(String(err.message || err))}</p>`;
    }
  } finally {
    clearInterval(watchdog);
    S.ctrl = null;
    setBusy(false);
    input.focus();
    if (reasonEl) reasonEl.open = false;
  }
}

function offerNode(payload) {
  const d = document.createElement('div');
  d.className = 'offer';
  d.innerHTML = `<h5></h5><p></p><pre></pre>
    <div class="row"><button class="ghost primary" data-a="1"></button><button class="ghost" data-a="0"></button></div>`;
  d.querySelector('h5').textContent = t('skill_offer', 'Похоже на повторяемую задачу');
  d.querySelector('p').textContent = payload.description || payload.name || '';
  d.querySelector('pre').textContent = (payload.preview || '').slice(0, 800);
  const [yes, no] = d.querySelectorAll('button');
  yes.textContent = t('save_skill', 'сохранить скилл');
  no.textContent = t('later', 'не сейчас');
  yes.onclick = async () => {
    await api(`/api/proposals/${payload.id}/accept`, { method: 'POST', body: {} });
    d.innerHTML = `<p class="hint">${esc(t('saved', 'скилл сохранён'))}</p>`;
    await refreshBoot();
  };
  no.onclick = async () => {
    await api(`/api/proposals/${payload.id}/reject`, { method: 'POST', body: {} });
    d.remove();
  };
  return d;
}

async function refreshChats() {
  const chats = await api('/api/chats?project=' + encodeURIComponent(S.project?.id || ''));
  S.boot.chats = [...chats, ...S.boot.chats.filter((c) => c.project_id !== S.project?.id)];
  renderChats();
}

/* ---------- views ---------- */
function openView(name) {
  S.view = name;
  $$('.view').forEach((v) => v.classList.toggle('active', v.id === 'view-' + name));
  $$('.foot-btn').forEach((b) => b.classList.toggle('active', b.dataset.view === name));
  if (name === 'skills') loadSkills();
  if (name === 'memory') loadMemory();
  if (name === 'logs') { loadLogs(); loadGiga(); }
  if (name === 'settings') loadSettings();
  localStorage.setItem('stick.view', name);
}

async function loadSkills() {
  const list = await api('/api/skills');
  const box = $('#skills-list');
  box.innerHTML = '';
  if (!list.length) { box.innerHTML = `<p class="hint">${esc(t('no_skills', 'Пока нет скиллов. Агент предложит сохранить первый после задачи с инструментами.'))}</p>`; return; }
  for (const s of list) {
    const el = document.createElement('div');
    el.className = 'item';
    el.innerHTML = `<div class="item-main"><div class="item-title"></div><div class="item-desc"></div><div class="item-meta"></div></div>
      <div class="item-actions"><button class="ghost" data-a="read">md</button><button class="ghost danger" data-a="del">×</button></div>`;
    el.querySelector('.item-title').textContent = s.name;
    el.querySelector('.item-desc').textContent = s.description || '';
    el.querySelector('.item-meta').textContent = `${s.path} · использован ${s.uses}×`;
    el.querySelector('[data-a=read]').onclick = () => openSkill(s);
    el.querySelector('[data-a=del]').onclick = async () => {
      if (!confirm(t('confirm_del', 'Удалить скилл?'))) return;
      await api('/api/skills/' + s.id, { method: 'DELETE' });
      loadSkills();
    };
    box.appendChild(el);
  }
}

async function openSkill(s) {
  const text = await api('/api/skills/' + s.id + '/file').catch(() => '');
  modal(t('skill', 'скилл') + ': ' + s.name, `<pre class="logbox mono" style="max-height:60vh">${esc(text)}</pre>`, []);
}

async function loadMemory() {
  const rows = await api('/api/memory');
  $('#mem-count').textContent = rows.length + ' ' + t('entries', 'записей');
  const box = $('#mem-list');
  box.innerHTML = '';
  for (const m of rows) {
    const el = document.createElement('div');
    el.className = 'item';
    el.innerHTML = `<div class="item-main"><div class="item-desc"></div><div class="item-meta"></div></div>
      <div class="item-actions"><button class="ghost danger">×</button></div>`;
    el.querySelector('.item-desc').textContent = m.text;
    el.querySelector('.item-meta').textContent = `${m.kind} · ${m.created_at || ''}`;
    el.querySelector('button').onclick = async () => {
      await api('/api/memory/' + m.id, { method: 'DELETE' });
      loadMemory();
    };
    box.appendChild(el);
  }
}

let liveTimer = null;
async function loadLogs() {
  const level = $('#log-level').value;
  const mode = $('#log-mode').value;
  const q = encodeURIComponent($('#log-q').value.trim());
  const rows = await api(`/api/logs?level=${level}&q=${q}&limit=300`);
  const box = $('#log-box');
  box.innerHTML = '';
  for (const r of rows) {
    const row = document.createElement('div');
    row.className = 'logrow';
    let payload = r.payload || '';
    if (mode !== 'json') {
      try {
        const obj = JSON.parse(payload);
        payload = mode === 'verbose' ? JSON.stringify(obj, null, 1) : Object.entries(obj)
          .map(([k, v]) => `${k}=${String(typeof v === 'object' ? JSON.stringify(v) : v).slice(0, 80)}`).join('  ');
      } catch { /* keep */ }
    }
    row.innerHTML = `<span class="t">${esc((r.ts || '').slice(11))}</span><span class="l ${esc(r.level)}">${esc(r.level)}</span>
      <span class="e">${esc(r.event)}</span><span class="p">${esc(payload).slice(0, mode === 'json' ? 4000 : 400)}</span>`;
    box.appendChild(row);
  }
  if ($('#log-live').checked) {
    clearTimeout(liveTimer);
    liveTimer = setTimeout(loadLogs, 2500);
  }
}

async function loadGiga() {
  const st = await api('/api/gigachat/status');
  $('#giga-state').textContent = st.running ? 'работает :8090' : (st.port ? 'порт занят' : 'остановлен');
  const log = await api('/api/gigachat/log?lines=120').catch(() => '');
  const el = $('#giga-log');
  el.textContent = log || t('no_log', 'лог пуст');
  el.scrollTop = el.scrollHeight;
}

async function loadSettings() {
  const b = S.boot;
  $('#set-name').value = b.settings.agent_name || '';
  $('#set-hue').value = b.settings.hue || 152;
  $('#hue-val').value = b.settings.hue || 152;
  $('#set-theme').value = b.settings.theme || 'dark';
  $('#storage-info').textContent = `${b.root} · база ${b.data_size || '—'}`;
  const sel = $('#set-provider');
  sel.innerHTML = '';
  for (const p of S.providers) {
    const o = document.createElement('option');
    o.value = p.name; o.textContent = p.label || p.name;
    if (p.name === b.settings.default_provider) o.selected = true;
    sel.appendChild(o);
  }
  const langSel = $('#set-lang');
  langSel.innerHTML = '';
  for (const l of b.languages || ['ru', 'en']) {
    const o = document.createElement('option');
    o.value = l; o.textContent = l;
    if (l === (b.settings.lang || 'ru')) o.selected = true;
    langSel.appendChild(o);
  }
  const providersBox = $('#providers');
  providersBox.innerHTML = '';
  for (const p of S.providers) {
    const el = document.createElement('div');
    el.className = 'prov';
    el.innerHTML = `<div class="name"></div><input class="input" data-k="base_url" placeholder="base_url">
      <input class="input" data-k="api_key" type="password" placeholder="api key"><button class="ghost" data-k="save"></button>`;
    el.querySelector('.name').innerHTML = `${esc(p.label || p.name)}<small>${esc(p.kind)}${p.has_key ? ' · ключ есть' : ''}</small>`;
    el.querySelector('[data-k=base_url]').value = p.base_url || '';
    el.querySelector('[data-k=api_key]').placeholder = p.has_key ? 'ключ сохранён' : 'api key';
    el.querySelector('[data-k=save]').textContent = t('save', 'сохранить');
    el.querySelector('[data-k=save]').onclick = async () => {
      const body = { base_url: el.querySelector('[data-k=base_url]').value.trim() };
      const key = el.querySelector('[data-k=api_key]').value.trim();
      if (key) body.api_key = key;
      await api('/api/providers/' + p.name, { method: 'PATCH', body });
      el.querySelector('[data-k=api_key]').value = '';
      await refreshBoot();
      loadSettings();
    };
    providersBox.appendChild(el);
  }
  $('#giga-creds').placeholder = b.giga_creds ? 'сохранено' : 'base64 client_id:secret';
}

async function refreshBoot() {
  const boot = await api('/api/bootstrap');
  S.boot = boot;
  S.providers = boot.providers;
  for (const p of S.providers) {
    if (p.models && p.models.length) S.models[p.name] = p.models;
  }
}

/* ---------- modal ---------- */
function modal(title, html, buttons = []) {
  const wrap = $('#modal');
  const form = $('#modal-form');
  form.innerHTML = `<h4>${esc(title)}</h4><div class="modal-body">${html}</div>
    <div class="row">${buttons.map((b, i) => `<button type="button" class="ghost ${b.primary ? 'primary' : ''}" data-i="${i}">${esc(b.label)}</button>`).join('')}</div>`;
  wrap.hidden = false;
  form.querySelectorAll('[data-i]').forEach((btn) => {
    btn.onclick = () => {
      const spec = buttons[+btn.dataset.i];
      if (spec.onClick && spec.onClick(form, wrap) === false) return;
      wrap.hidden = true;
    };
  });
  form.querySelector('.row')?.lastElementChild?.focus?.();
  return { form, wrap };
}

function closeModal() { $('#modal').hidden = true; }

function projectModal(p = null) {
  const isNew = !p;
  const { form, wrap } = modal(isNew ? t('new_project', 'новый проект') : (p.name || 'проект'), `
    <label>${esc(t('name', 'название'))}<input class="input" name="name" value="${esc(p?.name || '')}"></label>
    <label>${esc(t('folder', 'папка'))}<input class="input" name="folder" value="${esc(p?.folder || '')}" placeholder="C:\\work"></label>
    <label class="toggle" style="flex-direction:row"><input type="checkbox" name="full_access" ${p?.full_access ? 'checked' : ''}><span></span>${esc(t('full_access', 'полный доступ (запись и shell)'))}</label>
    ${isNew ? '' : `<div class="row" style="justify-content:flex-start">
      <button type="button" class="ghost danger" data-del-project="1">${esc(t('delete_project', 'удалить проект'))}</button>
    </div>`}
  `, [
    { label: t('cancel', 'отмена'), onClick: () => closeModal() },
    {
      label: t('save', 'сохранить'), primary: true, onClick: async () => {
        const f = form.elements;
        const data = {
          name: f.namedItem('name').value.trim() || 'Проект',
          folder: f.namedItem('folder').value.trim(),
          full_access: f.namedItem('full_access').checked,
        };
        if (isNew) {
          const created = await api('/api/projects', { method: 'POST', body: data });
          S.boot.projects.push(created);
          await selectProject(created.id);
        } else {
          await api('/api/projects/' + p.id, { method: 'PATCH', body: data });
          Object.assign(p, data);
          S.project = p;
          renderProjects(); updateTopbar();
        }
        closeModal();
      }
    },
  ]);
  wrap.hidden = false;
  const delBtn = form.querySelector('[data-del-project]');
  if (delBtn) {
    delBtn.onclick = async () => {
      const count = chatsOf(p.id).length;
      const question = count
        ? `Удалить проект «${p.name}» и ${count} чат(ов) в нём безвозвратно?`
        : `Удалить проект «${p.name}» безвозвратно?`;
      if (!confirm(question)) return;
      await api('/api/projects/' + p.id, { method: 'DELETE' });
      S.boot.projects = S.boot.projects.filter((x) => x.id !== p.id);
      S.boot.chats = S.boot.chats.filter((x) => x.project_id !== p.id);
      closeModal();
      if (S.project && S.project.id === p.id) {
        const next = S.boot.projects[0] || null;
        if (next) {
          await selectProject(next.id);
        } else {
          S.project = null; S.chat = null; S.messages = [];
          localStorage.removeItem('stick.project');
          renderProjects(); renderChats(); renderThread(); updateTopbar();
        }
      } else {
        renderProjects(); renderChats(); updateTopbar();
      }
    };
  }
  form.querySelector('input[name=name]').focus();
}

function chatMenu(c, anchor) {
  const { form } = modal(c.title || 'чат', `
    <label>${esc(t('name', 'название'))}<input class="input" name="title" value="${esc(c.title || '')}"></label>
    <div class="row" style="justify-content:flex-start">
      <button type="button" class="ghost" data-arch="1">${esc(t('archive', 'архивировать'))}</button>
      <button type="button" class="ghost danger" data-del="1">${esc(t('delete', 'удалить'))}</button>
    </div>`, [
    { label: t('cancel', 'отмена') },
    {
      label: t('save', 'сохранить'), primary: true, onClick: async () => {
        const title = form.elements.namedItem('title').value.trim();
        if (title) await api('/api/chats/' + c.id, { method: 'PATCH', body: { title } });
        S.boot.chats = S.boot.chats.map((x) => (x.id === c.id ? { ...x, title } : x));
        if (S.chat?.id === c.id) { S.chat.title = title; $('#title').textContent = title; }
        renderChats();
        closeModal();
      }
    },
  ]);
  form.querySelector('[data-arch]').onclick = async () => {
    await api('/api/chats/' + c.id, { method: 'PATCH', body: { archived: 1 } });
    S.boot.chats = S.boot.chats.filter((x) => x.id !== c.id);
    if (S.chat?.id === c.id) { S.chat = null; renderThread(); }
    renderChats(); $('#title').textContent = S.project?.name || '—';
    closeModal();
  };
  form.querySelector('[data-del]').onclick = async () => {
    if (!confirm(t('confirm_del', 'Удалить безвозвратно?'))) return;
    await api('/api/chats/' + c.id, { method: 'DELETE' });
    S.boot.chats = S.boot.chats.filter((x) => x.id !== c.id);
    if (S.chat?.id === c.id) { S.chat = null; S.messages = []; renderThread(); }
    renderChats(); closeModal();
  };
}

function langGuide() {
  const guide = `# Языковой пакет для стика

1. Скопируй \`app/static/i18n/ru.json\` в \`app/static/i18n/<код>.json\` (например de.json, uk.json).
2. Переведи значения, не трогая ключи. Ключи — это идентификаторы, они должны остаться такими же.
3. Не добавляй и не удаляй ключи: если ключа нет, интерфейс покажет русский текст.
4. Перезагрузи приложение — язык появится в списке настроек.

Промпт для любой ИИ, который сделает пакет за тебя:

«Вот JSON языкового пакета интерфейса. Переведи все значения на <язык>, сохрани ключи,
порядок и плейсхолдеры без изменений. Верни только валидный JSON без комментариев и без markdown-обёртки.»
`;
  const { form } = modal('языки', `<pre class="logbox mono" style="max-height:52vh">${esc(guide)}</pre>`, [
    {
      label: 'скопировать промпт', primary: true, onClick: () => {
        navigator.clipboard?.writeText('Вот JSON языкового пакета интерфейса. Переведи все значения на <язык>, сохрани ключи, порядок и плейсхолдеры без изменений. Верни только валидный JSON без комментариев.');
      }
    },
    { label: t('close', 'закрыть'), onClick: () => closeModal() },
  ]);
  form.querySelectorAll('[data-i]').forEach((b) => { b.type = 'button'; });
}

/* ---------- composer ---------- */
function autosize(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 220) + 'px';
}

/* ---------- wiring ---------- */
function wire() {
  $('#composer').onsubmit = (e) => {
    e.preventDefault();
    if (S.busy) { stopGeneration(); return; }
    send();
  };
  $('#input').oninput = (e) => autosize(e.target);
  setBusy(false);   // кнопка не должна остаться «мёртвой» после аварийного хода прошлой сессии
  const ctxBtn = $('#ctx');
  if (ctxBtn) ctxBtn.onclick = () => compressContext();
  $('#input').onkeydown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  };
  $('#add-project').onclick = () => projectModal(null);
  $('#add-chat').onclick = async () => {
    if (!S.project) return;
    const chat = await api('/api/chats', { method: 'POST', body: { project_id: S.project.id } });
    S.boot.chats.unshift(chat);
    await openChat(chat.id);
  };
  $('#project-chip').onclick = () => projectModal(S.project);
  $$('.foot-btn').forEach((b) => { b.onclick = () => openView(b.dataset.view); });
  $('#skills-reindex').onclick = async () => { await api('/api/skills/reindex', { method: 'POST', body: {} }); loadSkills(); };
  $('#mem-form').onsubmit = async (e) => {
    e.preventDefault();
    const text = $('#mem-input').value.trim();
    if (!text) return;
    await api('/api/memory', { method: 'POST', body: { text, kind: $('#mem-kind').value } });
    $('#mem-input').value = '';
    loadMemory();
  };
  $('#log-level').onchange = loadLogs;
  $('#log-mode').onchange = loadLogs;
  $('#log-q').oninput = () => { clearTimeout(liveTimer); liveTimer = setTimeout(loadLogs, 350); };
  $('#log-live').onchange = loadLogs;
  $('#giga-start').onclick = async () => {
    const r = await api('/api/gigachat/start', { method: 'POST', body: {} });
    alert(r.ok ? 'gpt2giga запущен' : 'ошибка: ' + (r.error || '') + '\n\n' + (r.log || ''));
    loadGiga();
  };
  $('#giga-stop').onclick = async () => { await api('/api/gigachat/stop', { method: 'POST', body: {} }); loadGiga(); };
  $('#set-theme').onchange = async (e) => {
    applyTheme(e.target.value, +$('#set-hue').value);
    await api('/api/settings', { method: 'POST', body: { theme: e.target.value } });
  };
  $('#set-hue').oninput = async (e) => {
    applyTheme($('#set-theme').value, +e.target.value);
    clearTimeout(window.__hue);
    window.__hue = setTimeout(() => api('/api/settings', { method: 'POST', body: { hue: e.target.value } }), 250);
  };
  $('#set-lang').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { lang: e.target.value } });
    await loadLang(e.target.value);
  };
  $('#lang-guide').onclick = langGuide;
  $('#set-name').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { agent_name: e.target.value.trim() || 'Стик' } });
    S.boot.settings.agent_name = e.target.value.trim() || 'Стик';
  };
  $('#set-provider').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { default_provider: e.target.value } });
  };
  $('#giga-save').onclick = async () => {
    const creds = $('#giga-creds').value.trim();
    const scope = $('#giga-scope').value;
    const body = { credentials: creds, scope, model: 'GigaChat-2-Max' };
    const r = await api('/api/gigachat/start', { method: 'POST', body });
    S.boot.giga_creds = true;
    alert(r.ok ? 'креды сохранены, gpt2giga работает' : 'креды сохранены, но запуск не удался: ' + (r.error || ''));
    loadSettings();
  };
  $('#giga-boot').onclick = async () => {
    const r = await api('/api/gigachat/start', { method: 'POST', body: {} });
    alert(r.ok ? 'gpt2giga работает на :8090' : 'ошибка: ' + (r.error || '') + '\n\n' + (r.log || ''));
  };
  $('#open-data').onclick = () => api('/api/open-data', { method: 'POST', body: {} });
  $('#shutdown').onclick = async () => {
    if (!confirm(t('confirm_exit', 'Остановить сервер? Окно можно закрыть.'))) return;
    await api('/api/shutdown', { method: 'POST', body: {} });
  };
  $('#modal').onclick = (e) => { if (e.target.id === 'modal') closeModal(); };
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });
  window.addEventListener('beforeunload', () => { if (S.busy) return undefined; return undefined; });
}

/* ---------- boot ---------- */
async function boot() {
  wire();
  S.boot = await api('/api/bootstrap');
  S.providers = S.boot.providers;
  S.lang = S.boot.settings.lang || 'ru';
  applyTheme(S.boot.settings.theme || 'dark', +(S.boot.settings.hue || 152));
  await loadLang(S.lang);
  $('#ver').textContent = 'v' + S.boot.version;
  renderProjects();

  for (const p of S.providers) {
    if (p.models && p.models.length) S.models[p.name] = p.models.slice();
  }

  for (const p of S.providers) {
    if (!p.enabled) continue;
    api(`/api/providers/${p.name}/models`).then((r) => {
      if (!r.models || !r.models.length) return;
      const live = r.models.filter((m) => !/embedding|embed|rerank/i.test(m));
      S.models[p.name] = [...new Set([...(S.models[p.name] || []), ...live])].slice(0, 60);
      renderModelSelect();
    }).catch(() => {});
  }

  const lastProject = localStorage.getItem('stick.project') || S.boot.projects[0]?.id;
  if (lastProject) await selectProject(lastProject);
  const lastView = localStorage.getItem('stick.view');
  if (lastView && lastView !== 'chat') openView(lastView);
  openView(lastView || 'chat');
}

// картинка не нашлась (404) — показываем пометку вместо битой иконки
document.addEventListener('error', (e) => {
  const img = e.target;
  if (!img || !img.classList || !img.classList.contains('msg-img')) return;
  const box = document.createElement('span');
  box.className = 'img-miss';
  box.textContent = 'файл не найден: ' + (img.getAttribute('alt') || '');
  (img.closest('.img-link') || img).replaceWith(box);
}, true);

boot().catch((err) => {
  document.body.innerHTML = `<pre style="padding:24px;color:#d97a6e">ошибка запуска: ${esc(err.message || err)}</pre>`;
});
