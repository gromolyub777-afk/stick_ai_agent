import { useEffect, useRef } from "react";

const REDUCED = typeof matchMedia !== "undefined" && matchMedia("(prefers-reduced-motion: reduce)").matches;

/* Маскот «стик» — порт из chat-v3.html (эталон).
   Живая машина состояний: гуляет по свободной области чата, дышит, моргает,
   делает микро-жесты (взгляд/потягивание/моргание), засыпает после 2 минут
   покоя и просыпается от курсора, следит глазами и наклоняет голову,
   хопает при клике, поворачивается по ходу движения. Слой не перехватывает
   клики — активен только сам орб. */
export default function Mascot({ state = "IDLE", enabled = true, composerRef }) {
  const layer = useRef(null);
  const el = useRef(null);

  useEffect(() => {
    if (!enabled) return;
    const layerEl = layer.current, mascotEl = el.current;
    if (!layerEl || !mascotEl) return;

    const composer = composerRef?.current || document.querySelector(".composer");
    const threadEl = document.querySelector("#chat-root .thread");
    const input = composer?.querySelector("textarea") || document.querySelector(".composer textarea");
    if (!composer || !threadEl || !input) return;

    const m = new StikMascot(layerEl, mascotEl, composer, input, threadEl);
    window.__stickMascot = m;
    return () => { m.destroy(); if (window.__stickMascot === m) delete window.__stickMascot; };
  }, [enabled, composerRef]);

  // внешнее состояние чата: идёт ответ → THINKING, закончился → радуется
  useEffect(() => {
    const m = window.__stickMascot;
    if (!m) return;
    m.setBusy(state === "THINKING" || state === "STREAMING");
  }, [state, enabled]);

  if (!enabled) return null;

  return (
    <div className="mascot-layer" ref={layer} aria-hidden="true">
      <div className="mascot" data-state="IDLE" ref={el}>
        <svg className="orb-svg" viewBox="0 0 120 120" role="img" aria-label="Стик">
          <defs>
            <radialGradient id="orbBody" cx="30%" cy="27%" r="77%">
              <stop offset="0%" style={{ stopColor: "var(--orb1)" }} />
              <stop offset="57%" style={{ stopColor: "var(--orb2)" }} />
              <stop offset="100%" style={{ stopColor: "var(--orb3)" }} />
            </radialGradient>
            <filter id="orbGlow" x="-60%" y="-60%" width="220%" height="220%">
              <feGaussianBlur stdDeviation="1.8" result="b" />
              <feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
            </filter>
          </defs>
          <g className="orb-orbit orbit-slow"><ellipse cx="60" cy="60" rx="49" ry="15" filter="url(#orbGlow)" /></g>
          <g className="orb-orbit orbit-fast"><ellipse cx="60" cy="60" rx="49" ry="15" filter="url(#orbGlow)" /></g>
          <g className="orb-nodes">
            <circle className="orb-node" cx="109" cy="60" r="3.1" />
            <circle className="orb-node" cx="11" cy="60" r="2.2" />
            <circle className="orb-node" cx="60" cy="39" r="2.5" />
          </g>
          <g className="orb-float">
            <circle className="orb-body" cx="60" cy="60" r="29" />
            <path className="orb-shine" d="M38 42 Q48 31 62 36" />
            <g className="orb-head">
              <rect className="orb-visor" x="37" y="49" width="46" height="23" rx="11.5" />
              <g className="orb-eyes">
                <circle className="orb-eye" cx="52" cy="61" r="3" />
                <circle className="orb-eye" cx="68" cy="61" r="3" />
              </g>
              <g className="orb-happy">
                <path d="M43 61 Q52 53 61 61" />
                <path d="M59 61 Q68 53 77 61" />
              </g>
              <path className="orb-mouth mouth-idle" d="M56 78 Q60 81 64 78" />
              <path className="orb-mouth mouth-think" d="M56 79 H64" />
              <path className="orb-mouth mouth-sleep" d="M57 79 H63" />
            </g>
            <g className="orb-zzz"><text x="91" y="25">z</text><text x="98" y="16">z</text></g>
          </g>
        </svg>
      </div>
    </div>
  );
}

/* ── машина состояний: порт StikMascot из chat-v3.html ─────────────── */
class StikMascot {
  constructor(layer, el, composer, input, thread) {
    this.layer = layer;
    this.el = el;
    this.composer = composer;
    this.input = input;
    this.thread = thread;
    this.app = document.body;
    this.state = "IDLE";
    this.pos = { x: 16, y: 20 };
    this.points = [];
    this.moving = false;
    this.inputFocused = false;
    this.hidden = document.hidden;
    this.busy = false;
    this.lifeTimer = 0;
    this.idleTimer = 0;
    this.stateTimer = 0;
    this.microTimer = 0;
    this.moveTimer = 0;
    this._cleanup = [];
    this.bind();
    this.measure();
    this.place(this.points[this.points.length - 1] || { x: 16, y: 20 }, false);
    this.resetIdle();
    this.scheduleLife();
  }

