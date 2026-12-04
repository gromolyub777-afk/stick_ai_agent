'use strict';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const S = {
  boot: null, project: null, chat: null, messages: [], busy: false,
  view: 'chat', i18n: {}, lang: 'ru', providers: [], models: {}, proposals: [],
};
// мост к React-острову чата; он читает проект/чат и рендерит ленту сам
window.STICK = { state: S, md, enhance };
window.StickShell = {
  refreshRail() { renderChats(); renderProjects(); updateTopbar(); },
  newProject() { projectModal(null); },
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

/* ---------- appearance: тема, оттенок, паттерн, маскот ---------- */
const PATTERN_SVG = {
  diagonal: (c) => `<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22"><path d="M-6 6L6 -6M0 22L22 0M16 28L28 16" fill="none" stroke="${c}" stroke-opacity=".12" stroke-width="1"/></svg>`,
  dots: (c) => `<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18"><circle cx="4" cy="4" r="1.15" fill="${c}" fill-opacity=".11"/><circle cx="13" cy="13" r="1.15" fill="${c}" fill-opacity=".11"/></svg>`,
  diamonds: (c) => `<svg xmlns="http://www.w3.org/2000/svg" width="26" height="26"><path d="M13 2L24 13L13 24L2 13Z" fill="none" stroke="${c}" stroke-opacity=".12" stroke-width="1"/></svg>`,
};
const PATTERN_SIZE = { diagonal: '22px 22px', dots: '18px 18px', diamonds: '26px 26px' };
const ACCENT_HUES = [92, 187, 38, 8, 265];
const appearance = { theme: 'light', hue: 221, pattern: 'none', mascot: true };

function accentColor(hue) {
  return `hsl(${hue} 72% 58%)`;
}

function applyAppearance(next = {}) {
  Object.assign(appearance, next);
  const root = document.documentElement;
  const hue = +appearance.hue || 221;
  const pattern = PATTERN_SVG[appearance.pattern] ? appearance.pattern : 'none';
  const mascot = appearance.mascot !== false && appearance.mascot !== '0' && appearance.mascot !== 0;
  root.dataset.theme = appearance.theme === 'light' ? 'light' : 'dark';
  root.dataset.pattern = pattern;
  root.dataset.mascot = mascot ? 'on' : 'off';
  root.style.setProperty('--h', hue);
  if (pattern === 'none') {
    root.style.setProperty('--chat-pattern', 'none');
    root.style.setProperty('--chat-pattern-size', 'auto');
  } else {
    const svg = PATTERN_SVG[pattern](accentColor(hue));
    root.style.setProperty('--chat-pattern', `url("data:image/svg+xml,${encodeURIComponent(svg)}")`);
    root.style.setProperty('--chat-pattern-size', PATTERN_SIZE[pattern]);
  }
  // синхронизация контролов в «Настройки → Вид»
  const themeSel = $('#set-theme'); if (themeSel) themeSel.value = root.dataset.theme;
  const hueRange = $('#set-hue'); if (hueRange) hueRange.value = hue;
  const hueOut = $('#hue-val'); if (hueOut) hueOut.value = hue;
  for (const b of $$('#accent-presets [data-hue]')) {
    const on = +b.dataset.hue === hue;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  }
  for (const b of $$('#set-pattern [data-pattern]')) {
    const on = b.dataset.pattern === pattern;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  }
  const box = $('#set-mascot'); if (box) box.checked = mascot;
  window.dispatchEvent(new CustomEvent('stick:appearance', { detail: { ...appearance } }));
}

function applyTheme(theme, hue) {
  applyAppearance({ theme, hue });
}

function saveAppearance(body) {
  api('/api/settings', { method: 'POST', body }).catch(() => {});
}

/* ---------- markdown ---------- */
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function md(src) {
  const blocks = [];
  let s = String(src ?? '').replace(/```([\w+#-]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    const language = (lang || 'text').toLowerCase();
    blocks.push(`<pre class="code" data-lang="${esc(language)}"><code>${esc(code.replace(/\n$/, ''))}</code></pre>`);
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
  // simple pipe tables: | a | b |  /  |---|---|
  s = s.replace(/^\|(.+)\|\s*\n\|[\s:|-]+\|\s*\n((?:\|.*\|\s*\n?)*)/gm, (_, head, body) => {
    const th = lineCells(head, 'th');
    const rows = body.split('\n').filter((l) => l.trim().startsWith('|'))
      .map((l) => `<tr>${lineCells(l, 'td')}</tr>`).join('');
    return `<table><thead><tr>${th}</tr></thead><tbody>${rows}</tbody></table>`;
  });
  s = s.split(/\n{2,}/).map((p) => {
    const trimmed = p.trim();
    if (!trimmed) return '';
    if (/^<(h3|ul|pre|blockquote|table|\u0000)/.test(trimmed)) return trimmed;
    return '<p>' + trimmed.replace(/\n/g, '<br>') + '</p>';
  }).join('\n');
  s = s.replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[+i]);
  return s;
}

function lineCells(line, tag) {
  const parts = line.split('|');
  if (!parts[0].trim()) parts.shift();
  if (parts.length && !parts[parts.length - 1].trim()) parts.pop();
  return parts.map((c) => `<${tag}>${c.trim()}</${tag}>`).join('');
}

/* ---------- code blocks: highlight, copy, collapse ---------- */
const KEYWORDS = /\b(?:const|let|var|function|return|if|else|elif|for|while|do|switch|case|break|continue|new|class|extends|import|from|export|default|async|await|try|catch|finally|throw|typeof|instanceof|in|of|null|undefined|True|False|None|def|lambda|with|as|pass|raise|yield|self|print|SELECT|FROM|WHERE|INSERT|UPDATE|DELETE|JOIN|GROUP|ORDER|LIMIT|CREATE|TABLE|begin|end|then|fi|done|echo|export|local|set|cd|mkdir|rm|cp|mv)\b/;
const LITERALS = /\b(?:true|false|null|undefined|True|False|None)\b/g;

function paintCode(codeEl) {
  const lang = (codeEl.parentElement?.dataset.lang || 'text').toLowerCase();
  const known = /^(js|javascript|ts|typescript|jsx|tsx|json|py|python|sh|bash|shell|zsh|ps1|powershell|sql|html|xml|css|yaml|yml|md|markdown|diff|text|txt)$/.test(lang);
  if (!known || lang === 'text' || lang === 'txt') return;
  const raw = codeEl.textContent;
  if (!raw || raw.length > 120000) return;
  const rx = /(\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/|--[^\n]*)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|\b(?:const|let|var|function|return|if|else|elif|for|while|do|switch|case|break|continue|new|class|extends|import|from|export|default|async|await|try|catch|finally|throw|typeof|instanceof|null|undefined|True|False|None|def|lambda|with|as|pass|raise|yield|self|print|SELECT|FROM|WHERE|INSERT|UPDATE|DELETE|JOIN|GROUP|ORDER|LIMIT|CREATE|TABLE)\b|(\b\d+(?:\.\d+)?\b)/g;
  let out = '', last = 0, m;
  while ((m = rx.exec(raw))) {
    out += esc(raw.slice(last, m.index));
    const cls = m[1] ? 'tok-com' : m[2] ? 'tok-str' : m[3] ? 'tok-kw' : 'tok-num';
    out += `<span class="${cls}">${esc(m[0])}</span>`;
    last = m.index + m[0].length;
  }
  out += esc(raw.slice(last));
  codeEl.innerHTML = out;
}

function enhance(root) {
  for (const pre of root.querySelectorAll('pre.code')) {
    if (pre.dataset.ready) continue;
    pre.dataset.ready = '1';
    const codeEl = pre.querySelector('code');
    if (codeEl) paintCode(codeEl);
    const bar = document.createElement('div');
    bar.className = 'code-bar';
    const lang = pre.dataset.lang || 'code';
    const tag = document.createElement('span');
    tag.className = 'code-lang';
    tag.textContent = lang;
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'code-copy';
    copy.textContent = t('copy', 'копировать');
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(codeEl?.innerText || '');
        copy.textContent = t('copied', 'скопировано');
      } catch {
        const range = document.createRange();
        range.selectNodeContents(codeEl);
        const sel = getSelection();
        sel.removeAllRanges(); sel.addRange(range);
        copy.textContent = t('copy_manual', 'Ctrl+C');
      }
      setTimeout(() => { copy.textContent = t('copy', 'копировать'); }, 1600);
    };
    bar.append(tag, copy);
    pre.prepend(bar);
    const lines = (codeEl?.textContent || '').split('\n').length;
    if (lines > 28) {
      pre.classList.add('code-long');
      const toggle = document.createElement('button');
      toggle.type = 'button';
      toggle.className = 'code-toggle';
      toggle.textContent = t('expand', 'развернуть') + ` · ${lines}`;
      toggle.onclick = () => {
        const open = pre.classList.toggle('code-open');
        toggle.textContent = open ? t('collapse', 'свернуть') : t('expand', 'развернуть') + ` · ${lines}`;
      };
      bar.appendChild(toggle);
    }
  }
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
  if (!S.project) localStorage.removeItem('stick.project');
  S.chat = null;
  renderProjects(); renderChats();
  updateTopbar();
  const chats = chatsOf(id);
  if (chats.length) await openChat(chats[0].id);
  else {
    openView('chat');
    window.__pendingChat = { chat: null, project: S.project };
    window.StickChat?.open(null, S.project);
  }
  localStorage.setItem('stick.project', id);
}

/* ---------- chat ---------- */
async function openChat(id) {
  const chat = S.boot.chats.find((c) => c.id === id) || { id, title: 'чат' };
  S.chat = chat;
  localStorage.setItem('stick.chat', id);
  renderChats(); updateTopbar(); openView('chat');
  // ленту, композер, вложения, агентов и дерево субагентов рисует React
  window.__pendingChat = { chat, project: S.project };
  window.StickChat?.open(chat, S.project);
}

function updateTopbar() {
  $('#title').textContent = S.chat?.title || S.project?.name || '—';
  const chip = $('#project-chip');
  const folder = S.project?.folder || '';
  const parts = folder.split(/[\\/]/).filter(Boolean);
  chip.textContent = folder ? (parts.length > 2 ? '…\\' + parts.slice(-2).join('\\') : folder) : 'папка не задана';
  chip.title = folder;
  // «полный доступ» и модель — в шапке React-чата; топбар показывает только имя и папку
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
      <span class="e">${esc(r.event)}</span><span class="p">${esc(payload.slice(0, mode === 'json' ? 4000 : 400))}</span>`;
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
  // внешний вид НЕ переприменяем: тема уже стоит на <html>, а смена вкладки
  // не должна её трогать (был баг: вход в настройки тонировал интерфейс заново).
  const root = document.documentElement;
  const themeNow = root.dataset.theme === 'light' ? 'light' : 'dark';
  const hueNow = (getComputedStyle(root).getPropertyValue('--h') || '').trim() || '221';
  const patNow = root.dataset.pattern || 'none';
  const mascotNow = root.dataset.mascot !== 'off';
  $('#set-theme').value = themeNow;
  $('#set-hue').value = hueNow;
  $('#hue-val').value = hueNow;
  for (const b of $$('#accent-presets [data-hue]')) {
    const on = +b.dataset.hue === +hueNow;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  }
  for (const b of $$('#set-pattern [data-pattern]')) {
    const on = b.dataset.pattern === patNow;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  }
  $('#set-mascot').checked = mascotNow;
  $('#set-subagents-mode').value = b.settings.subagents_mode || 'main';
  $('#set-subagents-limit').value = b.settings.subagents_limit || 4;
  $('#set-subagents-timeout').value = b.settings.subagents_timeout || 180;
  $('#set-subagents-write').checked = b.settings.subagents_write === '1';
  $('#set-attach-any').checked = b.settings.attach_allow_any !== '0';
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
          renderProjects(); renderChats(); updateTopbar();
  window.StickChat?.open(S.chat, S.project);
          window.StickChat?.open(null, null);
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
    if (S.chat?.id === c.id) {
      S.chat = null; window.StickChat?.open(null, S.project);
      window.StickChat?.open(null, S.project);
    }
    renderChats(); $('#title').textContent = S.project?.name || '-';
    closeModal();
  };
  form.querySelector('[data-del]').onclick = async () => {
    if (!confirm(t('confirm_del', 'Удалить безвозвратно?'))) return;
    await api('/api/chats/' + c.id, { method: 'DELETE' });
    S.boot.chats = S.boot.chats.filter((x) => x.id !== c.id);
    if (S.chat?.id === c.id) {
      S.chat = null; window.StickChat?.open(null, S.project);
      window.StickChat?.open(null, S.project);
    }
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

/* ---------- wiring ---------- */
function wire() {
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
    saveAppearance({ theme: e.target.value });
  };
  $('#set-hue').oninput = (e) => {
    applyAppearance({ theme: $('#set-theme').value, hue: +e.target.value });
    clearTimeout(window.__hue);
    window.__hue = setTimeout(() => saveAppearance({ hue: +e.target.value }), 250);
  };
  for (const b of $$('#accent-presets [data-hue]')) {
    b.onclick = () => {
      const hue = +b.dataset.hue;
      applyAppearance({ hue });
      saveAppearance({ hue });
    };
  }
  for (const b of $$('#set-pattern [data-pattern]')) {
    b.onclick = () => {
      applyAppearance({ pattern: b.dataset.pattern });
      saveAppearance({ pattern: b.dataset.pattern });
    };
  }
  $('#set-mascot').onchange = (e) => {
    applyAppearance({ mascot: e.target.checked });
    saveAppearance({ mascot: e.target.checked ? 1 : 0 });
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
  $('#set-subagents-mode').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { subagents_mode: e.target.value } });
  };
  $('#set-subagents-limit').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { subagents_limit: e.target.value } });
  };
  $('#set-subagents-timeout').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { subagents_timeout: e.target.value } });
  };
  $('#set-subagents-write').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { subagents_write: e.target.checked ? '1' : '0' } });
  };
  $('#set-attach-any').onchange = async (e) => {
    await api('/api/settings', { method: 'POST', body: { attach_allow_any: e.target.checked ? '1' : '0' } });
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
}

