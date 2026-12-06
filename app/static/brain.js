/* brain.js — мозг-кнопка + полноэкранный граф знаний стика.
   Кнопка: свободное перетаскивание (место запоминается, ПИН в настройках тоже сохраняет),
   двойной клик — граф. Граф: repulsion / springs / collision по сетке, alpha-затухание,
   Canvas 2D + rAF, спящий режим; живые настройки в localStorage. */
(function () {
  if (window.__stickBrain) return;
  window.__stickBrain = true;

  var dpr = Math.min(window.devicePixelRatio || 1, 2);

  /* ============================================================ brain button */
  var SIZE = 188;
  /* PAD — невидимый запас вокруг мозга: в нём живут аура и drop-shadow,
     поэтому свет не обрезается ни канвасом, ни краем окна */
  var PAD = 48;
  var POS_KEY = 'stick.brain.pos';
  var host = document.createElement('div');
  host.id = 'brainBtn';
  host.setAttribute('role', 'button');
  host.setAttribute('tabindex', '0');
  host.setAttribute('aria-label', 'граф знаний — двойной клик');
  host.innerHTML = '<span class="bhint">граф знаний</span>';
  var hintEl = host.firstChild;
  var cv = document.createElement('canvas');
  cv.width = (SIZE + PAD * 2) * dpr; cv.height = (SIZE + PAD * 2) * dpr;
  host.insertBefore(cv, host.firstChild);
  /* якорь — сцена: положение считается в её координатах и масштабируется вместе
     с интерфейсом; сам орб остаётся fixed, иначе край сцены (overflow:hidden)
     обрезал бы ауру */
  var hostStage = document.getElementById('stage');
  document.body.appendChild(host);

  var ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, PAD * dpr, PAD * dpr);

  var C = { primary: '#e8c877', secondary: '#a07d3c', accent: '#fff3d2' };
  var cx0 = SIZE / 2, brainR = SIZE * 0.305;

  function hex(h) {
    var m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(h);
    return { r: parseInt(m[1], 16), g: parseInt(m[2], 16), b: parseInt(m[3], 16) };
  }
  var PR = hex(C.primary), SE = hex(C.secondary), AC = hex(C.accent);

  function surf(theta, phi) {
    var rx = 1.0, ry = .76, rz = 1.14;
    var sp = Math.sin(phi), cp = Math.cos(phi), st = Math.sin(theta), ct = Math.cos(theta);
    var x = rx * sp * ct, y = ry * cp, z = rz * sp * st;
    var topness = Math.max(0, cp);
    var fissure = .20 * topness * topness * Math.exp(-st * st * 15);
    var gyri = Math.sin(theta * 8 + phi * 3) * Math.cos(phi * 5 + theta * 2) * .055
             + Math.sin(theta * 12 - phi * 7) * .035
             + Math.cos(theta * 5 + phi * 9) * Math.sin(phi * 4) * .045;
    var fr = .07 * Math.max(0, st) * sp, oc = .09 * Math.max(0, -st) * sp;
    var te = .05 * Math.abs(ct) * Math.max(0, -cp + .3);
    var m = 1 - fissure + gyri + fr + oc + te;
    return { x: x * m, y: y * m, z: z * m };
  }

  var bnodes = [], bedges = [];
  (function () {
    var n = 200, ga = Math.PI * (3 - Math.sqrt(5));
    for (var i = 0; i < n; i++) {
      var t = i / (n - 1), phi = Math.acos(1 - 2 * t), th = ga * i;
      var p = surf(th, phi);
      bnodes.push({ x: p.x * brainR, y: p.y * brainR, z: p.z * brainR,
        s: 1.15 + Math.random() * 1.5, ph: Math.random() * 6.283,
        ps: .6 + Math.random() * .8, br: .55 + Math.random() * .45 });
    }
    for (var k = 0; k < Math.floor(n * .13); k++) {
      var phi2 = Math.acos(1 - 2 * Math.random()), th2 = Math.random() * 6.283, r = .3 + Math.random() * .4;
      var p2 = surf(th2, phi2);
      bnodes.push({ x: p2.x * brainR * r, y: p2.y * brainR * r, z: p2.z * brainR * r,
        s: .85 + Math.random() * .85, ph: Math.random() * 6.283,
        ps: .4 + Math.random() * .5, br: .25 + Math.random() * .3, deep: 1 });
    }
    var seen = {}, maxD = brainR * .44;
    for (var i2 = 0; i2 < bnodes.length; i2++) {
      var ds = [];
      for (var j = 0; j < bnodes.length; j++) {
        if (i2 === j) continue;
        var dx = bnodes[i2].x - bnodes[j].x, dy = bnodes[i2].y - bnodes[j].y,
            dz = bnodes[i2].z - bnodes[j].z;
        var d = Math.hypot(dx, dy, dz);
        if (d < maxD) ds.push({ j: j, d: d });
      }
      ds.sort(function (a, b) { return a.d - b.d; });
      for (var q = 0; q < Math.min(4, ds.length); q++) {
        var key = i2 < ds[q].j ? i2 + '-' + ds[q].j : ds[q].j + '-' + i2;
        if (!seen[key]) { seen[key] = 1; bedges.push([i2, ds[q].j]); }
      }
    }
  })();

  var impulses = [];
  (function regenImpulses() {
    impulses = [];
    var count = Math.min(46, Math.floor(bedges.length * .18));
    for (var i = 0; i < count; i++) {
      impulses.push({ e: Math.floor(Math.random() * bedges.length), p: Math.random(),
        sp: .28 + Math.random() * .55, sz: 1.3 + Math.random() * 1.7 });
    }
  })();

  var rotX = -.18, rotY = 0, targX = 0, targY = 0, hovered = false, hoverMix = 0;
  var clickedAt = -9e9, t0 = performance.now();

  function project(x, y, z, rx, ry) {
    var cy = Math.cos(ry), sy = Math.sin(ry);
    var x1 = x * cy + z * sy, z1 = -x * sy + z * cy;
    var cx = Math.cos(rx), sx = Math.sin(rx);
    var y2 = y * cx - z1 * sx, z2 = y * sx + z1 * cx;
    var sc = 1 - z2 * .00092;
    return { x: cx0 + x1 * sc, y: cx0 - y2 * sc, z: z2, sc: sc };
  }

  function brainFrame() {
    requestAnimationFrame(brainFrame);
    if (document.hidden || host.style.display === 'none') return;
    var now = performance.now(), time = (now - t0) / 1000;
    hoverMix += ((hovered ? 1 : 0) - hoverMix) * .08;
    rotY += .0036 * (1 + hoverMix * .5);
    rotX += (targX - rotX) * .06;
    var ry = rotY + targY, rx = rotX + Math.sin(time * .3) * .1 - .12;
    var cp = Math.exp(-(now - clickedAt) / 340);

    ctx.clearRect(-PAD, -PAD, SIZE + PAD * 2, SIZE + PAD * 2);
    ctx.globalCompositeOperation = 'lighter';

    var aura = ctx.createRadialGradient(cx0, cx0, brainR * .15, cx0, cx0, brainR * 2.3);
    var ai = .13 + hoverMix * .10 + cp * .30;
    aura.addColorStop(0, 'rgba(' + PR.r + ',' + PR.g + ',' + PR.b + ',' + ai + ')');
    aura.addColorStop(.45, 'rgba(' + SE.r + ',' + SE.g + ',' + SE.b + ',' + (ai * .45) + ')');
    aura.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = aura; ctx.fillRect(-PAD, -PAD, SIZE + PAD * 2, SIZE + PAD * 2);

    var pj = bnodes.map(function (n) {
      var p = project(n.x, n.y, n.z, rx, ry);
      return { n: n, x: p.x, y: p.y, z: p.z, sc: p.sc };
    });

    for (var e = 0; e < bedges.length; e++) {
      var A = pj[bedges[e][0]], B = pj[bedges[e][1]];
      var dp = Math.max(.1, Math.min(1, ((A.z + B.z) / 2 + brainR * 1.6) / (brainR * 3.2)));
      var al = (.11 + hoverMix * .08 + cp * .30) * dp;
      ctx.strokeStyle = 'rgba(' + SE.r + ',' + SE.g + ',' + SE.b + ',' + al + ')';
      ctx.lineWidth = 1.1 * ((A.sc + B.sc) / 2);
      ctx.beginPath(); ctx.moveTo(A.x, A.y); ctx.lineTo(B.x, B.y); ctx.stroke();
    }

    pj.sort(function (a, b) { return b.z - a.z; });
    for (var i = 0; i < pj.length; i++) {
      var P = pj[i], n = P.n;
      var pl = .5 + .5 * Math.sin(time * n.ps + n.ph);
      var dp2 = Math.max(.18, Math.min(1, (P.z + brainR * 1.6) / (brainR * 3.2)));
      var size = n.s * P.sc * (1 + pl * .32) * (1 + cp * 1.1) * (n.deep ? .65 : 1);
      var int_ = dp2 * n.br * (.68 + pl * .32) * (1 + hoverMix * .35 + cp * 1.9) * (n.deep ? .55 : 1);

      var glow = size * (4.4 + cp * 4);
      var g = ctx.createRadialGradient(P.x, P.y, 0, P.x, P.y, glow);
      g.addColorStop(0, 'rgba(' + PR.r + ',' + PR.g + ',' + PR.b + ',' + (.50 * int_) + ')');
      g.addColorStop(.3, 'rgba(' + PR.r + ',' + PR.g + ',' + PR.b + ',' + (.16 * int_) + ')');
      g.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = g; ctx.beginPath(); ctx.arc(P.x, P.y, glow, 0, 6.283); ctx.fill();

      var core = ctx.createRadialGradient(P.x - size * .3, P.y - size * .3, 0, P.x, P.y, Math.max(.6, size));
      core.addColorStop(0, 'rgba(255,252,240,' + Math.min(1, int_ * 1.15) + ')');
      core.addColorStop(.42, 'rgba(' + PR.r + ',' + PR.g + ',' + PR.b + ',' + int_ + ')');
      core.addColorStop(1, 'rgba(' + SE.r + ',' + SE.g + ',' + SE.b + ',' + (int_ * .5) + ')');
      ctx.fillStyle = core; ctx.beginPath(); ctx.arc(P.x, P.y, Math.max(.6, size), 0, 6.283); ctx.fill();
    }

    var spMul = (hovered ? 1.8 : 1) * (1 + cp * 2.2);
    for (var im = 0; im < impulses.length; im++) {
      var imp = impulses[im];
      imp.p += imp.sp * .016 * spMul;
      if (imp.p >= 1) { imp.e = Math.floor(Math.random() * bedges.length); imp.p = 0; imp.sp = .28 + Math.random() * .55; }
      var AB = bedges[imp.e], PA = pj[AB[0]], PB = pj[AB[1]];
      if (!PA || !PB) continue;
      var x = PA.x + (PB.x - PA.x) * imp.p, y = PA.y + (PB.y - PA.y) * imp.p;
      var z = PA.z + (PB.z - PA.z) * imp.p;
      var dp3 = Math.max(.2, Math.min(1, (z + brainR * 1.6) / (brainR * 3.2)));
      var it = Math.sin(imp.p * Math.PI) * dp3 * (1 + cp * 2.4);
      var sz = imp.sz * ((PA.sc + PB.sc) / 2) * (1 + cp * .7);
      var gg = ctx.createRadialGradient(x, y, 0, x, y, sz * 5);
      gg.addColorStop(0, 'rgba(' + AC.r + ',' + AC.g + ',' + AC.b + ',' + (.95 * it) + ')');
      gg.addColorStop(.22, 'rgba(' + PR.r + ',' + PR.g + ',' + PR.b + ',' + (.5 * it) + ')');
      gg.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = gg; ctx.beginPath(); ctx.arc(x, y, sz * 5, 0, 6.283); ctx.fill();
      ctx.fillStyle = 'rgba(255,255,245,' + Math.min(1, it * 1.2) + ')';
      ctx.beginPath(); ctx.arc(x, y, Math.max(.4, sz * .8), 0, 6.283); ctx.fill();
    }
    ctx.globalCompositeOperation = 'source-over';
  }
  brainFrame();

  /* ---------- свободное положение кнопки (никакой пружины домой) ---------- */
  var st = { x: 0, y: 0, tx: 0, ty: 0, vx: 0, vy: 0, drag: false, moved: 0 };
  window.__stickBrainState = st;

  function stageSize() {
    return hostStage ? { w: hostStage.clientWidth, h: hostStage.clientHeight }
                     : { w: window.innerWidth, h: window.innerHeight };
  }
  /* сцена ходит в масштабе: курсорные пиксели переводим в её координаты */
  function uiScale() {
    if (!hostStage) return 1;
    var r = hostStage.getBoundingClientRect();
    var sc = r.width / (hostStage.clientWidth || 1920);
    return (sc > 0 && isFinite(sc)) ? sc : 1;
  }
  function maxX() { return Math.max(PAD, stageSize().w - SIZE - PAD); }
  function maxY() { return Math.max(PAD, stageSize().h - SIZE - PAD); }
  function clampX(x) { return Math.max(PAD, Math.min(maxX(), x)); }
  function clampY(y) { return Math.max(PAD, Math.min(maxY(), y)); }

  function readPos() {
    try {
      var p = JSON.parse(localStorage.getItem(POS_KEY) || 'null');
      if (!p) return null;
      if (typeof p.rx === 'number' && typeof p.ry === 'number') {
        return { x: PAD + p.rx * (maxX() - PAD),
                 y: PAD + p.ry * (maxY() - PAD) };
      }
      if (typeof p.x === 'number' && typeof p.y === 'number') return { x: p.x, y: p.y };
    } catch (e) {}
    return null;
  }
  function savePos() {
    try {
      var mx = Math.max(1, maxX() - PAD), my = Math.max(1, maxY() - PAD);
      localStorage.setItem(POS_KEY, JSON.stringify({
        rx: +(Math.max(0, Math.min(1, (st.x - PAD) / mx))).toFixed(4),
        ry: +(Math.max(0, Math.min(1, (st.y - PAD) / my))).toFixed(4)
      }));
    } catch (e) {}
  }

  var initPos = readPos() || { x: PAD + 20, y: maxY() - 24 };
  st.x = st.tx = clampX(initPos.x);
  st.y = st.ty = clampY(initPos.y);

  var L = { left: 0, top: 0, sc: 1 };
  function syncLayout() {
    if (!hostStage) return;
    var r = hostStage.getBoundingClientRect();
    var sc = r.width / (hostStage.clientWidth || 1920);
    if (!isFinite(sc) || sc <= 0) sc = 1;
    if (Math.abs(r.left - L.left) > .5 || Math.abs(r.top - L.top) > .5 ||
        Math.abs(sc - L.sc) > .002) {
      L.left = r.left; L.top = r.top; L.sc = sc; place();
    }
  }
  function place() {
    var sc = L.sc || 1;
    var px = L.left + st.x * sc, py = L.top + st.y * sc;
    host.style.transformOrigin = '0 0';
    host.style.transform = 'translate3d(' + px + 'px,' + py + 'px,0) rotate(' +
      Math.max(-7, Math.min(7, st.vx * 1.5)) + 'deg) scale(' +
      ((st.drag ? 1.05 : 1) * sc) + ')';
  }
  syncLayout();
  place();

  /* Кнопка живёт только на «экране» — там, где чат и панели. Под любым
     открытым меню/листом (настройки, библиотека, провайдеры, палитра, попапы,
     полноэкранный граф) её нет: иначе орб висит поверх настроек. Скрытие через
     display:none заодно останавливает отрисовку (см. brainFrame). */
  var HIDE_WHEN_OPEN = '.sheet.open,.library.open,.palette.open,.pop.open,.kgScrim.open,.ask-modal.open';
  var bVisible = true;
  function syncVisible() {
    var hide = false;
    try { hide = !!document.querySelector(HIDE_WHEN_OPEN); } catch (e) { hide = false; }
    if (hide === !bVisible) return;
    bVisible = !hide;
    host.style.display = bVisible ? '' : 'none';
    host.setAttribute('aria-hidden', bVisible ? 'false' : 'true');
    if (bVisible) place();
  }
  setInterval(syncVisible, 180);

  var hintTimer = 0;
  function flashHint(text) {
    hintEl.textContent = text;
    hintEl.classList.add('show');
    clearTimeout(hintTimer);
    hintTimer = setTimeout(function () {
      hintEl.classList.remove('show');
      hintEl.textContent = 'граф знаний';
    }, 1500);
  }

  window.addEventListener('resize', function () {
    st.x = clampX(st.x); st.y = clampY(st.y);
    st.tx = clampX(st.tx); st.ty = clampY(st.ty);
    place();
  });

  /* плавное следование за курсором, без возврата в угол */
  (function follow() {
    requestAnimationFrame(follow);
    syncLayout();
    if (st.drag) {
      st.x += (st.tx - st.x) * .45;
      st.y += (st.ty - st.y) * .45;
      st.vx = (st.tx - st.x) * .20;
      st.vy = (st.ty - st.y) * .20;
      place();
    } else if (Math.abs(st.tx - st.x) > .3 || Math.abs(st.ty - st.y) > .3) {
      st.x += (st.tx - st.x) * .30;
      st.y += (st.ty - st.y) * .30;
      place();
    }
  })();

  function ping() {
    clickedAt = performance.now();
    host.classList.remove('ping'); void host.offsetWidth; host.classList.add('ping');
  }

  var downAt = 0, downX = 0, downY = 0;
  host.addEventListener('pointerdown', function (e) {
    if (e.target.closest('.bhint')) return;
    e.preventDefault();
    try { host.setPointerCapture(e.pointerId); } catch (err) {}
    st.drag = true; host.classList.add('dragging');
    downAt = performance.now(); downX = e.clientX; downY = e.clientY; st.moved = 0;
    st.tx = st.x; st.ty = st.y;
  });
  host.addEventListener('pointermove', function (e) {
    if (!st.drag) return;
    st.moved = Math.max(st.moved, Math.hypot(e.clientX - downX, e.clientY - downY));
    var sc = uiScale();
    st.tx = clampX(st.tx + (e.clientX - downX) / sc);
    st.ty = clampY(st.ty + (e.clientY - downY) / sc);
    downX = e.clientX; downY = e.clientY;
  });
  host.addEventListener('pointerup', function () {
    if (!st.drag) return;
    st.drag = false; host.classList.remove('dragging');
    st.x = st.tx; st.y = st.ty; place();
    savePos();
    if (st.moved < 8 && performance.now() - downAt < 600) ping();
  });
  host.addEventListener('dblclick', function (e) { e.preventDefault(); openGraph(); });
  host.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { e.preventDefault(); openGraph(); }
    if (e.key === ' ') { e.preventDefault(); ping(); }
  });
  host.addEventListener('mouseenter', function () { hovered = true; });
  host.addEventListener('mouseleave', function () { hovered = false; targX = 0; targY = 0; });
  window.addEventListener('mousemove', function (e) {
    var r = host.getBoundingClientRect();
    var mx = (e.clientX - (r.left + r.width / 2)) / (r.width / 2);
    var my = (e.clientY - (r.top + r.height / 2)) / (r.height / 2);
    if (Math.abs(mx) < 1.6 && Math.abs(my) < 1.6) {
      targY = Math.max(-.55, Math.min(.55, mx * .45));
      targX = Math.max(-.35, Math.min(.35, my * .3));
    }
  });

  /* ПИН (кнопка в доке интерфейса) сохраняет и раскладку окон, и место мозга */
  document.addEventListener('click', function (e) {
    var t = e.target && e.target.closest ? e.target.closest('#dock-pin,#ss-pin-layout') : null;
    if (!t) return;
    savePos();
    if (!st.drag) { st.tx = clampX(st.x); st.ty = clampY(st.y); }
    flashHint('место закреплено');
    ping();
  }, true);

  /* ============================================================ overlay */
  var scrim = document.createElement('div');
  scrim.className = 'kgScrim';
  scrim.innerHTML = [
    '<div class="kgPanel" role="dialog" aria-modal="true" aria-label="граф знаний">',
    '  <div class="kgHead">',
    '    <div class="ttl"><b>граф знаний</b><span>main · память и скиллы</span></div>',
    '    <div class="kgSel"><label for="kgProv">провайдер</label><select id="kgProv"></select></div>',
    '    <div class="kgSel"><label for="kgModel">модель</label><select id="kgModel"></select></div>',
    '    <button class="kgBtn gold" id="kgBuild">собрать граф</button>',
    '    <button type="button" class="kgBadge" id="kgFlag" title="клик — включить граф в контексте чата"><i></i>shadow</button>',
    '    <button class="kgBtn ghost" id="kgShadow" aria-pressed="true" title="что уйдёт в контекст для запроса">shadow-запрос</button>',
    '    <button class="kgBtn ghost" id="kgWebBtn" aria-pressed="false" title="глубокий поиск: страницы → факты в граф">поиск</button>',
    '    <button class="kgBtn ghost" id="kgDomBtn" aria-pressed="false" title="предметные области: готовые наборы фактов">домены</button>',
    '    <button class="kgBtn ghost" id="kgCfgBtn" aria-pressed="false" title="настройки физики и подписей">вид</button>',
    '    <button class="kgBtn ghost" id="kgFit" title="уместить граф">уместить</button>',
    '    <button class="kgBtn ghost" id="kgClose">закрыть</button>',
    '  </div>',
    '  <div class="kgBody">',
    '    <div class="kgCanvasWrap" id="kgWrap">',
    '      <canvas id="kgCanvas"></canvas>',
    '      <div class="kgState" id="kgState"><i></i><span>загрузка…</span></div>',
    '      <div class="kgSearch"><input id="kgFind" placeholder="найти узел" autocomplete="off"><kbd>/</kbd></div>',
    '      <div class="kgCfg" id="kgCfg">',
    '        <div class="cg"><span>сила отталкивания</span><b id="cfgRep">6000</b></div>',
    '        <input type="range" id="cfgRepR" min="1000" max="30000" step="500" value="6000" aria-label="сила отталкивания">',
    '        <div class="cg"><span>показывать текст</span>',
    '          <button class="kgSw" id="cfgLabels" role="switch" aria-checked="true" aria-label="показывать текст"><i></i></button>',
    '        </div>',
    '        <div class="cg"><span>порог зума для текста</span><b id="cfgZoom">1.05</b></div>',
    '        <input type="range" id="cfgZoomR" min="0.4" max="3" step="0.05" value="1.05" aria-label="порог зума для текста">',
    '        <div class="cfgFoot"><span id="cfgFps">— fps</span><span id="cfgK">zoom 1.00×</span></div>',
    '        <button class="kgBtn ghost" id="cfgReset" title="вернуть настройки и раскладку">сбросить вид</button>',
    '      </div>',
    '      <div class="kgWeb" id="kgWeb">',
    '        <div class="dh">глубокий поиск</div>',
    '        <input class="kgWi" id="kgWq" placeholder="что найти в интернете" spellcheck="false">',
    '        <div class="kgWrow">',
    '          <select id="kgWp"><option value="2">2 страницы</option><option value="3" selected>3 страницы</option><option value="5">5 страниц</option></select>',
    '          <label class="kgWchk"><input type="checkbox" id="kgWing" checked> в граф</label>',
    '          <button class="kgBtn gold" id="kgWgo">искать</button>',
    '        </div>',
    '        <div class="kgWres" id="kgWres"></div>',
    '        <div class="kgDomMsg" id="kgWmsg"></div>',
    '        <button class="kgBtn ghost" id="kgWopen" hidden>открыть выжимку</button>',
    '      </div>',
    '      <div class="kgDom" id="kgDom">',
    '        <div class="dh">предметные области</div>',
    '        <div class="kgDomList" id="kgDomList"></div>',
    '        <div class="kgDomMsg" id="kgDomMsg"></div>',
    '        <button class="kgBtn gold" id="kgDomAll">залить все домены</button>',
    '      </div>',
    '      <div class="kgTip" id="kgTip"></div>',
    '    </div>',
    '    <div class="kgCard" id="kgCard"></div>',
    '  </div>',
    '  <div class="kgDebug" id="kgDebug">',
    '    <div class="dh">',
    '      <input id="kgQ" placeholder="запрос: что найдётся в графе для этой фразы?">',
    '      <button class="kgBtn gold" id="kgRun">что уйдёт в контекст</button>',
    '      <span class="kgBadge" id="kgQState"><i></i>shadow</span>',
    '    </div>',
    '    <div class="kgDebugOut" id="kgQOut"></div>',
    '  </div>',
    '  <div class="kgFoot">',
    '    <span><b id="kgNodesN">—</b> узлов</span>',
    '    <span><b id="kgEdgesN">—</b> связей</span>',
    '    <span><b id="kgClustersN">—</b> кластеров</span>',
    '    <span title="связи, подтверждённые вторым проходом по корпусу"><b id="kgVerifiedN">—</b> подтверждено</span>',
    '    <span id="kgInjWrap" title="сколько раз память уходила в контекст чата"><b id="kgInj">—</b> инъекций сегодня<i id="kgInjDetail"></i></span>',
    '    <span id="kgSrc">сборка: —</span>',
    '    <div class="right"><span id="kgFps">— fps</span><span id="kgTok">—</span><span>палитра стика</span></div>',
    '  </div>',
    '</div>'
  ].join('');
  document.body.appendChild(scrim);

  var wrap = scrim.querySelector('#kgWrap');
  var kcv = scrim.querySelector('#kgCanvas');
  var kctx = kcv.getContext('2d');
  var tip = scrim.querySelector('#kgTip');
  var card = scrim.querySelector('#kgCard');
  var provSel = scrim.querySelector('#kgProv');
  var modelSel = scrim.querySelector('#kgModel');
  var buildBtn = scrim.querySelector('#kgBuild');
  var stateEl = scrim.querySelector('#kgState');
  var debugEl = scrim.querySelector('#kgDebug');
  var qInput = scrim.querySelector('#kgQ');
  var qOut = scrim.querySelector('#kgQOut');
  var qState = scrim.querySelector('#kgQState');
  var flagEl = scrim.querySelector('#kgFlag');
  /* shadow ↔ active: единственная точка включения графа в контекст чата */
  flagEl.addEventListener('click', function () {
    if (flagEl.disabled) return;
    var on = !!(G.meta && G.meta.graph_to_chat_enabled);
    flagEl.disabled = true;
    api('/api/settings', { method: 'POST', body: JSON.stringify({ graph_to_chat_enabled: on ? '0' : '1' }) })
      .then(function () {
        if (!G.meta) G.meta = {};
        G.meta.graph_to_chat_enabled = !on;
        refreshMetaUI();
        var note = stateEl && stateEl.querySelector('span');
        if (note) note.textContent = !on
          ? 'граф включён: подграф памяти уходит в контекст чата'
          : 'граф выключен: в контекст чата ничего не уходит';
      })
      .catch(function () { flagEl.title = 'не удалось сохранить настройку'; })
      .then(function () { flagEl.disabled = false; });
  });
  var findInput = scrim.querySelector('#kgFind');
  var cfgEl = scrim.querySelector('#kgCfg');
  var repOut = scrim.querySelector('#cfgRep');
  var repRange = scrim.querySelector('#cfgRepR');
  var zoomOut = scrim.querySelector('#cfgZoom');
  var zoomRange = scrim.querySelector('#cfgZoomR');
  var labelsSw = scrim.querySelector('#cfgLabels');
  var cfgFps = scrim.querySelector('#cfgFps');
  var cfgK = scrim.querySelector('#cfgK');
  var footFps = scrim.querySelector('#kgFps');

  /* ============================================================ graph state */
  var G = { nodes: [], edges: [], meta: null, byId: {} };
  var view = { x: 0, y: 0, k: 1 };
  var tview = { x: 0, y: 0, k: 1 };
  var hoverN = null, selN = null, selNb = null;
  var dragN = null, panning = null, pvel = { x: 0, y: 0 };
  var alpha = 1, ticks = 0, dirty = true;
  var userMoved = false;
  var didFit = false;
  var matchSet = null;
  var fps = 0, frameCount = 0, fpsT = 0, labelsDrawn = 0;

  var cfg = { repulsion: 6000, labels: true, labelZoom: 1.05 };
  try {
    var saved = JSON.parse(localStorage.getItem('stick.graph.cfg') || 'null');
    if (saved) {
      if (typeof saved.repulsion === 'number') cfg.repulsion = saved.repulsion;
      if (typeof saved.labels === 'boolean') cfg.labels = saved.labels;
      if (typeof saved.labelZoom === 'number') cfg.labelZoom = saved.labelZoom;
    }
  } catch (e) {}
  function saveCfg() {
    try { localStorage.setItem('stick.graph.cfg', JSON.stringify(cfg)); } catch (e) {}
  }

  var KIND_COLOR = {
    skill: '#e8c877', concept: 'rgba(201,162,75,.62)', entity: '#cbb27a',
    fact: '#ede6d6', project: '#d8b878', tool: '#c9b06a', model: '#e0c48a',
    person: '#9fc4b0', org: '#b7c9a8', cluster: '#9ec6cf'
  };

  /* спрайты узлов: рисуем градиенты один раз, дальше только drawImage */
  var spriteCache = {};
  function rgbOf(c) {
    var m = /^#([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(c);
    if (m) return [+('0x' + m[1]), +('0x' + m[2]), +('0x' + m[3])];
    m = /rgba?\(([^)]+)\)/.exec(c);
    if (m) {
      var p = m[1].split(',').map(function (x) { return parseInt(x, 10); });
      return [p[0], p[1], p[2]];
    }
    return [232, 200, 119];
  }
  function spriteFor(color) {
    var s = spriteCache[color];
    if (s) return s;
    var px = 128, half = px / 2, cv2 = document.createElement('canvas');
    cv2.width = px; cv2.height = px;
    var c2 = cv2.getContext('2d');
    var rgb = rgbOf(color), se = SE;
    var g = c2.createRadialGradient(half, half, 0, half, half, half);
    g.addColorStop(0, 'rgba(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ',.55)');
    g.addColorStop(.28, 'rgba(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ',.17)');
    g.addColorStop(1, 'rgba(0,0,0,0)');
    c2.fillStyle = g; c2.fillRect(0, 0, px, px);
    var coreR = half / 4.4;
    var core = c2.createRadialGradient(half - coreR * .3, half - coreR * .3, 0, half, half, coreR);
    core.addColorStop(0, 'rgba(255,252,240,.98)');
    core.addColorStop(.42, 'rgba(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ',1)');
    core.addColorStop(1, 'rgba(' + se.r + ',' + se.g + ',' + se.b + ',.5)');
    c2.fillStyle = core;
    c2.beginPath(); c2.arc(half, half, coreR, 0, 6.283); c2.fill();
    spriteCache[color] = cv2;
    return cv2;
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function api(path, opts) {
    return fetch(path, Object.assign({ headers: { 'Content-Type': 'application/json' } }, opts || {}))
      .then(function (r) { return r.json(); });
  }

  function fitCanvas() {
    var W = wrap.clientWidth || 1, H = wrap.clientHeight || 1;
    kcv.width = Math.round(W * dpr); kcv.height = Math.round(H * dpr);
    kcv.style.width = W + 'px'; kcv.style.height = H + 'px';
    kctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    dirty = true;
    return { W: W, H: H };
  }

  function nodeRadius(n) {
    return (n.kind === 'skill' ? 5.4 : 3.4) + Math.min(5, (n.weight || 1) * 1.2) +
           (n.is_important ? 2.4 : 0);
  }

  function prepare(g) {
    G.nodes = (g.nodes || []).map(function (n) {
      var o = Object.assign({}, n, { vx: 0, vy: 0 });
      o.r = nodeRadius(o);
      return o;
    });
    G.edges = (g.edges || []).filter(function (e) { return e.from_id !== e.to_id; });
    G.meta = g.meta || {};
    G.byId = {};
    G.nodes.forEach(function (n, i) { n._i = i; G.byId[n.id] = n; });
    alpha = 1; ticks = 0; dirty = true;
  }

  function refreshMetaUI() {
    scrim.querySelector('#kgNodesN').textContent = G.nodes.length || '—';
    scrim.querySelector('#kgEdgesN').textContent = G.edges.length || '—';
    var cnt = (G.meta && G.meta.counts) || {};
    scrim.querySelector('#kgClustersN').textContent = cnt.clusters || 0;
    scrim.querySelector('#kgVerifiedN').textContent = cnt.verified_edges || 0;
    var lb = G.meta && G.meta.last_build;
    scrim.querySelector('#kgSrc').textContent = lb
      ? 'сборка: ' + (lb.model || '—') + ' · ' + new Date((lb.finished || lb.started) * 1000)
          .toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
      : (G.nodes.length ? 'демо-данные' : 'сборка: —');
    var on = !!(G.meta && G.meta.graph_to_chat_enabled);
    flagEl.classList.toggle('live', on);
    flagEl.innerHTML = '<i></i>' + (on ? 'active' : 'shadow');
    flagEl.title = on ? 'граф подключён к контексту чата' : 'граф в контекст чата пока не отправляется';
    var inj = (G.meta && G.meta.injections) || {};
    var injEl = scrim.querySelector('#kgInj');
    if (injEl) {
      injEl.textContent = inj.today || 0;
      var detEl = scrim.querySelector('#kgInjDetail');
      if (detEl) {
        detEl.textContent = inj.today
          ? ' · ~' + (inj.avg_tokens || 0) + ' ток' +
            (inj.hit_rate == null ? '' : ' · ' + inj.hit_rate + '% полезно')
          : '';
      }
      var wrapEl = scrim.querySelector('#kgInjWrap');
      if (wrapEl) {
        wrapEl.title = 'сегодня ' + (inj.today || 0) + ' инъекций · в среднем ' +
          (inj.avg_nodes || 0) + ' узлов / ' + (inj.avg_tokens || 0) + ' токенов' +
          ' · всего ' + (inj.total || 0) +
          (inj.hit_rate == null ? ' · оценок пока нет' : ' · полезно в ' + inj.hit_rate + '%');
      }
    }
  }

  /* ---- предметные области: готовые наборы фактов, без модели ---- */
  var domEl = scrim.querySelector('#kgDom');
  var domList = scrim.querySelector('#kgDomList');
  var domMsg = scrim.querySelector('#kgDomMsg');
  var domBtn = scrim.querySelector('#kgDomBtn');
  var domAll = scrim.querySelector('#kgDomAll');

  function plur(n, one, few, many) {
    var m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
    return many;
  }

  function loadDomains() {
    if (!domList) return;
    domList.innerHTML = '<div class="kgDomRow"><div class="t"><b>загрузка…</b></div></div>';
    api('/api/graph/domains').then(function (r) {
      var packs = (r && r.packs) || [];
      domList.innerHTML = '';
      if (!packs.length) {
        domList.innerHTML = '<div class="kgDomRow"><div class="t"><b>домены не найдены</b><span>нет файлов knowledge/domains</span></div></div>';
        return;
      }
      packs.forEach(function (p) {
        var row = document.createElement('div');
        row.className = 'kgDomRow' + (p.imported ? ' done' : '');
        var e = p.entities || 0, rl = p.relations || 0;
        row.innerHTML = '<div class="t"><b>' + esc(p.title || p.id) + '</b><span>' +
          e + ' ' + plur(e, 'сущность', 'сущности', 'сущностей') + ' · ' +
          rl + ' ' + plur(rl, 'связь', 'связи', 'связей') +
          (p.imported ? ' · залито' : ' · не залито') + '</span></div>';
        var btn = document.createElement('button');
        btn.textContent = p.imported ? (p.changed ? 'обновить' : 'перелить') : 'залить';
        btn.addEventListener('click', function () { importDomain(p.id, btn); });
        row.appendChild(btn);
        domList.appendChild(row);
      });
    }).catch(function () { domMsg.textContent = 'список доменов не получен'; });
  }

  function importDomain(id, btn) {
    if (btn) { btn.disabled = true; btn.textContent = '…'; }
    domMsg.textContent = 'заливаю ' + id + '…';
    api('/api/graph/domains', { method: 'POST', body: JSON.stringify({ id: id }) })
      .then(function (r) {
        if (!r || !r.ok) throw new Error((r && r.error) || 'импорт не удался');
        domMsg.textContent = id + ': ' + (r.entities || 0) + ' сущностей, ' + (r.relations || 0) + ' связей';
        return loadGraph().then(loadDomains);
      })
      .catch(function (e) { domMsg.textContent = 'не вышло: ' + e.message; })
      .then(function () { if (btn) btn.disabled = false; });
  }

  if (domBtn) domBtn.addEventListener('click', function () {
    var on = !domEl.classList.contains('open');
    closePanes(domEl);
    domEl.classList.toggle('open', on);
    domBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    if (on) loadDomains();
  });
  if (domAll) domAll.addEventListener('click', function () {
    if (domAll.disabled) return;
    domAll.disabled = true;
    domMsg.textContent = 'заливаю все домены…';
    api('/api/graph/domains', { method: 'POST', body: JSON.stringify({ id: 'all' }) })
      .then(function (r) {
        if (!r || !r.ok) throw new Error((r && r.error) || 'импорт не удался');
        domMsg.textContent = 'залито: ' + (r.entities || 0) + ' сущностей, ' + (r.relations || 0) + ' связей';
        return loadGraph().then(loadDomains);
      })
      .catch(function (e) { domMsg.textContent = 'не вышло: ' + e.message; })
      .then(function () { domAll.disabled = false; });
  });

  /* ---- глубокий поиск: страницы → выжимка → факты в граф ---- */
  var webEl = scrim.querySelector('#kgWeb');
  var webBtn = scrim.querySelector('#kgWebBtn');
  var webQ = scrim.querySelector('#kgWq');
  var webP = scrim.querySelector('#kgWp');
  var webIng = scrim.querySelector('#kgWing');
  var webGo = scrim.querySelector('#kgWgo');
  var webRes = scrim.querySelector('#kgWres');
  var webMsg = scrim.querySelector('#kgWmsg');
  var webOpen = scrim.querySelector('#kgWopen');
  var webFile = '';

  function closePanes(keep) {
    [['#kgWeb', webEl], ['#kgDom', domEl], ['#kgCfg', cfgEl]].forEach(function (p) {
      if (!p[1] || p[1] === keep) return;
      p[1].classList.remove('open');
    });
    [['#kgWebBtn', webBtn], ['#kgDomBtn', domBtn], ['#kgCfgBtn', cfgEl]].forEach(function (p) {
      var el = scrim.querySelector(p[0]);
      if (el && p[1] !== keep) el.setAttribute('aria-pressed', 'false');
    });
  }

  function webRender(r) {
    webRes.innerHTML = '';
    if (!r || !r.ok) {
      webMsg.textContent = (r && r.error) || 'поиск не удался';
      return;
    }
    (r.pages || []).forEach(function (p) {
      var a = document.createElement('a');
      a.className = 'kgWp' + (p.ok ? '' : ' bad');
      a.href = p.url; a.target = '_blank'; a.rel = 'noopener';
      a.innerHTML = '<b>' + esc(p.title || p.url) + '</b><span>' +
        (p.chars || 0) + ' симв. · ' + esc((p.url || '').replace(/^https?:\/\//, '').slice(0, 46)) + '</span>';
      webRes.appendChild(a);
    });
    var sum = document.createElement('div');
    sum.className = 'kgWsum';
    sum.textContent = r.entities + ' сущностей · ' + r.relations + ' связей' +
      (r.ingested ? ' · в графе +' + r.nodes_added + '/' + r.edges_added : ' · в граф не писали') +
      ' · ' + r.seconds + ' с · ' + r.model;
    webRes.appendChild(sum);
    if (r.top && r.top.length) {
      var top = document.createElement('div');
      top.className = 'kgWtop';
      top.textContent = r.top.join(' · ');
      webRes.appendChild(top);
    }
    webFile = r.file_rel || '';
    webOpen.hidden = !webFile;
    webMsg.textContent = r.ingested ? 'факты добавлены, граф пересчитан' : 'только выжимка, без записи';
    if (r.ingested) loadGraph();
  }

  function webFire() {
    var q = (webQ.value || '').trim();
    if (q.length < 3) { webMsg.textContent = 'слишком короткий запрос'; webQ.focus(); return; }
    if (webGo.disabled) return;
    webGo.disabled = true;
    webRes.innerHTML = '';
    webOpen.hidden = true;
    webMsg.textContent = 'ищу и читаю страницы…';
    var t0 = Date.now();
    var tick = setInterval(function () {
      var s = Math.round((Date.now() - t0) / 1000);
      webMsg.textContent = 'ищу и читаю страницы… ' + s + ' с';
    }, 1000);
    api('/api/web/deep', { method: 'POST', body: JSON.stringify({
      query: q, pages: Number(webP.value) || 3, ingest: webIng.checked }) })
      .then(function (r) { clearInterval(tick); webRender(r); })
      .catch(function (e) { clearInterval(tick); webMsg.textContent = 'ошибка: ' + e.message; })
      .then(function () { webGo.disabled = false; });
  }

  if (webBtn) webBtn.addEventListener('click', function () {
    var on = !webEl.classList.contains('open');
    closePanes(webEl);
    webEl.classList.toggle('open', on);
    webBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    if (on) webQ.focus();
  });
  if (webGo) webGo.addEventListener('click', webFire);
  if (webQ) webQ.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') { e.preventDefault(); webFire(); }
    if (e.key === 'Escape') closePanes(null);
  });
  if (webOpen) webOpen.addEventListener('click', function () {
    if (!webFile) return;
    if (window.StickWS) { window.StickWS.openFile(webFile); }
    else window.open('/api/files?path=' + encodeURIComponent(webFile), '_blank');
  });

  function loadGraph() {
    return api('/api/graph').then(function (g) {
      prepare(g);
      refreshMetaUI();
      seedLayout();
      stateEl.classList.remove('busy');
      stateEl.querySelector('span').textContent = 'наведи на узел · клик — карточка';
      fitView();
      return g;
    });
  }

  function seedLayout() {
    var W = wrap.clientWidth || 800, H = wrap.clientHeight || 600;
    var n = G.nodes.length || 1, ga = Math.PI * (3 - Math.sqrt(5));
    G.anchor = { x: W / 2, y: H / 2 };
    G.stretch = 0;
    G.nodes.forEach(function (nd, i) {
      /* спираль по ЭЛЛИПСУ окна: раскладка занимает всю площадь, а не круг в центре */
      var t = Math.sqrt((i + .5) / n);
      var a = i * ga;
      nd.x = W / 2 + Math.cos(a) * t * W * .43 + (Math.random() - .5) * 6;
      nd.y = H / 2 + Math.sin(a) * t * H * .43 + (Math.random() - .5) * 6;
      nd.vx = nd.vy = 0;
      nd.pin = 0;
      nd._i = i;
    });
    alpha = 1; ticks = 0; dirty = true;
  }

  /* ---------- физика ---------- */
  var grid = { cell: 0, map: new Map() };

  function stepPhysics(W, H) {
    var nodes = G.nodes, E = G.edges, i, j, nd;
    if (!nodes.length) return;

    var cutoff = Math.min(760, 46 + Math.sqrt(cfg.repulsion) * 4.6);
    var cell = Math.max(48, cutoff * .5);
    if (grid.cell !== cell) { grid.cell = cell; grid.map = new Map(); }
    var map = grid.map;
    map.clear();
    for (i = 0; i < nodes.length; i++) {
      nd = nodes[i];
      var key = ((nd.x / cell) | 0) + ':' + ((nd.y / cell) | 0);
      var bucket = map.get(key);
      if (!bucket) { bucket = []; map.set(key, bucket); }
      bucket.push(nd);
    }

    var rep = cfg.repulsion;
    var ax = (G.anchor ? G.anchor.x : W / 2), ay = (G.anchor ? G.anchor.y : H / 2);
    /* ограда — эллипс по размеру окна: по умолчанию граф занимает всю площадь,
       а G.stretch расширяет её, когда пользователь растаскивает узлы */
    var stretch = G.stretch || 0;
    var rx = W * .47 + stretch, ry = H * .47 + stretch;
    var cut2 = cutoff * cutoff;

    for (i = 0; i < nodes.length; i++) {
      var A = nodes[i];
      var gx = (A.x / cell) | 0, gy = (A.y / cell) | 0;
      for (var ox = -1; ox <= 1; ox++) {
        for (var oy = -1; oy <= 1; oy++) {
          var b = map.get((gx + ox) + ':' + (gy + oy));
          if (!b) continue;
          for (j = 0; j < b.length; j++) {
            var B = b[j];
            if (B === A || B._i < A._i) continue;
            var dx = B.x - A.x, dy = B.y - A.y;
            var d2 = dx * dx + dy * dy;
            if (d2 > cut2) continue;
            if (d2 < .01) { dx = (Math.random() - .5) * .6; dy = (Math.random() - .5) * .6; d2 = .01; }
            var d = Math.sqrt(d2);
            var f = rep / d2;
            var fx = dx / d * f, fy = dy / d * f;
            A.vx -= fx; A.vy -= fy;
            B.vx += fx; B.vy += fy;
            /* collision: узлы не накладываются */
            var minD = A.r + B.r + 6;
            if (d < minD) {
              var push = (minD - d) * .42;
              var nx = dx / d, ny = dy / d;
              A.vx -= nx * push; A.vy -= ny * push;
              B.vx += nx * push; B.vy += ny * push;
            }
          }
        }
      }
      /* эллиптическая ограда вместо стены: внутри — свободно, снаружи — мягкий
         возврат; при растаскивании узлов ограда растягивается (G.stretch) */
      var ex = (A.x - ax) / rx, ey = (A.y - ay) / ry;
      var ed = Math.hypot(ex, ey);
      if (ed > 1) {
        var pull = (ed - 1) * Math.min(rx, ry) * .012;
        A.vx -= (ex / ed) * pull;
        A.vy -= (ey / ed) * pull;
      } else {
        /* еле заметное притяжение к якорю: одиночный узел не улетает в бесконечность */
        A.vx -= (A.x - ax) * .00012;
        A.vy -= (A.y - ay) * .00012;
      }
    }

    /* пружины связей */
    for (var e = 0; e < E.length; e++) {
      var edge = E[e];
      var a = G.byId[edge.from_id], b2 = G.byId[edge.to_id];
      if (!a || !b2) continue;
      var ddx = b2.x - a.x, ddy = b2.y - a.y;
      var dist = Math.hypot(ddx, ddy) || .01;
      var target = 62 + (a.r + b2.r) * 6;
      if (a.kind === 'concept' || b2.kind === 'concept') target *= .78;
      var strong = (edge.weight || 1) > 2 ? 1.6 : 1;
      var k = .03 * strong;
      var f2 = (dist - target) * k;
      var ux = ddx / dist, uy = ddy / dist;
      a.vx += ux * f2; a.vy += uy * f2;
      b2.vx -= ux * f2; b2.vy -= uy * f2;
    }

    var damp = .84, maxV = 26;
    for (i = 0; i < nodes.length; i++) {
      nd = nodes[i];
      if (nd === dragN || nd.pin) { nd.vx = nd.vy = 0; continue; }
      nd.vx *= damp; nd.vy *= damp;
      if (nd.vx > maxV) nd.vx = maxV; else if (nd.vx < -maxV) nd.vx = -maxV;
      if (nd.vy > maxV) nd.vy = maxV; else if (nd.vy < -maxV) nd.vy = -maxV;
      nd.x += nd.vx * alpha;
      nd.y += nd.vy * alpha;
      /* стен нет: полотно бесконечное */
    }

    if (dragN) alpha = Math.max(alpha, .32);
    alpha *= .9965;
    if (alpha < .0035 && !dragN) alpha = .0035;

    /* позиционная доводка: гарантируем отсутствие наложения узлов */
    for (var pass = 0; pass < 3; pass++) {
    map.clear();
    for (i = 0; i < nodes.length; i++) {
      nd = nodes[i];
      var key2 = ((nd.x / cell) | 0) + ':' + ((nd.y / cell) | 0);
      var b2 = map.get(key2);
      if (!b2) { b2 = []; map.set(key2, b2); }
      b2.push(nd);
    }
    for (i = 0; i < nodes.length; i++) {
      var A2 = nodes[i];
      var gx2 = (A2.x / cell) | 0, gy2 = (A2.y / cell) | 0;
      for (var ox2 = -1; ox2 <= 1; ox2++) {
        for (var oy2 = -1; oy2 <= 1; oy2++) {
          var bb = map.get((gx2 + ox2) + ':' + (gy2 + oy2));
          if (!bb) continue;
          for (j = 0; j < bb.length; j++) {
            var B2 = bb[j];
            if (B2 === A2 || B2._i < A2._i) continue;
            var ddx2 = B2.x - A2.x, ddy2 = B2.y - A2.y;
            var dd2 = Math.hypot(ddx2, ddy2);
            var need = A2.r + B2.r + 6;
            if (dd2 >= need) continue;
            var push2 = (need - dd2 + .5) * .6;
            var nx2 = dd2 > .01 ? ddx2 / dd2 : 1, ny2 = dd2 > .01 ? ddy2 / dd2 : 0;
            if (A2 !== dragN) { A2.x -= nx2 * push2; A2.y -= ny2 * push2; }
            if (B2 !== dragN) { B2.x += nx2 * push2; B2.y += ny2 * push2; }
          }
        }
      }
    }
    }

    ticks++;
    dirty = true;
  }

  function fitView() {
    if (!G.nodes.length) return;
    var W = wrap.clientWidth, H = wrap.clientHeight;
    if (!W || !H) return;
    var minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9;
    G.nodes.forEach(function (n) {
      if (n.x < minX) minX = n.x; if (n.x > maxX) maxX = n.x;
      if (n.y < minY) minY = n.y; if (n.y > maxY) maxY = n.y;
    });
    var gw = Math.max(1, maxX - minX), gh = Math.max(1, maxY - minY);
    var k = Math.min((W - 56) / gw, (H - 56) / gh);
    k = Math.max(.04, Math.min(2, k));
    setViewTarget(W / 2 - (minX + maxX) / 2 * k, H / 2 - (minY + maxY) / 2 * k, k, true);
  }

  function setViewTarget(x, y, k, instant) {
    tview.x = x; tview.y = y; tview.k = k;
    if (instant) { view.x = x; view.y = y; view.k = k; }
    dirty = true;
  }

  function neighbors(id) {
    var set = {};
    G.edges.forEach(function (e) {
      if (e.from_id === id) set[e.to_id] = 1;
      if (e.to_id === id) set[e.from_id] = 1;
    });
    return set;
  }

  function draw() {
    var W = wrap.clientWidth, H = wrap.clientHeight;
    if (!W || !H) return;
    kctx.clearRect(0, 0, W, H);
    kctx.save();
    kctx.translate(view.x, view.y);
    kctx.scale(view.k, view.k);

    var focus = selN ? selNb : null;
    var dimAll = !!matchSet || !!focus;

    /* culling: не рисуем то, что за пределами вида */
    var vx0 = -view.x / view.k, vy0 = -view.y / view.k;
    var vx1 = vx0 + W / view.k, vy1 = vy0 + H / view.k;
    var pad = 60 / view.k;
    function off(n2) { return n2.x < vx0 - pad || n2.x > vx1 + pad || n2.y < vy0 - pad || n2.y > vy1 + pad; }

    for (var i = 0; i < G.edges.length; i++) {
      var e = G.edges[i];
      var a = G.byId[e.from_id], b = G.byId[e.to_id];
      if (!a || !b) continue;
      if (off(a) && off(b)) continue;
      var near = focus && (e.from_id === selN.id || e.to_id === selN.id);
      var al = near ? .55 : .10;
      if (dimAll && !near) al = .045;
      kctx.strokeStyle = 'rgba(160,125,60,' + al + ')';
      kctx.lineWidth = (near ? 1.4 : .8) / view.k;
      kctx.beginPath(); kctx.moveTo(a.x, a.y); kctx.lineTo(b.x, b.y); kctx.stroke();
    }

    /* подписи: тумблер + порог зума; hover/выбор видны всегда */
    var labelsOn = cfg.labels && view.k >= cfg.labelZoom;
    labelsDrawn = 0;
    for (var j = 0; j < G.nodes.length; j++) {
      var n = G.nodes[j];
      if (off(n)) continue;
      var isHover = n === hoverN, isSel = n === selN;
      var matched = !matchSet || matchSet[n.id];
      var near2 = focus ? (focus[n.id] || n === selN) : true;
      var a2 = matched ? (near2 ? 1 : .22) : .12;
      var R = n.r + (isHover ? 1.6 : 0) + (isSel ? 2 : 0);
      var col = KIND_COLOR[n.kind] || KIND_COLOR.entity;

      var spr = spriteFor(col);
      var baseS = R * (isSel ? 7 : isHover ? 6 : 4.4);
      kctx.globalAlpha = a2 * (n.kind === 'concept' ? .8 : 1);
      kctx.drawImage(spr, n.x - baseS, n.y - baseS, baseS * 2, baseS * 2);
      kctx.globalAlpha = 1;
      if (n.kind === 'cluster') {          /* кластер — ореол-кольцо вокруг узла */
        kctx.strokeStyle = 'rgba(158,198,207,.5)';
        kctx.lineWidth = Math.max(1, 1.4 / view.k);
        kctx.beginPath(); kctx.arc(n.x, n.y, R + 4 / view.k, 0, 6.283); kctx.stroke();
      }
      if (isSel || isHover) {
        kctx.strokeStyle = 'rgba(255,243,210,.9)';
        kctx.lineWidth = 1 / view.k;
        kctx.beginPath(); kctx.arc(n.x, n.y, R + 3 / view.k, 0, 6.283); kctx.stroke();
      }

      var showLabel = isSel || isHover || (labelsOn && matched) ||
        (n.kind === 'cluster' && cfg.labels);
      if (showLabel) {
        kctx.font = (isSel || isHover ? '600 ' : '500 ') + (11 / view.k) + 'px Manrope,Segoe UI,sans-serif';
        kctx.fillStyle = (isSel || isHover) ? '#f4eddd' : 'rgba(237,230,214,.66)';
        kctx.textAlign = 'center';
        kctx.fillText(n.name, n.x, n.y + R + 12 / view.k);
        labelsDrawn++;
      }
    }
    kctx.restore();
    dirty = false;
    cfgK.textContent = 'zoom ' + view.k.toFixed(2) + '×';
  }

  /* ---- главный цикл ---- */
  function frame(now) {
    requestAnimationFrame(frame);
    if (!scrim.classList.contains('open') || document.hidden) return;

    frameCount++;
    if (now - fpsT > 500) {
      fps = Math.round(frameCount * 1000 / (now - fpsT));
      frameCount = 0; fpsT = now;
      footFps.textContent = fps + ' fps';
      cfgFps.textContent = fps + ' fps · ' + G.nodes.length + ' узлов';
    }

    var W = wrap.clientWidth, H = wrap.clientHeight;
    if (!W || !H) return;

    var dz = tview.k - view.k, dx = tview.x - view.x, dy = tview.y - view.y;
    if (Math.abs(dz) > .0004 || Math.abs(dx) > .25 || Math.abs(dy) > .25) {
      view.k += dz * .22; view.x += dx * .28; view.y += dy * .28;
      dirty = true;
    } else if (Math.abs(dz) > .00001) {
      view.k = tview.k; view.x = tview.x; view.y = tview.y; dirty = true;
    }

    if (!panning && (Math.abs(pvel.x) > .2 || Math.abs(pvel.y) > .2)) {
      tview.x += pvel.x; tview.y += pvel.y;
      pvel.x *= .88; pvel.y *= .88;
      dirty = true;
    }

    var HOT = .0036;
    if (alpha > HOT || dragN) {
      /* на разгоне считаем несколько итераций за кадр — раскладка успевает разойтись быстрее */
      var iters = dragN ? 1 : (alpha > .35 ? 3 : (alpha > .06 ? 2 : 1));
      for (var it = 0; it < iters; it++) stepPhysics(W, H);
    }
    if (alpha > .12) didFit = false;
    /* основная раскладка готова — подгоняем вид один раз, чтобы граф занял всю площадь */
    if (!didFit && alpha <= .05 && !dragN && !userMoved) { didFit = true; fitView(); }
    if (dirty || hoverN || selN) draw();
  }
  requestAnimationFrame(frame);

  function hitTest(cx, cy) {
    var x = (cx - view.x) / view.k, y = (cy - view.y) / view.k;
    var best = null, bd = 24 / view.k;
    for (var i = 0; i < G.nodes.length; i++) {
      var n = G.nodes[i];
      var d = Math.hypot(n.x - x, n.y - y);
      if (d < bd) { bd = d; best = n; }
    }
    return best;
  }

  /* --------- interactions --------- */
  kcv.addEventListener('pointermove', function (e) {
    var r = kcv.getBoundingClientRect();
    var x = e.clientX - r.left, y = e.clientY - r.top;
    if (dragN) {
      dragN.x = (x - view.x) / view.k;
      dragN.y = (y - view.y) / view.k;
      dragN.vx = (e.movementX / view.k) * .8;
      dragN.vy = (e.movementY / view.k) * .8;
      /* тянем узел дальше экрана — ограда растёт, узел не отпружинивает обратно */
      var anc = G.anchor;
      if (anc) {
        var wW = wrap.clientWidth || 800, wH = wrap.clientHeight || 600;
        var need = Math.max(Math.abs(dragN.x - anc.x) / .47 - wW,
                            Math.abs(dragN.y - anc.y) / .47 - wH, 0);
        if (need > (G.stretch || 0)) G.stretch = need;
      }
      alpha = Math.max(alpha, .32);
      return;
    }
    if (panning) {
      var nx = e.clientX - panning.x, ny = e.clientY - panning.y;
      panning.x = e.clientX; panning.y = e.clientY;
      setViewTarget(tview.x + nx, tview.y + ny, tview.k, true);
      pvel.x = nx; pvel.y = ny;
      tip.style.opacity = 0;
      return;
    }
    hoverN = hitTest(x, y);
    if (hoverN) {
      var deg = G.edges.filter(function (e2) { return e2.from_id === hoverN.id || e2.to_id === hoverN.id; }).length;
      tip.textContent = hoverN.name;
      var sm = document.createElement('small');
      sm.textContent = (hoverN.kind || 'entity') + ' · связей: ' + deg;
      tip.appendChild(sm);
      tip.style.left = Math.min(x + 14, wrap.clientWidth - 250) + 'px';
      tip.style.top = Math.max(8, y - 10) + 'px';
      tip.style.opacity = 1;
      kcv.style.cursor = 'pointer';
    } else {
      tip.style.opacity = 0;
      kcv.style.cursor = 'grab';
    }
  });

  kcv.addEventListener('pointerdown', function (e) {
    var r = kcv.getBoundingClientRect();
    var n = hitTest(e.clientX - r.left, e.clientY - r.top);
    pvel.x = pvel.y = 0;
    if (n) {
      dragN = n; n.pin = 1; userMoved = true; alpha = Math.max(alpha, .4);
      try { kcv.setPointerCapture(e.pointerId); } catch (err) {}
      selectNode(n);
    } else {
      panning = { x: e.clientX, y: e.clientY }; userMoved = true;
      kcv.style.cursor = 'grabbing';
      try { kcv.setPointerCapture(e.pointerId); } catch (err) {}
    }
  });
  kcv.addEventListener('pointerup', function () {
    if (dragN) { dragN.vx = dragN.vy = 0; dragN = null; alpha = Math.max(alpha, .22); }
    panning = null;
    kcv.style.cursor = 'grab';
    dirty = true;
  });
  kcv.addEventListener('pointerleave', function () { tip.style.opacity = 0; hoverN = null; dirty = true; });

  kcv.addEventListener('wheel', function (e) {
    userMoved = true;
    e.preventDefault();
    var r = kcv.getBoundingClientRect();
    var mx = e.clientX - r.left, my = e.clientY - r.top;
    var k = Math.max(.04, Math.min(6, tview.k * Math.pow(.998, e.deltaY)));
    var wx = (mx - tview.x) / tview.k, wy = (my - tview.y) / tview.k;
    tview.k = k;
    tview.x = mx - wx * k;
    tview.y = my - wy * k;
    dirty = true;
  }, { passive: false });

  kcv.addEventListener('click', function (e) {
    var r = kcv.getBoundingClientRect();
    if (!hitTest(e.clientX - r.left, e.clientY - r.top)) closeCard();
  });

  var pendingRows = [];

  function selectNode(n) {
    selN = n;
    selNb = neighbors(n.id);
    var deg = G.edges.filter(function (e) { return e.from_id === n.id || e.to_id === n.id; });
    var html = '';
    html += '<div class="ch"><div><b></b><span></span></div><button id="kgCardX" aria-label="закрыть">✕</button></div>';
    html += '<div class="cb">';
    html += '<h5>свойства</h5>';
    html += '<div class="kv"><span>вес</span><b>' + (Math.round((n.weight || 1) * 100) / 100) + '</b></div>';
    html += '<div class="kv"><span>уверенность</span><b>' + (Math.round((n.confidence || .6) * 100) / 100) + '</b></div>';
    html += '<div class="kv"><span>источник</span><b></b></div>';
    html += '<div class="kv"><span>обращений</span><b>' + (n.access_count || 0) + '</b></div>';
    html += '<h5>связи · ' + deg.length + '</h5>';
    deg.sort(function (a, b) { return (b.weight || 1) - (a.weight || 1); });
    deg.slice(0, 40).forEach(function (e) {
      var out = e.from_id === n.id;
      var other = G.byId[out ? e.to_id : e.from_id];
      if (!other) return;
      var row = document.createElement('div');
      row.className = 'kgEdge';
      var arrow = document.createElement('span');
      arrow.className = 'dot';
      var txt = document.createElement('span');
      txt.textContent = (out ? '' : '← ') + e.rel + ' · ';
      var b = document.createElement('em');
      b.textContent = other.name;
      txt.appendChild(b);
      var no = document.createElement('button');
      no.className = 'no';
      no.title = 'отклонить связь (feedback: weight ×0.5)';
      no.textContent = '✕';
      no.addEventListener('click', function (ev) {
        ev.stopPropagation();
        api('/api/graph/feedback', { method: 'POST', body: JSON.stringify({ edge_id: e.id, action: 'rejected' }) })
          .then(function (res) {
            if (res && res.ok) { e.weight = res.weight; no.textContent = '✓'; no.disabled = true; }
          });
      });
      row.appendChild(arrow); row.appendChild(txt); row.appendChild(no);
      pendingRows.push(row);
    });
    html += '</div>';
    html += '<div class="cf"><button class="kgBtn ghost" id="kgImp"></button>' +
            '<button class="kgBtn ghost" id="kgArch">в архив</button></div>';
    card.innerHTML = html;
    card.classList.add('open');
    fitCanvas();
    card.querySelector('.ch b').textContent = n.name;
    card.querySelector('.ch span').textContent = (n.kind || 'entity') + (n.is_important ? ' · важный' : '');
    card.querySelectorAll('.kv b')[2].textContent = n.source ? String(n.source).slice(0, 40) : '—';
    var cb = card.querySelector('.cb');
    pendingRows.forEach(function (r) { cb.appendChild(r); });
    pendingRows = [];
    card.querySelector('#kgCardX').addEventListener('click', closeCard);
    var imp = card.querySelector('#kgImp');
    imp.textContent = n.is_important ? 'снять важность' : 'сделать важным';
    imp.addEventListener('click', function () {
      api('/api/graph', { method: 'PATCH', body: JSON.stringify({ op: 'important', node_id: n.id, value: !n.is_important }) })
        .then(function (res) {
          if (res && res.ok) {
            n.is_important = n.is_important ? 0 : 1;
            n.r = nodeRadius(n);
            selectNode(n);
            alpha = Math.max(alpha, .3);
          }
        });
    });
    card.querySelector('#kgArch').addEventListener('click', function () {
      api('/api/graph', { method: 'PATCH', body: JSON.stringify({ op: 'archive_node', node_id: n.id }) })
        .then(function (res) {
          if (res && res.ok) {
            G.nodes = G.nodes.filter(function (x) { return x.id !== n.id; });
            G.edges = G.edges.filter(function (e) { return e.from_id !== n.id && e.to_id !== n.id; });
            refreshMetaUI();
            closeCard();
            dirty = true;
          }
        });
    });
    dirty = true;
  }

  function closeCard() {
    selN = null; selNb = null;
    card.classList.remove('open');
    fitCanvas();
  }

  /* --------- search --------- */
  findInput.addEventListener('input', function () {
    var q = findInput.value.trim().toLowerCase();
    if (!q) { matchSet = null; dirty = true; return; }
    matchSet = {};
    G.nodes.forEach(function (n) {
      if (String(n.name).toLowerCase().indexOf(q) >= 0 ||
          String(n.kind || '').toLowerCase().indexOf(q) >= 0 ||
          String(n.summary_text || '').toLowerCase().indexOf(q) >= 0) matchSet[n.id] = 1;
    });
    dirty = true;
  });

  /* --------- панель настроек --------- */
  function syncCfgUI() {
    repRange.value = String(cfg.repulsion);
    repOut.textContent = String(cfg.repulsion);
    zoomRange.value = String(cfg.labelZoom);
    zoomOut.textContent = cfg.labelZoom.toFixed(2);
    labelsSw.setAttribute('aria-checked', cfg.labels ? 'true' : 'false');
    labelsSw.classList.toggle('on', !!cfg.labels);
    zoomRange.disabled = !cfg.labels;
    zoomRange.style.opacity = cfg.labels ? '1' : '.4';
    dirty = true;
  }

  repRange.addEventListener('input', function () {
    cfg.repulsion = +repRange.value;
    repOut.textContent = repRange.value;
    alpha = Math.max(alpha, .5);
    saveCfg();
    dirty = true;
  });
  zoomRange.addEventListener('input', function () {
    cfg.labelZoom = +zoomRange.value;
    zoomOut.textContent = cfg.labelZoom.toFixed(2);
    saveCfg();
    dirty = true;
  });
  labelsSw.addEventListener('click', function () {
    cfg.labels = !cfg.labels;
    syncCfgUI(); saveCfg();
  });
  scrim.querySelector('#cfgReset').addEventListener('click', function () {
    cfg.repulsion = 6000; cfg.labelZoom = 1.05; cfg.labels = true;
    syncCfgUI(); saveCfg();
    G.nodes.forEach(function (n) { n.vx = n.vy = 0; });
    seedLayout(); fitView();
  });
  scrim.querySelector('#kgCfgBtn').addEventListener('click', function (e) {
    var on = !cfgEl.classList.contains('open');
    closePanes(cfgEl);
    cfgEl.classList.toggle('open', on);
    e.currentTarget.setAttribute('aria-pressed', on ? 'true' : 'false');
    dirty = true;
  });

  /* --------- debug / shadow query --------- */
  function runQuery() {
    var text = (qInput.value || '').trim();
    if (!text) { qInput.focus(); return; }
    qState.classList.add('busy');
    qState.innerHTML = '<i></i>считаю…';
    qOut.innerHTML = '<div class="dnote">подбор подграфа…</div>';
    api('/api/graph/query', { method: 'POST', body: JSON.stringify({ text: text, mode: 'shadow' }) })
      .then(function (r) {
        if (!r || r.error) {
          qOut.innerHTML = '<div class="dnote">ошибка: ' + esc((r && r.error) || 'нет ответа') + '</div>';
          return;
        }
        var html = '';
        html += '<div class="dnote"><span>узлов: <b>' + (r.subgraph.nodes || []).length + '</b></span>' +
                '<span>связей: <b>' + (r.subgraph.edges || []).length + '</b></span>' +
                '<span>≈ токенов: <b>' + r.est_tokens + '</b></span>' +
                '<span>в контекст: <b>' + (r.injected ? 'да' : 'нет · shadow') + '</b></span></div>';
        html += '<div class="dtxt" style="margin-top:8px"></div>';
        qOut.innerHTML = html;
        qOut.querySelector('.dtxt').textContent = r.serialized_text || '(пусто — под запрос ничего не нашлось)';
        qState.innerHTML = '<i></i>' + (r.enabled ? 'active' : 'shadow');
      })
      .catch(function (err) {
        qOut.innerHTML = '<div class="dnote">сеть: ' + esc(err && err.message || err) + '</div>';
      })
      .finally(function () {
        qState.classList.remove('busy');
      });
  }
  scrim.querySelector('#kgRun').addEventListener('click', runQuery);
  qInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') runQuery(); });

  scrim.querySelector('#kgShadow').addEventListener('click', function (e) {
    var on = !debugEl.classList.contains('open');
    debugEl.classList.toggle('open', on);
    e.currentTarget.setAttribute('aria-pressed', on ? 'true' : 'false');
    fitCanvas();
    if (on) { draw(); qInput.focus(); }
  });

  scrim.querySelector('#kgFit').addEventListener('click', fitView);
  scrim.querySelector('#kgClose').addEventListener('click', closeGraph);
  scrim.addEventListener('click', function (e) { if (e.target === scrim) closeGraph(); });
  window.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && scrim.classList.contains('open')) {
      if (cfgEl.classList.contains('open')) {
        cfgEl.classList.remove('open');
        scrim.querySelector('#kgCfgBtn').setAttribute('aria-pressed', 'false');
      } else closeGraph();
    }
    if (e.key === '/' && scrim.classList.contains('open') && document.activeElement !== findInput) {
      e.preventDefault(); findInput.focus();
    }
  });

  function openGraph() {
    scrim.classList.add('open');
    ping();
    setTimeout(function () {
      fitCanvas();
      loadModels();
      syncCfgUI();
      if (!G.nodes.length) {
        stateEl.classList.add('busy');
        stateEl.querySelector('span').textContent = 'загрузка графа…';
        loadGraph().catch(function (err) {
          stateEl.classList.remove('busy');
          stateEl.querySelector('span').textContent = 'граф недоступен: ' + err;
        });
      } else {
        if (typeof G.nodes[0].x !== 'number' || !isFinite(G.nodes[0].x)) {
          seedLayout(); fitView();
        }
        refreshMetaUI();
        dirty = true;
        draw();
      }
    }, 20);
  }
  function closeGraph() {
    scrim.classList.remove('open');
    closeCard();
  }
  window.addEventListener('resize', function () {
    if (scrim.classList.contains('open')) { fitCanvas(); draw(); }
  });

  /* --------- providers / models --------- */
  var providers = [];
  function loadModels() {
    if (providers.length) return;
    api('/api/bootstrap').then(function (b) {
      providers = (b.providers || []).filter(function (p) { return p.enabled && p.has_key; });
      if (!providers.length) providers = (b.providers || []);
      provSel.innerHTML = '';
      providers.forEach(function (p) {
        var o = document.createElement('option');
        o.value = p.name; o.textContent = p.label || p.name;
        provSel.appendChild(o);
      });
      var lb = G.meta && G.meta.last_build;
      if (lb && providers.some(function (p) { return p.name === lb.provider; })) provSel.value = lb.provider;
      provSel.dataset.pending = String((lb && lb.model) || '');
      fillModels();
    }).catch(function () {});
  }
  function fillModels() {
    var name = provSel.value;
    var prov = providers.filter(function (p) { return p.name === name; })[0];
    var want = provSel.dataset.pending || (prov && prov.model_default) || '';
    modelSel.innerHTML = '<option>…</option>';
    api('/api/providers/' + encodeURIComponent(name) + '/models').then(function (r) {
      var models = (r && r.models) || [];
      if (!models.length) models = want ? [want] : [];
      modelSel.innerHTML = '';
      models.forEach(function (m) {
        var o = document.createElement('option');
        o.value = m; o.textContent = m;
        if (m === want) o.selected = true;
        modelSel.appendChild(o);
      });
      if (want && models.indexOf(want) < 0) {
        var o2 = document.createElement('option');
        o2.value = want; o2.textContent = want; o2.selected = true;
        modelSel.insertBefore(o2, modelSel.firstChild);
      }
    }).catch(function () {
      modelSel.innerHTML = want ? '<option>' + want + '</option>' : '<option>—</option>';
    });
  }
  provSel.addEventListener('change', function () { provSel.dataset.pending = ''; fillModels(); });

  /* --------- build --------- */
  buildBtn.addEventListener('click', function (ev) {
    var force = !!(ev && ev.shiftKey);   // Shift+клик — пересобрать, даже если корпус не менялся
    var provider = provSel.value, model = modelSel.value;
    if (!provider || !model || model === '…') return;
    buildBtn.disabled = true;
    buildBtn.textContent = 'собираю…';
    stateEl.classList.add('busy');
    var started = Date.now();
    var tips = ['читаю скиллы и память', 'извлекаю сущности', 'связываю факты',
                'проверяю связи по корпусу', 'свожу кластеры'];
    var ti = 0;
    stateEl.querySelector('span').textContent = model + ': ' + tips[0] + '…';
    var timer = setInterval(function () {
      ti = (ti + 1) % tips.length;
      var s = Math.round((Date.now() - started) / 1000);
      stateEl.querySelector('span').textContent = model + ': ' + tips[ti] + '… ' + s + ' с';
    }, 7000);
    api('/api/graph/build', { method: 'POST', body: JSON.stringify({ provider: provider, model: model, pass2: true, force: force }) })
      .then(function (r) {
        clearInterval(timer);
        if (!r || !r.ok) throw new Error((r && r.error) || 'сборка не удалась');
        var v = r.verify || {};
        if (r.skipped) {
          stateEl.querySelector('span').textContent =
            'граф актуален: корпус не менялся · узлов ' + (r.nodes || 0) +
            ' · LLM не вызывалась · Shift+клик — пересобрать принудительно';
        } else {
          stateEl.querySelector('span').textContent =
            'готово за ' + (r.seconds || '?') + ' с · кластеров ' + ((r.clusters && r.clusters.clusters) || 0) +
            ' · подтверждено ' + (v.kept || 0) + ' · отброшено ' + (v.dropped || 0) +
            (v.reused ? ' · уже проверено ' + v.reused : '') +
            (v.skipped ? ' · проверка пропущена' : '');
        }
        return loadGraph();
      })
      .then(function () { buildBtn.textContent = 'пересобрать'; })
      .catch(function (err) {
        stateEl.classList.remove('busy');
        var msg = String((err && err.message) || 'сборка не удалась');
        if (msg.length > 180) msg = msg.slice(0, 180) + '…';
        if (window.console && console.warn) console.warn('graph build failed:', err);
        stateEl.querySelector('span').textContent =
          'не собралось: ' + msg + ' · попробуй ещё раз';
      })
      .finally(function () {
        clearInterval(timer);
        buildBtn.disabled = false;
        if (buildBtn.textContent === 'собираю…') buildBtn.textContent = 'собрать граф';
      });
  });

  /* предзагрузка, чтобы граф открывался мгновенно */
  setTimeout(function () {
    if (!G.nodes.length) {
      api('/api/graph').then(function (g) {
        if (!G.nodes.length && g && g.nodes) { prepare(g); refreshMetaUI(); }
      }).catch(function () {});
    }
  }, 1500);

  window.__stickGraph = {
    open: openGraph, close: closeGraph, reload: loadGraph,
    graph: function () { return G; },
    view: function () { return view; },
    pick: function (name) {
      var n = G.nodes.filter(function (x) { return x.name === name; })[0];
      if (!n) return null;
      selectNode(n); return n.name;
    },
    debug: function () {
      return { nodes: G.nodes.length, edges: G.edges.length, alpha: +alpha.toFixed(4),
        fps: fps, k: +view.k.toFixed(3), labelsDrawn: labelsDrawn,
        cfg: { repulsion: cfg.repulsion, labels: cfg.labels, labelZoom: cfg.labelZoom } };
    },
    stress: function (n) {
      var nodes = [], edges = [], kinds = ['skill', 'concept', 'entity', 'fact', 'project', 'tool'];
      for (var i = 0; i < n; i++) {
        nodes.push({ id: 's' + i, name: 'node-' + i, kind: kinds[i % kinds.length],
          weight: 1, confidence: .8, source: 'stress' });
      }
      for (var j = 0; j < Math.round(n * 1.3); j++) {
        var a = 's' + Math.floor(Math.random() * n), b = 's' + Math.floor(Math.random() * n);
        if (a !== b) edges.push({ id: 'e' + j, from_id: a, to_id: b, rel: 'test', weight: 1 });
      }
      prepare({ nodes: nodes, edges: edges, meta: {} });
      refreshMetaUI(); seedLayout(); fitView();
      return n;
    }
  };
})();