  setState(next, { force = false, duration = 0, resetTo = "IDLE" } = {}) {
    if (!force) {
      if (this.state === "THINKING" && next !== "HAPPY" && next !== "IDLE") return false;
      if (this.state === "HAPPY" && next === "WANDERING") return false;
      if (this.state === "SLEEPY" && !["IDLE", "CURIOUS", "HAPPY"].includes(next)) return false;
    }
    clearTimeout(this.stateTimer);
    clearTimeout(this.microTimer);
    this.el.removeAttribute("data-micro");
    this.state = next;
    this.el.dataset.state = next;
    if (next === "HAPPY") {
      this.stateTimer = setTimeout(() => {
        if (this.state === "HAPPY") this.setState(resetTo, { force: true });
      }, duration || 2200);
    }
    if (next === "IDLE" && !this.busy) this.scheduleLife();
    return true;
  }

  /* идёт ответ модели: смотрит вверх, кольцо становится пунктирным */
  setBusy(busy) {
    if (busy === this.busy) return;
    this.busy = busy;
    if (busy) {
      this.cancelMove();
      this.setState("THINKING", { force: true });
    } else if (this.state === "THINKING") {
      this.happy(1200, "IDLE");
    }
  }

  idle() {
    if (this.state === "THINKING" || this.state === "SLEEPY" || this.busy) return;
    this.setState("IDLE", { force: true });
  }

  curious() {
    if (this.state === "SLEEPY") this.wake();
    if (this.state === "THINKING") return;
    this.setState("CURIOUS", { force: true });
  }

  happy(ms = 2200, then = "IDLE") {
    this.cancelMove();
    this.setState("HAPPY", { force: true, duration: ms, resetTo: then });
  }

  celebrate() {
    const resume = this.state === "THINKING";
    this.happy(1800, resume ? "THINKING" : (this.busy ? "THINKING" : "IDLE"));
    this.resetIdle();
  }

  wake() {
    if (this.state !== "SLEEPY") return;
    this.setState("IDLE", { force: true });
    this.el.dataset.wake = "1";
    setTimeout(() => this.el.removeAttribute("data-wake"), 700);
  }

  sleepNow() {
    if (this.state === "THINKING" || this.state === "HAPPY") return;
    this.cancelMove();
    this.setState("SLEEPY", { force: true });
  }

  resetIdle() {
    clearTimeout(this.idleTimer);
    if (this.hidden) return;
    this.idleTimer = setTimeout(() => {
      if (!this.hidden && !this.inputFocused && !this.busy && this.state === "IDLE") this.sleepNow();
    }, 120000);
    if (this.state === "SLEEPY") this.wake();
  }

  scheduleLife() {
    clearTimeout(this.lifeTimer);
    if (this.hidden || REDUCED || this.inputFocused || this.busy || this.state !== "IDLE") return;
    const delay = 8000 + Math.random() * 7000;
    this.lifeTimer = setTimeout(() => {
      if (this.hidden || this.inputFocused || this.busy || this.state !== "IDLE") {
        this.scheduleLife();
        return;
      }
      const roll = Math.random();
      if (roll < 0.5) this.micro();
      else if (roll < 0.85) this.wander();
      else this.happy(2200, "IDLE");
      this.scheduleLife();
    }, delay);
  }

  micro() {
    if (this.state !== "IDLE") return;
    const kind = ["look", "stretch", "blink"][Math.floor(Math.random() * 3)];
    this.el.dataset.micro = kind;
    clearTimeout(this.microTimer);
    this.microTimer = setTimeout(() => this.el.removeAttribute("data-micro"), 900);
  }

  wander() {
    if (this.state !== "IDLE" || this.inputFocused || this.hidden || this.busy) return;
    const choices = this.points.filter((p) => Math.abs(p.x - this.pos.x) + Math.abs(p.y - this.pos.y) > 30);
    const pool = choices.length ? choices : this.points;
    const point = pool[Math.floor(Math.random() * pool.length)];
    if (!point) return;
    this.moveTo(point);
  }

  cancelMove() {
    if (!this.moving) return;
    const current = getComputedStyle(this.el).transform;
    this.el.style.transition = "none";
    this.el.style.transform = current;
    void this.el.offsetWidth;
    this.el.style.transition = "";
    this.moving = false;
  }

  moveTo(point) {
    if (!point) return;
    const dist = Math.hypot(point.x - this.pos.x, point.y - this.pos.y);
    if (dist < 12) return;
    const ms = Math.min(6000, Math.max(450, (dist / 35) * 1000));
    this.el.style.setProperty("--face", point.x >= this.pos.x ? "1" : "-1");
    // transition задаём инлайном: переменная в CSS не подхватывалась сразу после place()
    this.el.style.transition = `transform ${ms}ms cubic-bezier(.4,0,.2,1)`;
    this.el.style.transform = `translate3d(${point.x}px,${point.y}px,0)`;
    this.pos = { x: point.x, y: point.y };
    this.moving = true;
    this.setState("WANDERING", { force: true });
    const done = () => {
      clearTimeout(this.moveTimer);
      this.el.removeEventListener("transitionend", done);
      this.moving = false;
      if (this.state === "WANDERING") {
        this.setState("IDLE", { force: true });
        this.scheduleLife();
      }
    };
    clearTimeout(this.moveTimer);
    this.moveTimer = setTimeout(done, ms + 160);
    this.el.addEventListener("transitionend", done, { once: true });
  }