/* ---------- boot ---------- */
async function boot() {
  wire();
  S.boot = await api('/api/bootstrap');
  S.providers = S.boot.providers;
  S.lang = S.boot.settings.lang || 'ru';
  applyAppearance({
    theme: S.boot.settings.theme || 'light',
    hue: +(S.boot.settings.hue || 221),
    pattern: S.boot.settings.pattern || 'none',
    mascot: String(S.boot.settings.mascot ?? 1) !== '0',
  });
  await loadLang(S.lang);
  $('#ver').textContent = 'v' + S.boot.version;
  renderProjects();

  // списки моделей чата подтягивает сам React-чат (/api/providers/*/models)

  const lastProject = localStorage.getItem('stick.project') || S.boot.projects[0]?.id;
  if (lastProject) await selectProject(lastProject);
  const lastView = localStorage.getItem('stick.view');
  openView(lastView || 'chat');
}

// картинка не нашлась (404) — показываем пометку вместо битой иконки
document.addEventListener('error', (e) => {
  const img = e.target;
  if (!img || !img.classList) return;
  if (!img.classList.contains('msg-img') && !img.classList.contains('msg-image')) return;
  const box = document.createElement('span');
  box.className = 'img-miss';
  box.textContent = 'файл не найден: ' + (img.getAttribute('alt') || '');
  (img.closest('.img-link') || img).replaceWith(box);
}, true);

boot().catch((err) => {
  document.body.innerHTML = `<pre style="padding:24px;color:#d97a6e">ошибка запуска: ${esc(err.message || err)}</pre>`;
});
