/* Рабочее пространство: правая панель с вкладками, проводником и просмотрщиком.
   Без сборки и внешних библиотек — всё рисуется вручную, данные берутся из /api/ws/*. */
(() => {
  'use strict';
  if (window.__stickWS) return;
  window.__stickWS = true;

  const KEY = 'stick.ws.v2';
  const $ = (sel, root) => (root || document).querySelector(sel);
  const api = async (url, opts) => {
    const r = await fetch(url, opts);
    const txt = await r.text();
    let data;
    try { data = txt ? JSON.parse(txt) : {}; } catch (e) { data = { ok: false, error: txt.slice(0, 200) }; }
    if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
    return data;
  };
  const JSONH = { 'Content-Type': 'application/json' };
  const esc = s => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const fmtSize = n => {
    if (!n && n !== 0) return '';
    if (n < 1024) return n + ' Б';
    if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' КБ';
    return (n / 1048576).toFixed(1) + ' МБ';
  };
  const baseName = p => String(p || '').split(/[\\/]/).pop() || p;
  function plural(n, one, few, many) {
    const a = Math.abs(n) % 100, b = a % 10;
    if (a > 10 && a < 20) return many;
    if (b > 1 && b < 5) return few;
    if (b === 1) return one;
    return many;
  }

  const ICON = {
    chev: '<svg viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></svg>',
    folder: '<svg viewBox="0 0 24 24"><path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l2 2.5h9A1.5 1.5 0 0 1 21 10v8a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18z"/></svg>',
    file: '<svg viewBox="0 0 24 24"><path d="M14 3H7a1.6 1.6 0 0 0-1.6 1.6v14.8A1.6 1.6 0 0 0 7 21h10a1.6 1.6 0 0 0 1.6-1.6V7.6z"/><path d="M14 3v5h5"/></svg>',
    md: '<svg viewBox="0 0 24 24"><path d="M4 6h16v12H4z"/><path d="M7 15V9l2.4 3L12 9v6"/><path d="M16 9v4.5"/><path d="M14.4 12l1.6 2 1.6-2"/></svg>',
    code: '<svg viewBox="0 0 24 24"><path d="M9 7l-5 5 5 5"/><path d="M15 7l5 5-5 5"/></svg>',
    img: '<svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="8.5" cy="10" r="1.6"/><path d="M21 16l-5-5-6 6"/></svg>',
    pdf: '<svg viewBox="0 0 24 24"><path d="M14 3H7a1.6 1.6 0 0 0-1.6 1.6v14.8A1.6 1.6 0 0 0 7 21h10a1.6 1.6 0 0 0 1.6-1.6V7.6z"/><path d="M9 13h6M9 16h4"/></svg>',
    table: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 10v10M15 10v10"/></svg>',
    slide: '<svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="12" rx="2"/><path d="M12 17v3M9 20h6"/></svg>',
    draw: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="7" height="6" rx="1"/><rect x="14" y="14" width="7" height="6" rx="1"/><path d="M10 7h4v7"/></svg>',
    full: '<svg viewBox="0 0 24 24"><path d="M4 9V4h5M20 15v5h-5M15 4h5v5M9 20H4v-5"/></svg>',
    hide: '<svg viewBox="0 0 24 24"><path d="M14 6l-6 6 6 6"/></svg>',
    panel: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/></svg>',
    search: '<svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="6.5"/><path d="M16 16l4 4"/></svg>',
  };

  const state = {
    open: true, width: 560, full: false,
    tabs: [], active: null, seq: 1,
    tree: null, treePath: '', expanded: new Set(),
    query: '',
  };
  const cache = new Map(); // id -> HTMLElement (готовое тело вкладки)

  /* рельс-кнопка «файлы» живёт прямо в body: внутри #ws position:fixed считается
     от трансформированного предка, и кнопка уезжала бы вместе с панелью за экран */
  const rail = document.createElement('button');
  rail.className = 'ws-rail';
  rail.id = 'ws-rail';
  rail.type = 'button';
  rail.title = 'открыть рабочее пространство · Ctrl+Shift+E';
  rail.setAttribute('aria-label', 'открыть рабочее пространство');
  rail.innerHTML = `${ICON.panel}<span class="n">файлы</span>`;

  /* ---------- каркас ---------- */
  const aside = document.createElement('aside');
  aside.id = 'ws';
  aside.className = 'ws';
  aside.innerHTML = `
    <div class="ws-grip" id="ws-grip" title="потяните, чтобы изменить ширину"></div>
    <div class="ws-inner">
      <div class="ws-head">
        <div class="ws-ttl"><b>рабочее пространство</b><span id="ws-root">—</span></div>
        <div class="ws-acts">
          <button id="ws-full" title="во весь экран · Ctrl+Shift+F">${ICON.full}</button>
          <button id="ws-hide" title="убрать панель · Ctrl+Shift+E">${ICON.hide}</button>
        </div>
      </div>
      <div class="ws-tabs" id="ws-tabs"></div>
      <div class="ws-view" id="ws-view"></div>
      <div class="ws-foot"><span id="ws-count">0 вкладок</span><span class="right"><span id="ws-hint">Ctrl+W закрыть · Ctrl+Tab переключить</span></span></div>
    </div>`;
  document.body.appendChild(aside);
  document.body.appendChild(rail);

  const tabsEl = $('#ws-tabs', aside);
  const viewEl = $('#ws-view', aside);
  const rootEl = $('#ws-root', aside);
  const countEl = $('#ws-count', aside);

  const toastEl = document.createElement('div');
  toastEl.className = 'ws-toast';
  document.body.appendChild(toastEl);
  let toastT = 0;
  function toast(msg) {
    toastEl.textContent = msg;
    toastEl.classList.add('on');
    clearTimeout(toastT);
    toastT = setTimeout(() => toastEl.classList.remove('on'), 2200);
  }

  /* ---------- состояние ---------- */
  function save() {
    try {
      localStorage.setItem(KEY, JSON.stringify({
        open: state.open, width: state.width, full: state.full,
        active: state.active, treePath: state.treePath,
        expanded: [...state.expanded].slice(0, 400),
        tabs: state.tabs.map(t => ({ id: t.id, kind: t.kind, path: t.path, title: t.title, pinned: !!t.pinned })),
      }));
    } catch (e) { /* приватный режим — просто без сохранения */ }
  }
  function load() {
    let raw = null;
    try { raw = localStorage.getItem(KEY); } catch (e) { state.open = true; return; }
    if (!raw) { state.open = true; return; }
    try {
      const d = JSON.parse(raw);
      state.width = Math.max(340, Math.min(1400, Number(d.width) || 560));
      state.full = !!d.full;
      (Array.isArray(d.expanded) ? d.expanded : []).forEach(p => state.expanded.add(p));
      state.treePath = d.treePath || '';
      const tabs = (Array.isArray(d.tabs) ? d.tabs : [])
        .filter(t => t && t.kind && (t.kind === 'explorer' || t.kind === 'sandbox' || t.path))
        .map(t => ({ id: t.id || 't' + (state.seq++), kind: t.kind, path: t.path || '', title: t.title || baseName(t.path), pinned: !!t.pinned }));
      if (tabs.length) state.tabs = tabs;
      // счётчик id восстанавливаем из сохранённых вкладок, иначе новая вкладка
      // получает id уже существующей (f1) и ломает фокус/закрытие
      tabs.forEach(t => { const m = /^f(\d+)$/.exec(t.id || ''); if (m) state.seq = Math.max(state.seq, Number(m[1]) + 1); });
      const seen = new Set();
      tabs.forEach(t => { if (!t.id || seen.has(t.id)) t.id = 'f' + (state.seq++); seen.add(t.id); });
      state.active = tabs.some(t => t.id === d.active) ? d.active : (tabs[0] && tabs[0].id);
      state.open = !!d.open;
    } catch (e) { /* битое состояние — начинаем с проводника */ }
  }

  /* ---------- вкладки ---------- */
  function explorerTab() {
    return state.tabs.find(t => t.kind === 'explorer');
  }
  function ensureExplorer() {
    let t = explorerTab();
    if (!t) {
      t = { id: 'explorer', kind: 'explorer', path: '', title: 'проводник', pinned: true };
      state.tabs.unshift(t);
    }
    t.pinned = true;
    return t;
  }
  function ensureSandbox() {
    let t = state.tabs.find(x => x.kind === 'sandbox');
    if (!t) {
      t = { id: 'sandbox', kind: 'sandbox', path: '', title: 'песочница', pinned: true };
      state.tabs.splice(1, 0, t);
    }
    t.pinned = true;
    return t;
  }
  function openSandbox() {
    ensureSandbox();
    activate('sandbox', true);
  }

  function activeTab() {
    return state.tabs.find(t => t.id === state.active) || state.tabs[0];
  }

  function renderTabs() {
    tabsEl.innerHTML = '';
    ensureExplorer();
    state.tabs.forEach(t => {
      const b = document.createElement('div');
      b.className = 'ws-tab' + (t.id === state.active ? ' active' : '') + (t.pinned ? ' pinned' : '');
      b.dataset.id = t.id;
      b.title = t.kind === 'explorer' ? 'проводник проекта'
        : (t.kind === 'sandbox' ? 'песочница: python-скрипты' : t.path);
      const ic = t.kind === 'explorer' ? ICON.folder
        : (t.kind === 'sandbox' ? ICON.code : iconForExt(extOf(t.path)));
      b.innerHTML = `<span class="ti">${ic}</span><span class="tn">${esc(t.title)}</span>` +
        (t.pinned ? '' : '<button class="tx" title="закрыть (Ctrl+W)">×</button>');
      b.addEventListener('click', e => {
        if (e.target.closest('.tx')) { e.stopPropagation(); closeTab(t.id); return; }
        activate(t.id);
      });
      b.addEventListener('mousedown', e => {
        if (e.target.closest('.tx') || t.pinned) return;
        if (e.button !== 0) return;
        b.setAttribute('draggable', 'true');
      });
      b.addEventListener('dragstart', e => {
        dragId = t.id;
        b.classList.add('dragging');
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setData('text/plain', t.id); } catch (err) {}
      });
      b.addEventListener('dragend', () => { b.classList.remove('dragging'); clearDropMarks(); dragId = null; });
      b.addEventListener('dragover', e => {
        if (!dragId || dragId === t.id || t.pinned) return;
        e.preventDefault();
        const r = b.getBoundingClientRect();
        const after = (e.clientX - r.left) > r.width / 2;
        clearDropMarks();
        b.classList.add(after ? 'drop-right' : 'drop-left');
      });
      b.addEventListener('drop', e => {
        if (!dragId || dragId === t.id || t.pinned) return;
        e.preventDefault();
        const r = b.getBoundingClientRect();
        const after = (e.clientX - r.left) > r.width / 2;
        moveTab(dragId, t.id, after);
        clearDropMarks();
      });
      tabsEl.appendChild(b);
    });
    countEl.textContent = state.tabs.length + ' ' + plural(state.tabs.length, 'вкладка', 'вкладки', 'вкладок');
  }
  let dragId = null;
  function clearDropMarks() {
    tabsEl.querySelectorAll('.drop-left,.drop-right').forEach(n => n.classList.remove('drop-left', 'drop-right'));
  }
  function moveTab(fromId, toId, after) {
    const from = state.tabs.findIndex(t => t.id === fromId);
    const to = state.tabs.findIndex(t => t.id === toId);
    if (from < 0 || to < 0) return;
    const [tab] = state.tabs.splice(from, 1);
    let idx = state.tabs.findIndex(t => t.id === toId);
    state.tabs.splice(after ? idx + 1 : idx, 0, tab);
    renderTabs(); save();
  }

  function openFile(path, title) {
    const norm = String(path || '');
    const exist = state.tabs.find(t => t.kind === 'file' && t.path === norm);
    if (exist) { activate(exist.id); return exist; }
    let id = 'f' + (state.seq++);
    while (state.tabs.some(t => t.id === id)) id = 'f' + (state.seq++);
    const tab = { id, kind: 'file', path: norm, title: title || baseName(norm), pinned: false };
    const cur = state.tabs.findIndex(t => t.id === state.active);
    state.tabs.splice(cur >= 0 ? cur + 1 : state.tabs.length, 0, tab);
    activate(tab.id, true);
    return tab;
  }

  function closeTab(id) {
    const i = state.tabs.findIndex(t => t.id === id);
    if (i < 0) return;
    if (state.tabs[i].pinned) { toast('закреплённую вкладку закрыть нельзя'); return; }
    const wasActive = state.active === id;
    state.tabs.splice(i, 1);
    cache.delete(id);
    if (wasActive) {
      const next = state.tabs[i] || state.tabs[i - 1] || ensureExplorer();
      state.active = next.id;
    }
    renderTabs(); renderView(); save();
  }

  function activate(id, fresh) {
    if (state.active === id && !fresh) return;
    state.active = id;
    renderTabs();
    renderView();
    save();
    if (state.open === false) setOpen(true);
  }

  function cycle(dir) {
    if (state.tabs.length < 2) return;
    const i = state.tabs.findIndex(t => t.id === state.active);
    const n = (i + dir + state.tabs.length) % state.tabs.length;
    activate(state.tabs[n].id);
  }

  /* ---------- отрисовка тела ---------- */
  function renderView() {
    const t = activeTab();
    viewEl.innerHTML = '';
    if (!t) { viewEl.innerHTML = '<div class="ws-empty">нет открытых вкладок</div>'; return; }
    if (t.kind === 'explorer') { viewEl.appendChild(explorerPane()); return; }
    if (t.kind === 'sandbox') { viewEl.appendChild(sandboxPane()); return; }
    let body = cache.get(t.id);
    if (!body) {
      body = document.createElement('div');
      body.className = 'ws-file';
      cache.set(t.id, body);
      viewEl.appendChild(body);
      paintFile(body, t);
    } else {
      viewEl.appendChild(body);
    }
  }

  /* ---------- песочница ---------- */
  const SB_SAMPLE = [
    '# скрипт выполняется в отдельном каталоге: рядом с main.py только его файлы',
    'import json, math',
    '',
    'xs = [i / 10 for i in range(0, 101)]',
    'rows = [f"{x:.1f},{math.sin(x):.4f}" for x in xs]',
    'open("sin.csv", "w", encoding="utf-8").write("x,sin(x)\\n" + "\\n".join(rows))',
    'print("точек:", len(rows))',
    'print("π ≈", round(math.pi, 6))',
  ].join('\n');

  function sbEsc(t) {
    return String(t == null ? '' : t).replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
  }

  function sandboxPane() {
    const wrap = document.createElement('div');
    wrap.className = 'sb-wrap';
    wrap.innerHTML = `
      <div class="sb-head"><b>песочница</b><span>python · отдельный процесс · свой каталог · таймаут и обрезка вывода</span></div>
      <textarea class="sb-code" spellcheck="false" wrap="off"></textarea>
      <div class="sb-bar">
        <button class="sb-run">запустить <kbd>Ctrl+Enter</kbd></button>
        <select class="sb-to"><option value="5">5 с</option><option value="20" selected>20 с</option><option value="60">60 с</option></select>
        <button class="sb-clear" title="удалить старые прогоны">почистить</button>
        <span class="sb-msg"></span>
      </div>
      <pre class="sb-out"></pre>
      <div class="sb-files"></div>`;
    const code = $('.sb-code', wrap);
    const out = $('.sb-out', wrap);
    const files = $('.sb-files', wrap);
    const msg = $('.sb-msg', wrap);
    const runBtn = $('.sb-run', wrap);
    const toSel = $('.sb-to', wrap);
    let src = '';
    try { src = localStorage.getItem('stick.sandbox.code') || ''; } catch (e) {}
    code.value = src || SB_SAMPLE;
    code.addEventListener('input', () => {
      try { localStorage.setItem('stick.sandbox.code', code.value); } catch (e) {}
    });
    code.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); fire(); }
    });
    runBtn.addEventListener('click', fire);
    $('.sb-clear', wrap).addEventListener('click', () => {
      api('/api/sandbox/clear', { method: 'POST', headers: JSONH, body: JSON.stringify({}) }).then(() => {
        msg.textContent = 'старые прогоны удалены';
        files.innerHTML = '';
      }).catch(() => { msg.textContent = 'не удалось'; });
    });

    function renderFiles(list, runId) {
      files.innerHTML = '';
      if (!list || !list.length) return;
      const h = document.createElement('div');
      h.className = 'sb-fh';
      h.textContent = 'файлы прогона (' + list.length + ')';
      files.appendChild(h);
      list.forEach(f => {
        const b = document.createElement('button');
        b.className = 'sb-file';
        b.innerHTML = sbEsc(f.name) + '<i>' + (f.size < 1024 ? f.size + ' Б'
          : (f.size / 1024).toFixed(1) + ' КБ') + '</i>';
        b.addEventListener('click', () => {
          msg.textContent = f.name;
          api('/api/sandbox/file', { method: 'POST', headers: JSONH, body: JSON.stringify({ run_id: runId, name: f.name }) })
            .then(r => {
              if (!r || !r.ok) { out.textContent = 'не прочитать: ' + ((r && r.error) || 'ошибка'); return; }
              out.textContent = '--- ' + f.name + ' ---\n' + r.text.slice(0, 20000);
            })
            .catch(() => { out.textContent = 'не прочитать файл'; });
        });
        files.appendChild(b);
      });
    }

    function fire() {
      if (runBtn.disabled) return;
      runBtn.disabled = true;
      msg.textContent = 'выполняю…';
      out.textContent = '';
      files.innerHTML = '';
      const body = { code: code.value, timeout: Number(toSel.value) || 20 };
      api('/api/sandbox/run', { method: 'POST', headers: JSONH, body: JSON.stringify(body) })
        .then(r => {
          if (!r) throw new Error('пустой ответ');
          const parts = [];
          if (r.stdout) parts.push(r.stdout.replace(/\s+$/, ''));
          if (r.stderr) parts.push((parts.length ? '\n' : '') + '[stderr] ' + r.stderr.replace(/\s+$/, ''));
          if (!parts.length) parts.push(r.ok ? '(пусто: скрипт ничего не напечатал)' : '(нет вывода)');
          out.textContent = parts.join('');
          out.classList.toggle('err', !r.ok);
          msg.textContent = (r.ok ? 'готово' : 'код ' + r.code) + ' · ' + r.ms + ' мс' +
            (r.truncated ? ' · вывод обрезан' : '');
          renderFiles(r.files, r.run_id);
        })
        .catch(e => { msg.textContent = 'ошибка: ' + e.message; out.textContent = 'запрос не прошёл'; out.classList.add('err'); })
        .then(() => { runBtn.disabled = false; });
    }
    return wrap;
  }

  /* ---------- проводник ---------- */
  const EXT_ICON = {
    md: 'md', markdown: 'md', json: 'code', yaml: 'code', yml: 'code', js: 'code', ts: 'code',
    py: 'code', html: 'code', css: 'code', xml: 'code', drawio: 'draw', svg: 'draw',
    png: 'img', jpg: 'img', jpeg: 'img', gif: 'img', webp: 'img', pdf: 'pdf',
    docx: 'file', xlsx: 'table', pptx: 'slide', csv: 'table', mermaid: 'draw', mmd: 'draw', puml: 'draw',
  };
  const extOf = p => (String(p || '').match(/\.([a-z0-9]+)$/i) || [, ''])[1].toLowerCase();
  const iconForExt = ext => ICON[EXT_ICON[ext] || 'file'] || ICON.file;

  function explorerPane() {
    const box = document.createElement('div');
    box.className = 'ws-explorer';
    const find = document.createElement('div');
    find.className = 'ws-find';
    find.innerHTML = `<select id="ws-root-sel" title="папка проекта"></select>` +
      `<input id="ws-q" placeholder="найти файл или папку…" value="${esc(state.query)}" autocomplete="off">` +
      `<button id="ws-refresh" title="обновить дерево">обн.</button>`;
    const sel = $('#ws-root-sel', find);
    syncRootSelect(sel);
    sel.addEventListener('change', () => {
      state.treePath = sel.value;
      state.tree = null;
      loadTree(true);
    });
    const tree = document.createElement('div');
    tree.className = 'ws-tree';
    box.append(find, tree);

    const q = $('#ws-q', find);
    q.addEventListener('input', () => { state.query = q.value.trim(); paintTree(tree); });
    $('#ws-refresh', find).addEventListener('click', () => loadTree(true));
    paintTree(tree);
    if (!state.tree) loadTree(false, tree);
    return box;
  }

  function syncRootSelect(sel) {
    const box = sel || document.getElementById('ws-root-sel');
    if (!box) return;
    const rootsList = (state.tree && state.tree.roots) || [];
    const cur = (state.tree && state.tree.path) || state.treePath || '';
    box.innerHTML = '';
    rootsList.forEach(r => {
      const o = document.createElement('option');
      o.value = r.path;
      o.textContent = r.name;
      if (r.path === cur) o.selected = true;
      box.appendChild(o);
    });
  }

  async function loadTree(force, treeEl) {
    const el = treeEl || $('.ws-tree', viewEl);
    try {
      const url = '/api/ws/tree' + (state.treePath ? '?path=' + encodeURIComponent(state.treePath) : '');
      const data = await api(url);
      if (!data.ok) throw new Error(data.error || 'не удалось прочитать папку');
      state.tree = data;
      rootEl.textContent = data.path ? data.path : '—';
      if (state.treePath && state.treePath !== data.path) state.treePath = data.path;
      if (el) paintTree(el);
      syncRootSelect();
      save();
    } catch (e) {
      if (el) el.innerHTML = `<div class="ws-empty">${esc(e.message)}</div>`;
    }
  }

  function paintTree(tree) {
    const q = state.query.toLowerCase();
    tree.innerHTML = '';
    const nodes = (state.tree && state.tree.children) || [];
    if (!nodes.length) {
      tree.innerHTML = '<div class="ws-empty">папка пуста</div>';
      return;
    }
    const frag = document.createDocumentFragment();
    const walkInto = (host, list, depth) => {
      list.forEach(n => {
        const kids = n.children || [];
        const isDir = n.type === 'dir';
        const row = document.createElement('div');
        row.className = 'ws-row' + (state.expanded.has(n.path) ? ' open' : '');
        row.dataset.path = n.path;
        row.innerHTML =
          `<span class="car">${isDir ? ICON.chev : ''}</span>` +
          `<span class="ic">${isDir ? ICON.folder : iconForExt(n.ext)}</span>` +
          `<span class="nm">${esc(n.name)}</span>` +
          (isDir ? '' : `<span class="sz">${fmtSize(n.size)}</span>`);
        host.appendChild(row);
        row.addEventListener('click', e => {
          e.stopPropagation();
          if (isDir) {
            if (state.expanded.has(n.path)) state.expanded.delete(n.path);
            else state.expanded.add(n.path);
            paintTree(tree);
            save();
          } else {
            tree.querySelectorAll('.ws-row.sel').forEach(x => x.classList.remove('sel'));
            row.classList.add('sel');
            openFile(n.path, n.name);
          }
        });
        if (isDir && (state.expanded.has(n.path)) && kids.length) {
          const box = document.createElement('div');
          box.className = 'ws-children';
          host.appendChild(box);
          walkInto(box, kids, depth + 1);
        }
      });
    };
    walkInto(frag, nodes, 0);
    tree.appendChild(frag);
  }

  /* ---------- просмотрщик файла ---------- */
  function head(body, t, extra) {
    const h = document.createElement('div');
    h.className = 'ws-fhead';
    h.innerHTML = `<span class="fp">${esc(t.path)}</span><span class="tools"></span>`;
    if (extra) $('.tools', h).appendChild(extra);
    body.appendChild(h);
    return h;
  }

  function toolBtn(label, title, fn, cls) {
    const b = document.createElement('button');
    b.textContent = label;
    if (title) b.title = title;
    if (cls) b.className = cls;
    b.addEventListener('click', fn);
    return b;
  }

  async function paintFile(body, t) {
    body.innerHTML = '<div class="ws-empty">читаю…</div>';
    const ext = extOf(t.path);
    try {
      if (['docx', 'xlsx', 'pptx', 'doc', 'xls', 'ppt'].includes(ext)) return await paintOffice(body, t, ext);
      if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'avif', 'pdf', 'ico'].includes(ext)) return paintMedia(body, t, ext);
      const data = await api('/api/ws/read?path=' + encodeURIComponent(t.path));
      if (!data.ok) throw new Error(data.error || 'не читается');
      const text = data.text || '';
      body.innerHTML = '';
      if (ext === 'md' || ext === 'markdown') return paintMarkdown(body, t, text);
      if ((ext === 'drawio' || ((ext === 'xml' || ext === 'svg') && /mxGraphModel|<mxfile/i.test(text)))) {
        return await paintDrawio(body, t, text);
      }
      if (ext === 'svg') return paintMedia(body, t, 'svg');
      if (ext === 'json' || ext === 'jsonl') {
        let pretty = text;
        try { pretty = JSON.stringify(JSON.parse(text), null, 2); } catch (e) { /* как есть */ }
        return paintCode(body, t, pretty, 'json');
      }
      return paintCode(body, t, text, data.lang || 'text');
    } catch (e) {
      body.innerHTML = '';
      head(body, t);
      const n = document.createElement('div');
      n.className = 'ws-note';
      n.textContent = 'не открылось: ' + e.message;
      body.appendChild(n);
    }
  }

  /* drawio хранит mxfile одной строкой — без переносов «код» выглядит одной строкой */
  function prettyXml(src) {
    let doc;
    try { doc = new DOMParser().parseFromString(src, 'application/xml'); } catch (e) { return src; }
    if (!doc || doc.querySelector('parsererror')) return src;
    const escT = v => String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    const escA = v => escT(v).replace(/"/g, '&quot;');
    const IND = '  ';
    const walk = (node, depth) => {
      const pad = IND.repeat(depth);
      if (node.nodeType === 3) {
        const val = node.nodeValue.trim();
        return val ? pad + escT(val) + '\n' : '';
      }
      if (node.nodeType !== 1) return '';
      const attrs = [...node.attributes].map(a => ` ${a.name}="${escA(a.value)}"`).join('');
      const kids = [...node.childNodes].filter(n =>
        n.nodeType === 1 || (n.nodeType === 3 && n.nodeValue.trim()));
      if (!kids.length) return `${pad}<${node.tagName}${attrs}/>\n`;
      if (kids.length === 1 && kids[0].nodeType === 3) {
        return `${pad}<${node.tagName}${attrs}>${escT(kids[0].nodeValue.trim())}</${node.tagName}>\n`;
      }
      return `${pad}<${node.tagName}${attrs}>\n` +
        kids.map(k => walk(k, depth + 1)).join('') + `${pad}</${node.tagName}>\n`;
    };
    const out = [...doc.childNodes].filter(n => n.nodeType === 1).map(n => walk(n, 0)).join('');
    return out || src;
  }

  function paintCode(body, t, text, lang) {
    const h = head(body, t);
    const shown = lang === 'xml' ? prettyXml(text) : text;
    const lines = shown.split('\n');
    $('.tools', h).appendChild(toolBtn('копировать', 'скопировать всё', async () => {
      try { await navigator.clipboard.writeText(text); toast('скопировано'); }
      catch (e) { toast('нет доступа к буферу'); }
    }));
    const wrap = document.createElement('div');
    wrap.className = 'ws-fbody';
    wrap.innerHTML = `<div class="ws-code"><div class="ln">${lines.map((_, i) => i + 1).join('<br>')}</div>` +
      `<div class="cd">${highlight(shown, lang)}</div></div>`;
    body.appendChild(wrap);
  }

  /* исходник рядом с просмотром: переключатель «код» ↔ «вид» ничего не перерисовывает,
     поэтому вид сохраняет зум, панораму и скрытые слои */
  function codeToggle(body, h, text, lang, views) {
    const pane = document.createElement('div');
    pane.className = 'ws-fbody ws-src';
    pane.hidden = true;
    const shown = lang === 'xml' ? prettyXml(text) : text;
    const lines = shown.split('\n');
    pane.innerHTML = `<div class="ws-code"><div class="ln">${lines.map((_, i) => i + 1).join('<br>')}</div>` +
      `<div class="cd">${highlight(shown, lang)}</div></div>`;
    body.appendChild(pane);
    $('.tools', h).appendChild(toolBtn('копировать', 'скопировать исходник', async () => {
      try { await navigator.clipboard.writeText(text); toast('скопировано'); }
      catch (e) { toast('нет доступа к буферу'); }
    }));
    let src = false;
    const btn = toolBtn('код', lang === 'xml' ? 'показать XML' : 'показать исходник', () => {
      src = !src;
      pane.hidden = !src;
      views.forEach(v => { v.hidden = src; });
      btn.textContent = src ? 'вид' : 'код';
      btn.title = src ? 'вернуться к просмотру' : (lang === 'xml' ? 'показать XML' : 'показать исходник');
      btn.classList.toggle('on', src);
    });
    $('.tools', h).appendChild(btn);
    return { pane, btn };
  }

  function paintMarkdown(body, t, text) {
    const h = head(body, t);
    const wrap = document.createElement('div');
    wrap.className = 'ws-fbody';
    const art = document.createElement('article');
    art.className = 'ws-md';
    let preview = true;
    const btn = toolBtn('код', 'показать исходник', () => {
      preview = !preview;
      btn.textContent = preview ? 'код' : 'вид';
      art.innerHTML = preview ? mdToHtml(text) : `<pre class="ws-code" style="display:block"><div class="cd" style="padding:12px 14px">${highlight(text, 'md')}</div></pre>`;
    });
    $('.tools', h).appendChild(btn);
    art.innerHTML = mdToHtml(text);
    wrap.appendChild(art);
    body.appendChild(wrap);
  }

  function paintMedia(body, t, ext) {
    const h = head(body, t);
    const url = '/api/file?path=' + encodeURIComponent(t.path);
    $('.tools', h).appendChild(toolBtn('открыть', 'в новом окне', () => window.open(url, '_blank')));
    const wrap = document.createElement('div');
    wrap.className = 'ws-fbody';
    if (ext === 'pdf') {
      wrap.innerHTML = `<iframe class="ws-pdf" src="${esc(url)}" title="pdf"></iframe>`;
    } else {
      const m = document.createElement('div');
      m.className = 'ws-media';
      m.innerHTML = `<img src="${esc(url)}" alt="${esc(t.title)}">`;
      wrap.appendChild(m);
    }
    body.appendChild(wrap);
  }

  async function paintOffice(body, t, ext) {
    const h = head(body, t);
    const data = await api('/api/ws/doc?path=' + encodeURIComponent(t.path));
    const wrap = document.createElement('div');
    wrap.className = 'ws-fbody';
    const doc = document.createElement('div');
    doc.className = 'ws-doc';
    if (!data.ok) {
      doc.innerHTML = `<div class="ws-note">${esc(data.error || 'не удалось прочитать')}</div>`;
    } else if (data.kind === 'docx') {
      doc.innerHTML = data.blocks.map(b => {
        if (b.type === 'table') {
          return '<table>' + b.rows.map(r => '<tr>' + r.map(c => `<td>${esc(c)}</td>`).join('') + '</tr>').join('') + '</table>';
        }
        return b.text ? `<p>${esc(b.text)}</p>` : '<p>&nbsp;</p>';
      }).join('');
    } else if (data.kind === 'xlsx') {
      doc.innerHTML = data.sheets.map(s =>
        `<div class="ws-sheet"><h4>${esc(s.name)}</h4><table>` +
        s.rows.map(r => '<tr>' + r.map(c => `<td>${esc(c)}</td>`).join('') + '</tr>').join('') +
        '</table></div>').join('') || '<div class="ws-note">листы пусты</div>';
    } else if (data.kind === 'pptx') {
      doc.innerHTML = data.slides.map(s =>
        `<div class="ws-slide"><div class="n">слайд ${s.n}</div>` +
        s.texts.map(x => `<p>${esc(x)}</p>`).join('') + '</div>').join('');
    }
    wrap.appendChild(doc);
    body.appendChild(wrap);
  }

  /* ---------- markdown ---------- */
  function mdToHtml(src) {
    const blocks = [];
    const lines = String(src).replace(/\r\n?/g, '\n').split('\n');
    let i = 0, out = '';
    const inline = s => esc(s)
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/(^|[\s(])\*([^*\n]+)\*/g, '$1<i>$2</i>')
      .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    while (i < lines.length) {
      const line = lines[i];
      if (/^```/.test(line)) {
        const lang = line.slice(3).trim();
        const buf = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
        i++;
        out += `<pre><code>${highlight(buf.join('\n'), lang || 'text')}</code></pre>`;
        continue;
      }
      if (/^\s*$/.test(line)) { i++; continue; }
      const h = line.match(/^(#{1,6})\s+(.*)$/);
      if (h) { out += `<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`; i++; continue; }
      if (/^\s*([-*+])\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*([-*+])\s+/.test(lines[i])) {
          items.push('<li>' + inline(lines[i].replace(/^\s*([-*+])\s+/, '')) + '</li>'); i++;
        }
        out += '<ul>' + items.join('') + '</ul>';
        continue;
      }
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push('<li>' + inline(lines[i].replace(/^\s*\d+\.\s+/, '')) + '</li>'); i++;
        }
        out += '<ol>' + items.join('') + '</ol>';
        continue;
      }
      if (/^\s*>\s?/.test(line)) {
        const buf = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
        out += '<blockquote>' + inline(buf.join(' ')) + '</blockquote>';
        continue;
      }
      if (/^\s*(\|.*\|)\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
        const rows = [];
        const head = line.trim().replace(/^\||\|$/g, '').split('|').map(x => x.trim());
        i += 2;
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          rows.push(lines[i].trim().replace(/^\||\|$/g, '').split('|').map(x => x.trim())); i++;
        }
        out += '<table><thead><tr>' + head.map(c => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>' +
          rows.map(r => '<tr>' + r.map(c => `<td>${inline(c)}</td>`).join('') + '</tr>').join('') +
          '</tbody></table>';
        continue;
      }
      if (/^\s*(---|\*\*\*|___)\s*$/.test(line)) { out += '<hr>'; i++; continue; }
      const buf = [line];
      i++;
      while (i < lines.length && !/^\s*$/.test(lines[i]) && !/^(#{1,6}\s|```|>|\s*[-*+]\s|\s*\d+\.\s)/.test(lines[i])) {
        buf.push(lines[i++]);
      }
      out += '<p>' + inline(buf.join(' ')) + '</p>';
    }
    return out || '<p class="ws-empty">пустой документ</p>';
  }

  /* ---------- подсветка ---------- */
  const KW = {
    python: 'def|class|return|import|from|as|if|elif|else|for|while|try|except|finally|with|lambda|yield|pass|raise|global|nonlocal|assert|del|await|async|None|True|False|and|or|not|in|is',
    js: 'const|let|var|function|return|if|else|for|while|new|class|extends|import|export|default|from|try|catch|finally|throw|await|async|typeof|instanceof|delete|in|of|this|null|undefined|true|false',
    ts: 'const|let|var|function|return|if|else|for|while|new|class|extends|implements|interface|type|enum|import|export|default|from|try|catch|finally|throw|await|async|typeof|public|private|protected|readonly|null|undefined|true|false',
    sql: 'select|from|where|join|left|right|inner|outer|on|group|order|by|having|limit|offset|insert|into|values|update|set|delete|create|table|index|drop|alter|and|or|not|null|as|distinct|union',
    sh: 'if|then|else|fi|for|do|done|while|case|esac|function|return|export|local|echo|cd|set|shift',
    c: 'int|char|float|double|void|long|short|unsigned|struct|union|enum|typedef|static|const|return|if|else|for|while|do|switch|case|break|continue|sizeof|include|define',
  };
  function highlight(text, lang) {
    const key = KW[lang] ? lang : null;
    const src = esc(text);
    if (!key) {
      return src.replace(/(&quot;[^&]*?&quot;|&#39;[^&]*?&#39;)/g, '<span class="s">$1</span>');
    }
    const kw = KW[key];
    const re = new RegExp(
      '(?<c>\\/\\/[^\\n]*|#[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/|--[^\\n]*)' +
      '|(?<s>&quot;(?:[^&]|&(?!quot;))*?&quot;|&#39;(?:[^&]|&(?!#39;))*?&#39;)' +
      '|(?<k>\\b(?:' + kw + ')\\b)' +
      '|(?<n>\\b\\d+(?:\\.\\d+)?\\b)', 'gi');
    let out = '', last = 0, m;
    while ((m = re.exec(src))) {
      out += src.slice(last, m.index);
      const g = m.groups || {};
      const cls = g.c ? 'c' : g.s ? 's' : g.k ? 'k' : 'n';
      out += `<span class="${cls}">${m[0]}</span>`;
      last = m.index + m[0].length;
      if (re.lastIndex === m.index) re.lastIndex++;
    }
    return out + src.slice(last);
  }

  /* ---------- draw.io ---------- */
  function unescapeXml(s) {
    return String(s).replace(/&lt;/g, '<').replace(/&gt;/g, '>')
      .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
  }

  async function inflateRaw(bytes) {
    if (typeof DecompressionStream === 'undefined') throw new Error('браузер не умеет распаковывать draw.io');
    const ds = new DecompressionStream('deflate-raw');
    const stream = new Blob([bytes]).stream().pipeThrough(ds);
    return await new Response(stream).text();
  }

  async function mxFromText(text) {
    let xml = text;
    const doc = new DOMParser().parseFromString(xml, 'text/xml');
    const diagram = doc.querySelector('diagram');
    if (diagram && !diagram.querySelector('mxGraphModel')) {
      const raw = diagram.textContent.trim();
      const b64 = decodeURIComponent(raw);
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const inflated = await inflateRaw(bytes);
      xml = decodeURIComponent(inflated);
      return new DOMParser().parseFromString(xml, 'text/xml');
    }
    return doc;
  }

  function styleMap(style) {
    const m = {};
    String(style || '').split(';').forEach(p => {
      if (!p) return;
      const i = p.indexOf('=');
      if (i < 0) m[p] = '1';
      else m[p.slice(0, i)] = p.slice(i + 1);
    });
    return m;
  }

  async function paintDrawio(body, t, text) {
    const h = head(body, t);
    const wrap = document.createElement('div');
    wrap.className = 'ws-fbody';
    const host = document.createElement('div');
    host.className = 'ws-drawio';
    wrap.appendChild(host);
    body.appendChild(wrap);

    let doc;
    try { doc = await mxFromText(text); }
    catch (e) {
      host.className = '';
      host.innerHTML = `<div class="ws-note">диаграмму не разобрать: ${esc(e.message)}<br>исходник открывается кнопкой «код».</div>`;
      codeToggle(body, h, text, 'xml', [wrap]);
      return;
    }

    const cells = [...doc.querySelectorAll('mxCell')];
    const root = doc.querySelector('root');
    const byId = new Map();
    cells.forEach(c => { const id = c.getAttribute('id'); if (id) byId.set(id, c); });

    const nodes = cells.filter(c => c.getAttribute('vertex') === '1');
    const edges = cells.filter(c => c.getAttribute('edge') === '1');
    if (!nodes.length) {
      host.className = '';
      host.innerHTML = '<div class="ws-note">в файле нет фигур — похоже, это пустой лист или ссылка на библиотеку.</div>';
      return;
    }

    const box = { x: Infinity, y: Infinity, x2: -Infinity, y2: -Infinity };
    const geo = c => {
      const g = [...c.children].find(x => x.tagName === 'mxGeometry');
      if (!g) return null;
      const n = k => Number(g.getAttribute(k) || 0);
      return { x: n('x'), y: n('y'), w: n('width'), h: n('height'), rel: g.getAttribute('relative') === '1', g };
    };

    const svgNS = 'http://www.w3.org/2000/svg';
    const svgByCell = new Map();   // id ячейки → нарисованный элемент (слои, выделение)
    const svg = document.createElementNS(svgNS, 'svg');
    const gAll = document.createElementNS(svgNS, 'g');
    svg.appendChild(gAll);

    const txt = s => unescapeXml(String(s || '').replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]+>/g, ''));

    /* --- подгонка фигур под текст: измеряем, переносим по словам, растим рамку --- */
    const PAD = 9;          // внутренние поля
    const LH = 1.28;        // межстрочный интервал
    const SAFE = 1.07;      // запас на неточность метрик шрифта
    const meas = document.createElement('canvas').getContext('2d');
    const textW = (s, fs) => {
      meas.font = `500 ${fs}px Manrope, "Segoe UI", system-ui, sans-serif`;
      return meas.measureText(s).width * SAFE;
    };
    const wrapText = (text, fs, maxW) => {
      const out = [];
      String(text).split('\n').forEach(raw => {
        const words = raw.split(/\s+/).filter(Boolean);
        if (!words.length) { out.push(''); return; }
        let cur = '';
        words.forEach(w => {
          const test = cur ? cur + ' ' + w : w;
          if (!cur || textW(test, fs) <= maxW) { cur = test; return; }
          out.push(cur); cur = w;
        });
        out.push(cur);
      });
      return out;
    };
    const fitTxt = new Map();  // id -> {lines, fs}
    const laid = [];
    nodes.forEach(c => {
      const g = geo(c);
      if (!g) return;
      const st = styleMap(c.getAttribute('style'));
      const label = txt(c.getAttribute('value'));
      const isText = st.text === '1' || st.shape === 'text';
      let w = Math.abs(g.w), h = Math.abs(g.h);
      if (!w) w = 90;
      if (!h) h = 40;
      if (!label || isText) {
        fitTxt.set(c.getAttribute('id'), { lines: label ? label.split('\n') : [], fs: Number(st.fontSize || 12), text: isText });
        g.w = w; g.h = h; laid.push({ c, g });
        return;
      }
      const fs = Number(st.fontSize || 12);
      let maxW = Math.max(w - PAD * 2, fs * 4);
      let lines = wrapText(label, fs, maxW);
      // слово шире рамки — расширяем фигуру под него, затем переносим заново
      let widest = 0;
      lines.forEach(ln => ln.split(/\s+/).forEach(tok => { widest = Math.max(widest, textW(tok, fs)); }));
      if (widest + PAD * 2 > w) { w = widest + PAD * 2; maxW = w - PAD * 2; lines = wrapText(label, fs, maxW); }
      const needH = lines.length * fs * LH + PAD * 2;
      if (needH > h) h = needH;
      g.w = w; g.h = h;
      g.g.setAttribute('width', String(Math.round(w * 100) / 100));
      g.g.setAttribute('height', String(Math.round(h * 100) / 100));
      fitTxt.set(c.getAttribute('id'), { lines, fs });
      laid.push({ c, g });
    });
    /* подросшие фигуры могли налезть на соседей снизу — раздвигаем по вертикали */
    const GAP = 12;
    const sortLaid = () => laid.sort((a, b) => (a.g.y - b.g.y) || (a.g.x - b.g.x));
    sortLaid();
    for (let pass = 0; pass < 8; pass++) {
      let moved = false;
      for (let i = 0; i < laid.length; i++) {
        for (let k = i + 1; k < laid.length; k++) {
          const A = laid[i], B = laid[k];
          const ovX = Math.min(A.g.x + A.g.w, B.g.x + B.g.w) - Math.max(A.g.x, B.g.x);
          if (ovX < Math.min(30, A.g.w * 0.35)) continue;
          const need = A.g.y + A.g.h + GAP;
          if (B.g.y < need - 0.5) {
            B.g.y = need;
            B.g.g.setAttribute('y', String(Math.round(need * 100) / 100));
            moved = true;
          }
        }
      }
      if (!moved) break;
      sortLaid();
    }

    nodes.forEach(c => {
      const g = geo(c);
      if (!g) return;
      const st = styleMap(c.getAttribute('style'));
      const label = txt(c.getAttribute('value'));
      const isText = st.text === '1' || st.shape === 'text';
      const fill = st.fillColor && st.fillColor !== 'none' ? st.fillColor : (isText ? 'none' : '#1b1f1b');
      const stroke = st.strokeColor && st.strokeColor !== 'none' ? st.strokeColor : (isText ? 'none' : '#c9a24b');
      const dash = st.dashed === '1' ? '6 4' : '';
      let shape = 'rect';
      if (st.shape === 'ellipse' || st.shape === 'doubleEllipse') shape = 'ellipse';
      else if (st.shape === 'rhombus') shape = 'rhombus';
      if (st.rounded === '1') shape = shape === 'rect' ? 'round' : shape;

      let node;
      if (shape === 'ellipse') {
        node = document.createElementNS(svgNS, 'ellipse');
        node.setAttribute('cx', g.x + g.w / 2); node.setAttribute('cy', g.y + g.h / 2);
        node.setAttribute('rx', Math.abs(g.w / 2)); node.setAttribute('ry', Math.abs(g.h / 2));
      } else if (shape === 'rhombus') {
        node = document.createElementNS(svgNS, 'polygon');
        node.setAttribute('points', `${g.x + g.w / 2},${g.y} ${g.x + g.w},${g.y + g.h / 2} ${g.x + g.w / 2},${g.y + g.h} ${g.x},${g.y + g.h / 2}`);
      } else {
        node = document.createElementNS(svgNS, 'rect');
        node.setAttribute('x', g.x); node.setAttribute('y', g.y);
        node.setAttribute('width', Math.abs(g.w)); node.setAttribute('height', Math.abs(g.h));
        node.setAttribute('rx', shape === 'round' ? Math.min(10, Math.abs(g.h) / 4) : 0);
      }
      node.setAttribute('class', 'sh nd');
      node.setAttribute('data-cell', c.getAttribute('id') || '');
      svgByCell.set(c.getAttribute('id') || '', node);
      if (fill !== 'none') node.setAttribute('fill', fill);
      else node.setAttribute('fill', 'none');
      if (stroke !== 'none') { node.setAttribute('stroke', stroke); node.setAttribute('stroke-width', '1.4'); }
      if (dash) node.setAttribute('stroke-dasharray', dash);
      gAll.appendChild(node);

      if (label) {
        const f = fitTxt.get(c.getAttribute('id')) || { lines: label.split('\n'), fs: Number(st.fontSize || 12) };
        const lines = f.lines;
        const fs = f.fs;
        const textEl = document.createElementNS(svgNS, 'text');
        textEl.setAttribute('x', g.x + g.w / 2);
        textEl.setAttribute('y', g.y + g.h / 2);
        textEl.setAttribute('text-anchor', 'middle');
        textEl.setAttribute('dominant-baseline', 'middle');
        textEl.setAttribute('fill', st.fontColor || '#ede6d6');
        textEl.setAttribute('font-size', fs);
        textEl.setAttribute('font-family', 'Manrope, Segoe UI, sans-serif');
        textEl.setAttribute('data-cell', c.getAttribute('id') || '');
        svgByCell.set((c.getAttribute('id') || '') + '~t', textEl);
        lines.forEach((ln, k) => {
          const ts = document.createElementNS(svgNS, 'tspan');
          ts.setAttribute('x', g.x + g.w / 2);
          ts.setAttribute('dy', k === 0 ? ((1 - lines.length) / 2) * fs * LH : fs * LH);
          ts.textContent = ln;
          textEl.appendChild(ts);
        });
        gAll.appendChild(textEl);
      }
      box.x = Math.min(box.x, g.x); box.y = Math.min(box.y, g.y);
      box.x2 = Math.max(box.x2, g.x + Math.abs(g.w)); box.y2 = Math.max(box.y2, g.y + Math.abs(g.h));
    });

    const center = c => {
      const g = geo(c);
      return g ? { x: g.x + g.w / 2, y: g.y + g.h / 2 } : null;
    };
    const uid = 'ws' + Math.floor(Math.random() * 1e6).toString(36);
    /* рамки всех фигур: нужны и для обрезки линий по границе, и для того,
       чтобы подписи рёбер не наезжали на текст внутри фигур */
    const edgeLabels = [];   // подписи рёбер: раскладываем после вставки svg в DOM
    const nodeBoxes = [];
    const boxOfId = new Map();
    nodes.forEach(c => {
      const g = geo(c);
      if (!g) return;
      const st = styleMap(c.getAttribute('style'));
      const isText = st.text === '1' || st.shape === 'text';
      if (isText) {                            // узел без рамки — препятствие по габаритам текста
        const f = fitTxt.get(c.getAttribute('id'));
        if (f && f.lines && f.lines.length) {
          const tw = Math.max(...f.lines.map(l => textW(l, f.fs)));
          const th = f.lines.length * f.fs * LH;
          nodeBoxes.push({ x: g.x + Math.abs(g.w) / 2 - tw / 2, y: g.y + Math.abs(g.h) / 2 - th / 2, w: tw, h: th, shape: 'text' });
        }
        return;
      }
      const b = { x: g.x, y: g.y, w: Math.abs(g.w), h: Math.abs(g.h), shape: st.shape || 'rect' };
      nodeBoxes.push(b);
      boxOfId.set(c.getAttribute('id'), b);
    });

    /* точка на границе фигуры по направлению к другой точке */
    const edgePoint = (box, toPt) => {
      const cx = box.x + box.w / 2, cy = box.y + box.h / 2;
      const dx = toPt.x - cx, dy = toPt.y - cy;
      if (!dx && !dy) return { x: cx, y: cy };
      const hw = Math.max(box.w, 1) / 2, hh = Math.max(box.h, 1) / 2;
      let k;
      if (box.shape === 'ellipse' || box.shape === 'doubleEllipse') {
        k = 1 / Math.sqrt((dx * dx) / (hw * hw) + (dy * dy) / (hh * hh));
      } else if (box.shape === 'rhombus') {
        k = 1 / (Math.abs(dx) / hw + Math.abs(dy) / hh);
      } else {
        const tx = dx ? hw / Math.abs(dx) : Infinity;
        const ty = dy ? hh / Math.abs(dy) : Infinity;
        k = Math.min(tx, ty);
      }
      return { x: cx + dx * k, y: cy + dy * k };
    };

    /* ломаная «ортогонального» стиля: выход из середины стороны, канал посередине,
       вход в середину стороны. mid-канал перебираем, чтобы не проходить сквозь фигуры. */
    const segHits = (p, q, boxes) => boxes.filter(b => {
      if (Math.abs(p.y - q.y) < 0.01) {          // горизонтальный
        if (!(p.y > b.y && p.y < b.y + b.h)) return false;
        const x1 = Math.min(p.x, q.x), x2 = Math.max(p.x, q.x);
        return x2 > b.x + 1 && x1 < b.x + b.w - 1;
      }
      if (!(p.x > b.x && p.x < b.x + b.w)) return false;
      const y1 = Math.min(p.y, q.y), y2 = Math.max(p.y, q.y);
      return y2 > b.y + 1 && y1 < b.y + b.h - 1;
    }).length;

    /* ортогональный маршрут по сетке свободных каналов (алгоритм Дейкстры):
       линии не режут рамки, не идут вдоль границы и входят в фигуру строго
       перпендикулярно — иначе наконечник «лежит» на стороне и выглядит криво */
    const segBlocked = (p, q, obs) => obs.some(b => {
      if (Math.abs(p.y - q.y) < 0.01) {
        if (!(p.y > b.y && p.y < b.y + b.h)) return false;
        const x1 = Math.min(p.x, q.x), x2 = Math.max(p.x, q.x);
        return x2 > b.x && x1 < b.x + b.w;
      }
      if (!(p.x > b.x && p.x < b.x + b.w)) return false;
      const y1 = Math.min(p.y, q.y), y2 = Math.max(p.y, q.y);
      return y2 > b.y && y1 < b.y + b.h;
    });

    const routeOrtho = (sb, db, obstacles) => {
      const infl = (o, m) => ({ x: o.x - m, y: o.y - m, w: o.w + m * 2, h: o.h + m * 2 });
      const obs = obstacles.map(o => infl(o, 6)).concat([infl(sb, 6), infl(db, 6)]);
      const STUB = 14;
      const stub = (box, to) => {
        const cx = box.x + box.w / 2, cy = box.y + box.h / 2;
        const dx = to.x - cx, dy = to.y - cy;
        const horiz = Math.abs(dx) / Math.max(box.w, 1) > Math.abs(dy) / Math.max(box.h, 1);
        if (horiz) return dx >= 0
          ? { p: { x: box.x + box.w, y: cy }, n: { x: 1, y: 0 } }
          : { p: { x: box.x, y: cy }, n: { x: -1, y: 0 } };
        return dy >= 0
          ? { p: { x: cx, y: box.y + box.h }, n: { x: 0, y: 1 } }
          : { p: { x: cx, y: box.y }, n: { x: 0, y: -1 } };
      };
      const SA = stub(sb, { x: db.x + db.w / 2, y: db.y + db.h / 2 });
      const SB = stub(db, { x: sb.x + sb.w / 2, y: sb.y + sb.h / 2 });
      const A = SA.p, B = SB.p;
      const A2 = { x: A.x + SA.n.x * STUB, y: A.y + SA.n.y * STUB };
      const B2 = { x: B.x + SB.n.x * STUB, y: B.y + SB.n.y * STUB };

      const xs = new Set([A2.x, B2.x]), ys = new Set([A2.y, B2.y]);
      obstacles.forEach(o => {
        xs.add(o.x - 20); xs.add(o.x + o.w + 20); xs.add(o.x + o.w / 2);
        ys.add(o.y - 20); ys.add(o.y + o.h + 20); ys.add(o.y + o.h / 2);
      });
      const XS = [...xs].sort((p, q) => p - q), YS = [...ys].sort((p, q) => p - q);
      const NX = XS.length, NY = YS.length;
      const idx = (ix, iy) => iy * NX + ix;
      const dist = new Float64Array(NX * NY * 4).fill(Infinity);
      const prev = new Int32Array(NX * NY * 4).fill(-1);
      const DIRS = [[1, 0], [-1, 0], [0, 1], [0, -1]];
      const six = XS.indexOf(A2.x), siy = YS.indexOf(A2.y);
      const eix = XS.indexOf(B2.x), eiy = YS.indexOf(B2.y);
      // двоичная куча
      const heap = [];
      const hpush = (cost, key) => {
        heap.push([cost, key]);
        let i = heap.length - 1;
        while (i > 0) { const p = (i - 1) >> 1; if (heap[p][0] <= heap[i][0]) break; [heap[p], heap[i]] = [heap[i], heap[p]]; i = p; }
      };
      const hpop = () => {
        const top = heap[0], last = heap.pop();
        if (heap.length) {
          heap[0] = last; let i = 0;
          for (;;) {
            const l = i * 2 + 1, r = l + 1; let m = i;
            if (l < heap.length && heap[l][0] < heap[m][0]) m = l;
            if (r < heap.length && heap[r][0] < heap[m][0]) m = r;
            if (m === i) break;
            [heap[m], heap[i]] = [heap[i], heap[m]]; i = m;
          }
        }
        return top;
      };
      for (let d = 0; d < 4; d++) { const k = idx(six, siy) * 4 + d; dist[k] = 0; hpush(0, k); }
      const done = new Uint8Array(NX * NY * 4);
      while (heap.length) {
        const [cost, key] = hpop();
        if (done[key]) continue;
        done[key] = 1;
        const d = key % 4, cell = (key - d) / 4, ix = cell % NX, iy = (cell - ix) / NX;
        for (let nd = 0; nd < 4; nd++) {
          const nx = ix + DIRS[nd][0], ny = iy + DIRS[nd][1];
          if (nx < 0 || ny < 0 || nx >= NX || ny >= NY) continue;
          const p = { x: XS[ix], y: YS[iy] }, q = { x: XS[nx], y: YS[ny] };
          if (segBlocked(p, q, obs)) continue;
          const step = Math.abs(q.x - p.x) + Math.abs(q.y - p.y);
          const nc = cost + step + (nd === d ? 0 : 26);
          const nk = idx(nx, ny) * 4 + nd;
          if (nc < dist[nk] - 1e-6) { dist[nk] = nc; prev[nk] = key; hpush(nc, nk); }
        }
      }
      let bestKey = -1, bestCost = Infinity;
      for (let d = 0; d < 4; d++) { const k = idx(eix, eiy) * 4 + d; if (dist[k] < bestCost) { bestCost = dist[k]; bestKey = k; } }
      let mid;
      if (bestKey < 0 || !isFinite(bestCost)) {
        mid = [{ x: A2.x, y: A2.y }, { x: B2.x, y: A2.y }, { x: B2.x, y: B2.y }];
      } else {
        mid = [];
        let key = bestKey;
        while (key >= 0) {
          const d = key % 4, cell = (key - d) / 4, ix = cell % NX, iy = (cell - ix) / NX;
          mid.push({ x: XS[ix], y: YS[iy] });
          key = prev[key];
        }
        mid.reverse();
      }
      const all = [A, ...mid, B];
      const out = [all[0]];
      for (let i = 1; i < all.length; i++) {
        const p = out[out.length - 1], q = all[i];
        if (Math.abs(p.x - q.x) < 0.01 && Math.abs(p.y - q.y) < 0.01) continue;
        out.push(q);
      }
      const simp = [out[0]];
      for (let i = 1; i < out.length; i++) {
        const p = out[i];
        if (simp.length > 1) {
          const a1 = simp[simp.length - 2], b1 = simp[simp.length - 1];
          if (Math.abs(a1.x - b1.x) < 0.01 && Math.abs(b1.x - p.x) < 0.01) { simp[simp.length - 1] = p; continue; }
          if (Math.abs(a1.y - b1.y) < 0.01 && Math.abs(b1.y - p.y) < 0.01) { simp[simp.length - 1] = p; continue; }
        }
        simp.push(p);
      }
      return simp;
    };

    /* выпрямление: любые диагональные сегменты (например, от путевых точек из файла)
       разбиваем на два ортогональных — иначе они выглядят «кривыми» */
    const orthoSnap = pts => {
      if (pts.length < 2) return pts;
      const out = [pts[0]];
      for (let i = 1; i < pts.length; i++) {
        const p = out[out.length - 1], q = pts[i];
        if (Math.abs(p.x - q.x) > 0.6 && Math.abs(p.y - q.y) > 0.6) {
          const prev = out.length > 1 ? out[out.length - 2] : null;
          const verticalFirst = prev ? Math.abs(prev.y - p.y) >= Math.abs(prev.x - p.x) : Math.abs(p.y - q.y) <= Math.abs(p.x - q.x);
          out.push(verticalFirst ? { x: p.x, y: q.y } : { x: q.x, y: p.y });
        }
        out.push(q);
      }
      return out;
    };

    /* наконечники: вид и заливка берутся из стиля ребра (UML-нотации) */
    const markerFor = (arrow, fill) => {
      if (!arrow || arrow === 'none') return null;
      if (/diamondThin/i.test(arrow)) return fill ? uid + '-dia-thin-f' : uid + '-dia-thin';
      if (/^diamond|diamondFilled|diamondThin/i.test(arrow)) return fill ? uid + '-dia-f' : uid + '-dia';
      if (/block|triangle/i.test(arrow)) return fill ? uid + '-tri-f' : uid + '-tri';
      if (/open|openThin/i.test(arrow)) return uid + '-open';
      if (/oval|circle/i.test(arrow)) return null;
      return fill ? uid + '-tri-f' : uid + '-tri';
    };

    edges.forEach(c => {
      const sid = c.getAttribute('source'), tid = c.getAttribute('target');
      const src = byId.get(sid), dst = byId.get(tid);
      const st = styleMap(c.getAttribute('style'));
      const g = geo(c);
      const orthoStyle = !st.edgeStyle || /orthogonalEdgeStyle|entityRelation|elbowEdgeStyle/i.test(st.edgeStyle) || st.ortho === '1';
      let sb = null, db = null, pts = [];
      const waypts = (g && g.g ? [...g.g.children].filter(p => p.tagName === 'Array' && p.getAttribute('as') === 'points') : [])
        .reduce((acc, arr) => acc.concat([...arr.children].filter(p => p.tagName === 'mxPoint')
          .map(p => ({ x: Number(p.getAttribute('x') || 0), y: Number(p.getAttribute('y') || 0) }))), []);
      const outside2 = (box, p, m) => p.x < box.x - m || p.x > box.x + box.w + m || p.y < box.y - m || p.y > box.y + box.h + m;

      if (src && dst) {
        const a = center(src), b = center(dst);
        sb = boxOfId.get(sid); db = boxOfId.get(tid);
        if (a && b) {
          if (sb && db && orthoStyle && waypts.length) {
            // концы крепим к той стороне, куда ведёт первая (последняя) путевая точка,
            // а сами точки из файла уважаем — так маршрут совпадает с авторским
            const firstOut = waypts.find(p => outside2(sb, p, 1));
            const lastOut = [...waypts].reverse().find(p => outside2(db, p, 1));
            pts = [edgePoint(sb, firstOut || b), ...waypts, edgePoint(db, lastOut || a)];
          } else if (sb && db && orthoStyle) {
            pts = routeOrtho(sb, db, nodeBoxes.filter(o => o !== sb && o !== db));
          } else if (sb && db) {
            pts = [edgePoint(sb, b), edgePoint(db, a)];
          } else {
            pts = [a, b];
          }
        }
      } else if (g && g.g) {
        const kids = [...g.g.children];
        const sp = kids.find(p => p.tagName === 'mxPoint' && p.getAttribute('as') === 'sourcePoint');
        const tp = kids.find(p => p.tagName === 'mxPoint' && p.getAttribute('as') === 'targetPoint');
        if (sp && tp) {
          pts.push(
            { x: Number(sp.getAttribute('x') || 0), y: Number(sp.getAttribute('y') || 0) },
            { x: Number(tp.getAttribute('x') || 0), y: Number(tp.getAttribute('y') || 0) }
          );
        }
      }
      if (pts.length < 2) return;
      if (orthoStyle) {
        pts = orthoSnap(pts);
        if (sb && db) {
          const obs = nodeBoxes.filter(o => o !== sb && o !== db);
          const alt = routeOrtho(sb, db, obs);
          const cost = p => { let n = 0; for (let i = 1; i < p.length; i++) n += segHits(p[i - 1], p[i], obs); return n; };
          // наконечник должен входить в фигуру перпендикулярно: линия, идущая вдоль
          // стороны рамки, читается как сломанная стрелка
          const perpEnd = (box, p) => {
            if (p.length < 2) return true;
            const e = p[p.length - 1], q = p[p.length - 2];
            const tb = Math.abs(e.y - box.y) < 0.8 || Math.abs(e.y - (box.y + box.h)) < 0.8;
            const lr = Math.abs(e.x - box.x) < 0.8 || Math.abs(e.x - (box.x + box.w)) < 0.8;
            if (tb && !lr) return Math.abs(e.x - q.x) < 0.8;
            if (lr && !tb) return Math.abs(e.y - q.y) < 0.8;
            return true;
          };
          const perpStart = (box, p) => {
            if (p.length < 2) return true;
            const s = p[0], q = p[1];
            const tb = Math.abs(s.y - box.y) < 0.8 || Math.abs(s.y - (box.y + box.h)) < 0.8;
            const lr = Math.abs(s.x - box.x) < 0.8 || Math.abs(s.x - (box.x + box.w)) < 0.8;
            if (tb && !lr) return Math.abs(s.x - q.x) < 0.8;
            if (lr && !tb) return Math.abs(s.y - q.y) < 0.8;
            return true;
          };
          if (cost(alt) < cost(pts) || !perpEnd(db, pts) || !perpStart(sb, pts)) pts = alt;
        }
      }
      const lineColor = st.strokeColor || '#8f8a76';
      const path = document.createElementNS(svgNS, 'polyline');
      path.setAttribute('points', pts.map(p => `${Math.round(p.x * 2) / 2},${Math.round(p.y * 2) / 2}`).join(' '));
      path.setAttribute('fill', 'none');
      path.setAttribute('stroke', lineColor);
      path.setAttribute('stroke-width', st.strokeWidth || '1.4');
      if (st.dashed === '1') path.setAttribute('stroke-dasharray', '6 4');
      const ms = markerFor(st.startArrow, st.startFill === '1');
      const me = markerFor(st.endArrow === undefined ? 'classic' : st.endArrow, st.endFill !== '0');
      if (ms) path.setAttribute('marker-start', `url(#${ms})`);
      if (me) path.setAttribute('marker-end', `url(#${me})`);
      path.setAttribute('data-cell', c.getAttribute('id') || '');
      svgByCell.set((c.getAttribute('id') || '') + '~e', path);
      gAll.insertBefore(path, gAll.firstChild);

      const label = txt(c.getAttribute('value'));
      if (label) {
        const FS = 10.5;
        meas.font = `500 ${FS}px "JetBrains Mono", monospace`;
        const tw = meas.measureText(label).width * 1.06;
        const th = FS * 1.30;
        const plate = document.createElementNS(svgNS, 'rect');
        plate.setAttribute('rx', 3);
        plate.setAttribute('stroke', 'none');
        plate.setAttribute('class', 'edge-label-bg');
        const bgr = getComputedStyle(host).backgroundColor;
        const m = /rgba?\((\d+)[,\s]+(\d+)[,\s]+(\d+)/.exec(bgr || '');
        plate.setAttribute('fill', m ? `rgba(${m[1]},${m[2]},${m[3]},.94)` : 'rgba(18,21,19,.94)');
        gAll.appendChild(plate);

        const tx = document.createElementNS(svgNS, 'text');
        tx.setAttribute('text-anchor', 'middle');
        tx.setAttribute('dominant-baseline', 'middle');
        tx.setAttribute('fill', st.fontColor || '#cfc7b4');
        tx.setAttribute('font-size', FS);
        tx.setAttribute('font-family', 'JetBrains Mono, monospace');
        tx.setAttribute('class', 'edge-label');
        tx.textContent = label;
        gAll.appendChild(tx);

        edgeLabels.push({ tx, plate, pts: pts.slice(), tw, th });
      }
    });

    const bgr0 = getComputedStyle(host).backgroundColor;
    const bgm = /rgba?\((\d+)[,\s]+(\d+)[,\s]+(\d+)/.exec(bgr0 || '');
    const bgFill = bgm ? `rgb(${bgm[1]},${bgm[2]},${bgm[3]})` : '#121513';

    const defs = document.createElementNS(svgNS, 'defs');
    const marker = (id, d, fill, stroke) =>
      `<marker id="${id}" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="11" markerHeight="11" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="${d}" fill="${fill}"${stroke ? ` stroke="${stroke}" stroke-width="1.2" stroke-linejoin="miter"` : ''}/></marker>`;
    defs.innerHTML =
      marker(uid + '-open', 'M1.2 1.8 L9.4 5 L1.2 8.2', 'none', 'context-stroke') +
      marker(uid + '-tri', 'M0.8 0.8 L9.6 5 L0.8 9.2 Z', bgFill, 'context-stroke') +
      marker(uid + '-tri-f', 'M0.8 0.8 L9.6 5 L0.8 9.2 Z', 'context-stroke', '') +
      marker(uid + '-dia-thin', 'M1 5 L5 2.8 L9.2 5 L5 7.2 Z', bgFill, 'context-stroke') +
      marker(uid + '-dia-thin-f', 'M1 5 L5 2.8 L9.2 5 L5 7.2 Z', 'context-stroke', '') +
      marker(uid + '-dia', 'M0.8 5 L5 1.2 L9.2 5 L5 8.8 Z', bgFill, 'context-stroke') +
      marker(uid + '-dia-f', 'M0.8 5 L5 1.2 L9.2 5 L5 8.8 Z', 'context-stroke', '');
    svg.insertBefore(defs, svg.firstChild);

    if (!isFinite(box.x)) { box.x = 0; box.y = 0; box.x2 = 400; box.y2 = 300; }
    const pad = 26;
    const view = { x: box.x - pad, y: box.y - pad, w: (box.x2 - box.x) + pad * 2, h: (box.y2 - box.y) + pad * 2 };
    const fit = () => {
      const r = host.getBoundingClientRect();
      const k = Math.min(r.width / view.w, r.height / view.h) || 1;
      const w = r.width / k, h = r.height / k;
      setView(view.x + (view.w - w) / 2, view.y + (view.h - h) / 2, w, h);
    };
    function setView(x, y, w, h) {
      svg.setAttribute('viewBox', `${x} ${y} ${w} ${h}`);
      svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
    }
    setView(view.x, view.y, view.w, view.h);
    host.appendChild(svg);
    refineEdgeLabels();
    fit();

    /* Подписи рёбер раскладываем в реальных метриках (getBBox), уже после вставки в DOM:
       перебираем точки вдоль линии и смещения, пока подпись не окажется на свободном месте.
       Так строка не может лечь ни на текст фигуры, ни на другую подпись. */
    function refineEdgeLabels() {
      if (!edgeLabels.length) return;
      const obstacles = [];
      nodeBoxes.forEach(b => obstacles.push({ x: b.x - 2, y: b.y - 2, w: b.w + 4, h: b.h + 4 }));
      [...gAll.querySelectorAll('text')].forEach(t => {
        if (t.classList.contains('edge-label')) return;
        try {
          const b = t.getBBox();
          if (b.width > 0.5 && b.height > 0.5) obstacles.push({ x: b.x - 2, y: b.y - 2, w: b.width + 4, h: b.height + 4 });
        } catch (e) {}
      });
      const hits = (r, o) => r.x < o.x + o.w && r.x + r.w > o.x && r.y < o.y + o.h && r.y + r.h > o.y;
      const area = (r, obs) => obs.reduce((s, o) => s + Math.max(0, Math.min(r.x + r.w, o.x + o.w) - Math.max(r.x, o.x)) * Math.max(0, Math.min(r.y + r.h, o.y + o.h) - Math.max(r.y, o.y)), 0);
      const reserved = [];
      edgeLabels.forEach(L => {
        let tw = L.tw, th = L.th;
        try { const b = L.tx.getBBox(); if (b.width > 0.5) { tw = b.width; th = b.height; } } catch (e) {}
        const segs = [];
        let total = 0;
        for (let i = 1; i < L.pts.length; i++) {
          const dx = L.pts[i].x - L.pts[i - 1].x, dy = L.pts[i].y - L.pts[i - 1].y;
          const len = Math.hypot(dx, dy) || 0.001;
          segs.push({ a: L.pts[i - 1], dx, dy, len });
          total += len;
        }
        const at = t => {
          let d = total * t;
          for (let i = 0; i < segs.length; i++) {
            const s = segs[i];
            if (d <= s.len || i === segs.length - 1) {
              const k = Math.max(0, Math.min(1, d / s.len));
              return { x: s.a.x + s.dx * k, y: s.a.y + s.dy * k, nx: -s.dy / s.len, ny: s.dx / s.len };
            }
            d -= s.len;
          }
          return { x: L.pts[0].x, y: L.pts[0].y, nx: 0, ny: -1 };
        };
        const cands = [];
        for (let t = 0.08; t <= 0.92; t += 0.04) {
          const p = at(t);
          [0, 1, -1, 1.9, -1.9, 2.9, -2.9, 4, -4, 5.2, -5.2].forEach(side => {
            const off = side * (th * 0.85 + 5);
            cands.push({ x: p.x + p.nx * off - tw / 2, y: p.y + p.ny * off - th / 2, w: tw, h: th });
          });
        }
        const obs = obstacles.concat(reserved);
        const free = cands.find(r => !obs.some(o => hits(r, o)));
        const pick = free || cands.reduce((a, b) => (area(b, obs) < area(a, obs) ? b : a), cands[0]);
        reserved.push({ x: pick.x - 4, y: pick.y - 3, w: pick.w + 8, h: pick.h + 6 });
        L.plate.setAttribute('x', pick.x - 3);
        L.plate.setAttribute('y', pick.y - 1.5);
        L.plate.setAttribute('width', pick.w + 6);
        L.plate.setAttribute('height', pick.h + 3);
        L.tx.setAttribute('x', pick.x + pick.w / 2);
        L.tx.setAttribute('y', pick.y + pick.h / 2);
      });
    }
    new ResizeObserver(() => fit()).observe(host);

    // зум колесом и панорамирование
    host.addEventListener('wheel', e => {
      e.preventDefault();
      const vb = svg.getAttribute('viewBox').split(' ').map(Number);
      const k = e.deltaY > 0 ? 1.12 : 1 / 1.12;
      const r = host.getBoundingClientRect();
      const mx = vb[0] + (e.clientX - r.left) / r.width * vb[2];
      const my = vb[1] + (e.clientY - r.top) / r.height * vb[3];
      setView(mx - (mx - vb[0]) * k, my - (my - vb[1]) * k, vb[2] * k, vb[3] * k);
    }, { passive: false });

    let pan = null;
    host.addEventListener('pointerdown', e => {
      pan = { x: e.clientX, y: e.clientY, vb: svg.getAttribute('viewBox').split(' ').map(Number) };
      host.classList.add('panning');
      host.setPointerCapture(e.pointerId);
    });
    host.addEventListener('pointermove', e => {
      if (!pan) return;
      const r = host.getBoundingClientRect();
      const dx = (e.clientX - pan.x) / r.width * pan.vb[2];
      const dy = (e.clientY - pan.y) / r.height * pan.vb[3];
      setView(pan.vb[0] - dx, pan.vb[1] - dy, pan.vb[2], pan.vb[3]);
    });
    host.addEventListener('pointerup', () => { pan = null; host.classList.remove('panning'); });

    $('.tools', h).appendChild(toolBtn('уместить', 'вписать схему', fit));
    $('.tools', h).appendChild(toolBtn('svg', 'скачать SVG', () => downloadSvg(svg, t.title)));
    $('.tools', h).appendChild(toolBtn('png', 'скачать PNG', () => downloadPng(svg, t.title)));
    $('.tools', h).appendChild(toolBtn('pdf', 'скачать PDF', () => downloadPdf(svg, t.title)));
    const layersBtn = toolBtn('слои', 'слои и свойства', () => {
      wrap.classList.toggle('with-panel');
      layersBtn.classList.toggle('on', wrap.classList.contains('with-panel'));
    });
    $('.tools', h).appendChild(layersBtn);
    codeToggle(body, h, text, 'xml', [wrap]);

    buildPanel(wrap, cells, svgByCell, layersBtn);
  }

  /* ---------- панель слоёв и свойств ---------- */
  function buildPanel(wrap, cells, svgByCell, layersBtn) {
    const panel = document.createElement('div');
    panel.className = 'ws-layers';
    panel.innerHTML = '<div class="lyr-h">слои</div><div class="lyr-list"></div>' +
                      '<div class="lyr-h">свойства</div><div class="lyr-prop"><div class="lyr-empty">щелкните фигуру или связь</div></div>';
    wrap.appendChild(panel);

    const plain = s => unescapeXml(String(s || '').replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]+>/g, ''));
    const byId = new Map();
    cells.forEach(c => byId.set(c.getAttribute('id'), c));
    const layerOf = c => {
      let cur = c, guard = 0;
      while (cur && guard++ < 60) {
        if (cur.getAttribute('parent') === '0') return cur;
        cur = byId.get(cur.getAttribute('parent'));
      }
      return null;
    };
    const layers = cells.filter(c => c.getAttribute('parent') === '0' &&
      c.getAttribute('vertex') !== '1' && c.getAttribute('edge') !== '1');
    const list = $('.lyr-list', panel);
    const hide = (c, on) => {
      [c.getAttribute('id'), c.getAttribute('id') + '~t', c.getAttribute('id') + '~e'].forEach(k => {
        const el = svgByCell.get(k);
        if (el) el.style.display = on ? 'none' : '';
      });
    };
    if (!layers.length) {
      list.innerHTML = '<div class="lyr-empty">слоёв нет — один лист</div>';
    } else {
      layers.forEach((layer, li) => {
        const row = document.createElement('label');
        row.className = 'lyr-row';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.checked = true;
        const nm = document.createElement('span');
        const raw = plain(layer.getAttribute('value')).trim();
        nm.textContent = (!raw || /^\d+$/.test(raw))
          ? (layers.length === 1 ? 'основной слой' : 'слой ' + (li + 1)) : raw;
        const cnt = document.createElement('i');
        const kids = cells.filter(c => layerOf(c) === layer && (c.getAttribute('vertex') === '1' || c.getAttribute('edge') === '1'));
        cnt.textContent = String(kids.length);
        cb.addEventListener('change', () => kids.forEach(c => hide(c, !cb.checked)));
        row.append(cb, nm, cnt);
        list.appendChild(row);
      });
    }

    const prop = $('.lyr-prop', panel);
    const show = el => {
      const id = el.getAttribute('data-cell') || '';
      const c = byId.get(id);
      [...wrap.querySelectorAll('.nd.sel')].forEach(n => n.classList.remove('sel'));
      if (!c) { prop.innerHTML = '<div class="lyr-empty">щелкните фигуру или связь</div>'; return; }
      if (el.classList.contains('nd')) el.classList.add('sel');
      const st = c.getAttribute('style') || '';
      const isEdge = c.getAttribute('edge') === '1';
      const rows = [
        ['тип', isEdge ? 'связь' : 'фигура'],
        ['id', id],
        ['подпись', plain(c.getAttribute('value')) || '—'],
      ];
      if (isEdge) rows.push(['из', c.getAttribute('source') || '—'], ['в', c.getAttribute('target') || '—']);
      const stl = st.split(';').filter(Boolean).slice(0, 8).join('; ') + (st.split(';').filter(Boolean).length > 8 ? ' …' : '');
      prop.innerHTML = rows.map(([k, v]) =>
        `<div class="pr"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('') +
        `<div class="pr st"><span>стиль</span><code>${esc(stl || '—')}</code></div>`;
    };
    wrap.addEventListener('click', e => {
      if (e.target.closest && e.target.closest('.ws-layers')) return;
      const el = e.target.closest ? e.target.closest('[data-cell]') : null;
      if (el && !wrap.classList.contains('with-panel')) {
        wrap.classList.add('with-panel');
        if (layersBtn) layersBtn.classList.add('on');
      }
      show(el);
    });
  }

  /* ---------- PDF: растр страницы + минимальный PDF (без внешних библиотек) ---------- */
  function jpegToPdf(jpeg, pxW, pxH, pageW, pageH, wPt, hPt, xPt, yPt) {
    const enc = s => { const a = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) a[i] = s.charCodeAt(i) & 0xff; return a; };
    const parts = []; const offs = []; let len = 0;
    const add = u8 => { parts.push(u8); len += u8.length; };
    add(enc('%PDF-1.4\n%\xE2\xE3\xCF\xD3\n'));
    offs[1] = len; add(enc('1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n'));
    offs[2] = len; add(enc('2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n'));
    offs[3] = len; add(enc(`3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${pageW.toFixed(2)} ${pageH.toFixed(2)}] /Resources << /XObject << /Im0 5 0 R >> >> /Contents 4 0 R >>\nendobj\n`));
    const content = `q\n${wPt.toFixed(2)} 0 0 ${hPt.toFixed(2)} ${xPt.toFixed(2)} ${yPt.toFixed(2)} cm\n/Im0 Do\nQ\n`;
    offs[4] = len; add(enc(`4 0 obj\n<< /Length ${content.length} >>\nstream\n${content}endstream\nendobj\n`));
    offs[5] = len; add(enc(`5 0 obj\n<< /Type /XObject /Subtype /Image /Width ${pxW} /Height ${pxH} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${jpeg.length} >>\nstream\n`));
    add(jpeg); add(enc('\nendstream\nendobj\n'));
    const xref = len;
    let x = 'xref\n0 6\n0000000000 65535 f \n';
    for (let i = 1; i <= 5; i++) x += String(offs[i]).padStart(10, '0') + ' 00000 n \n';
    add(enc(x));
    add(enc(`trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`));
    const out = new Uint8Array(len); let p = 0;
    parts.forEach(u => { out.set(u, p); p += u.length; });
    return out;
  }

  function downloadPdf(svg, name) {
    const vb = (svg.getAttribute('viewBox') || '0 0 1000 700').split(/\s+/).map(Number);
    const A4 = { w: 595.28, h: 841.89 };
    const page = vb[3] / vb[2] > 1 ? { w: A4.w, h: A4.h } : { w: A4.h, h: A4.w };
    const margin = 20;
    const k = Math.min((page.w - margin * 2) / vb[2], (page.h - margin * 2) / vb[3]);
    const wPt = vb[2] * k, hPt = vb[3] * k;
    const xPt = (page.w - wPt) / 2, yPt = (page.h - hPt) / 2;
    const pxW = Math.max(400, Math.round(wPt * 260 / 72));
    const pxH = Math.max(300, Math.round(hPt * 260 / 72));
    const clone = svg.cloneNode(true);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('width', pxW); clone.setAttribute('height', pxH);
    const data = '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(clone);
    const img = new Image();
    const url = URL.createObjectURL(new Blob([data], { type: 'image/svg+xml;charset=utf-8' }));
    img.onload = () => {
      const c = document.createElement('canvas');
      c.width = pxW; c.height = pxH;
      const ctx = c.getContext('2d');
      ctx.fillStyle = '#0d0f0c';
      ctx.fillRect(0, 0, pxW, pxH);
      ctx.drawImage(img, 0, 0, pxW, pxH);
      c.toBlob(async b => {
        const jpeg = new Uint8Array(await b.arrayBuffer());
        const pdf = jpegToPdf(jpeg, pxW, pxH, page.w, page.h, wPt, hPt, xPt, yPt);
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([pdf], { type: 'application/pdf' }));
        a.download = (name || 'diagram').replace(/\.[^.]+$/, '') + '.pdf';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 4000);
        toast('PDF сохранён');
      }, 'image/jpeg', 0.94);
      URL.revokeObjectURL(url);
    };
    img.onerror = () => { toast('не удалось собрать PDF'); URL.revokeObjectURL(url); };
    img.src = url;
  }

  function downloadSvg(svg, name) {
    const clone = svg.cloneNode(true);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('width', '1400');
    clone.setAttribute('height', '900');
    const data = '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(clone);
    const blob = new Blob([data], { type: 'image/svg+xml' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (name || 'diagram').replace(/\.[^.]+$/, '') + '.svg';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    toast('SVG сохранён');
  }

  function downloadPng(svg, name) {
    const clone = svg.cloneNode(true);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('width', '1600');
    clone.setAttribute('height', '1000');
    const data = '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(clone);
    const img = new Image();
    const url = URL.createObjectURL(new Blob([data], { type: 'image/svg+xml;charset=utf-8' }));
    img.onload = () => {
      const c = document.createElement('canvas');
      c.width = 1600; c.height = 1000;
      const ctx = c.getContext('2d');
      ctx.fillStyle = '#0d0f0c';
      ctx.fillRect(0, 0, c.width, c.height);
      ctx.drawImage(img, 0, 0, c.width, c.height);
      c.toBlob(b => {
        const a = document.createElement('a');
        a.href = URL.createObjectURL(b);
        a.download = (name || 'diagram').replace(/\.[^.]+$/, '') + '.png';
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 4000);
        toast('PNG сохранён');
      }, 'image/png');
      URL.revokeObjectURL(url);
    };
    img.onerror = () => { toast('не удалось собрать PNG'); URL.revokeObjectURL(url); };
    img.src = url;
  }

  /* ---------- открытие/закрытие ---------- */
  function setOpen(v) {
    state.open = !!v;
    aside.classList.toggle('open', state.open);
    document.body.classList.toggle('ws-open', state.open);
    if (state.open) {
      ensureExplorer();
      renderTabs();
      if (!cache.has(state.active)) renderView();
      else renderView();
      if (!state.tree) loadTree(false);
    }
    save();
  }
  function toggleOpen() { setOpen(!state.open); }
  function setFull(v) {
    state.full = !!v;
    aside.classList.toggle('fs', state.full);
    document.body.classList.toggle('ws-full', state.full);
    save();
  }
  function setWidth(w) {
    state.width = Math.max(340, Math.min(1400, Math.round(w)));
    document.documentElement.style.setProperty('--ws-w', state.width + 'px');
  }

  /* ---------- события ---------- */
  $('#ws-hide', aside).addEventListener('click', () => setOpen(false));
  rail.addEventListener('click', () => setOpen(true));
  $('#ws-full', aside).addEventListener('click', () => setFull(!state.full));

  const grip = $('#ws-grip', aside);
  let gripDrag = null;
  grip.addEventListener('pointerdown', e => {
    gripDrag = { x: e.clientX, w: state.width };
    aside.classList.add('gripping');
    try { grip.setPointerCapture(e.pointerId); } catch (err) { /* синтетические события */ }
  });
  grip.addEventListener('pointermove', e => {
    if (!gripDrag) return;
    setWidth(gripDrag.w - (e.clientX - gripDrag.x));
  });
  grip.addEventListener('pointerup', () => { gripDrag = null; aside.classList.remove('gripping'); save(); });

  document.addEventListener('keydown', e => {
    const ctrl = e.ctrlKey || e.metaKey;
    if (ctrl && e.shiftKey && (e.key === 'E' || e.key === 'e' || e.key === 'У' || e.key === 'у')) {
      e.preventDefault(); toggleOpen(); return;
    }
    if (ctrl && e.shiftKey && (e.key === 'F' || e.key === 'f' || e.key === 'А' || e.key === 'а')) {
      if (!state.open) return;
      e.preventDefault(); setFull(!state.full); return;
    }
    if (ctrl && !e.shiftKey && (e.key === 'w' || e.key === 'W' || e.key === 'ц' || e.key === 'Ц')) {
      if (!state.open) return;
      e.preventDefault(); closeTab(state.active); return;
    }
    if (ctrl && e.key === 'Tab') {
      if (!state.open) return;
      e.preventDefault(); cycle(e.shiftKey ? -1 : 1); return;
    }
  });

  /* ---------- запуск ---------- */
  load();
  setWidth(state.width);
  aside.classList.toggle('fs', state.full);
  document.body.classList.toggle('ws-full', state.full);
  ensureExplorer();
  if (!state.tabs.length) state.active = 'explorer';
  if (!state.tabs.some(t => t.id === state.active)) state.active = state.tabs[0].id;
  renderTabs();
  if (state.open) setOpen(true);
  rootEl.textContent = state.treePath || '—';

  window.StickWS = {
    open: () => setOpen(true),
    close: () => setOpen(false),
    toggle: toggleOpen,
    openFile,
    closeTab,
    openSandbox,
    state: () => ({ open: state.open, width: state.width, full: state.full, tabs: state.tabs.map(t => ({ id: t.id, kind: t.kind, path: t.path, pinned: t.pinned })), active: state.active }),
  };
})();