  place(point, animate = true) {
    const w = this.el.offsetWidth, h = this.el.offsetHeight;
    const x = Math.max(0, Math.min(point.x, innerWidth - w));
    const y = Math.max(0, Math.min(point.y, innerHeight - h));
    this.pos = { x, y };
    if (!animate) this.el.style.transition = "none";
    this.el.style.transform = `translate3d(${x}px,${y}px,0)`;
    if (!animate) requestAnimationFrame(() => requestAnimationFrame(() => { this.el.style.transition = ""; }));
  }

  /* точки прогулки — вдоль композера, в координатах окна (слой fixed) */
  measure() {
    const tr = this.thread.getBoundingClientRect();
    const cr = this.composer.getBoundingClientRect();
    const w = this.el.offsetWidth, h = this.el.offsetHeight;
    const top = Math.max(tr.top + 8, cr.top - h - 6);
    const left = tr.left + 16, right = Math.max(left, tr.right - w - 16);
    const center = Math.max(left, Math.min((tr.left + tr.right - w) / 2, right));
    const mobile = innerWidth < 768;
    this.points = (mobile
      ? [{ x: left, y: top }, { x: center, y: top }, { x: right, y: top }]
      : [{ x: left, y: top }, { x: right, y: top }, { x: center, y: top },
         { x: left, y: Math.max(tr.top + 8, top - 96) }, { x: right, y: Math.max(tr.top + 8, top - 96) }]
    ).map((p) => ({
      x: Math.max(tr.left + 8, Math.min(p.x, tr.right - w - 8)),
      y: Math.max(tr.top + 8, Math.min(p.y, cr.top - h - 4)),
    }));
    if (!this.moving) {
      const nearest = this.points.reduce((best, p) =>
        Math.hypot(p.x - this.pos.x, p.y - this.pos.y) < Math.hypot(best.x - this.pos.x, best.y - this.pos.y) ? p : best,
        this.points[0]);
      this.place(nearest, false);
    }
  }

  lookAt(clientX, clientY) {
    if (REDUCED) return;
    const r = this.el.getBoundingClientRect();
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const dx = Math.max(-4, Math.min(4, (clientX - cx) / 18));
    const dy = Math.max(-3, Math.min(3, (clientY - cy) / 22));
    const nx = Math.max(-1, Math.min(1, (clientX - cx) / (r.width * 0.55)));
    const ny = Math.max(-1, Math.min(1, (clientY - cy) / (r.height * 0.55)));
    const s = this.el.style;
    s.setProperty("--look-x", dx.toFixed(1) + "px");
    s.setProperty("--look-y", dy.toFixed(1) + "px");
    s.setProperty("--head-tilt", (nx * 5).toFixed(1) + "deg");
    s.setProperty("--head-x", (nx * 1.6).toFixed(1) + "px");
    s.setProperty("--head-y", (ny * 1.2).toFixed(1) + "px");
  }

  bind() {
    const on = (target, type, fn, opts) => {
      target.addEventListener(type, fn, opts);
      this._cleanup.push(() => target.removeEventListener(type, fn, opts));
    };
    const svg = this.el.querySelector("svg");
    on(svg, "click", (e) => { e.stopPropagation(); this.celebrate(); });
    on(this.app, "pointermove", (e) => { this.resetIdle(); this.lookAt(e.clientX, e.clientY); }, { passive: true });
    on(this.app, "pointerdown", () => { this.resetIdle(); if (this.state === "SLEEPY") this.wake(); }, { passive: true });
    on(this.input, "focus", () => { this.inputFocused = true; this.cancelMove(); this.curious(); this.resetIdle(); });
    on(this.input, "blur", () => { this.inputFocused = false; this.resetIdle(); });
    on(this.thread, "scroll", () => this.resetIdle(), { passive: true });
    on(document, "visibilitychange", () => {
      this.hidden = document.hidden;
      if (this.hidden) { clearTimeout(this.lifeTimer); clearTimeout(this.idleTimer); }
      else { this.resetIdle(); this.scheduleLife(); }
    });
    const remeasure = () => this.measure();
    if ("ResizeObserver" in window) {
      const ro = new ResizeObserver(remeasure);
      ro.observe(this.composer);
      ro.observe(this.thread);
      this._cleanup.push(() => ro.disconnect());
    }
    on(window, "resize", remeasure);
  }

  destroy() {
    clearTimeout(this.lifeTimer);
    clearTimeout(this.idleTimer);
    clearTimeout(this.stateTimer);
    clearTimeout(this.microTimer);
    this._cleanup.forEach((fn) => fn());
    this._cleanup = [];
  }
}
