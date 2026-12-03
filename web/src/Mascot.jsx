import { useEffect, useRef, useState } from "react";

const REDUCED = typeof matchMedia !== "undefined" && matchMedia("(prefers-reduced-motion: reduce)").matches;

/* Орб-маскот «стик»: визуальный слой поверх чата.
   Состояния: IDLE | CURIOUS | THINKING | STREAMING | HAPPY | ERROR | SLEEPY.
   Слой не перехватывает клики — pointer-events только у самого SVG. */
export default function Mascot({ state = "IDLE", enabled = true, composerRef }) {
  const wrap = useRef(null);
  const [look, setLook] = useState({ x: 0, y: 0 });
  const [tilt, setTilt] = useState(0);
  const [pop, setPop] = useState(false);
  const [sleepy, setSleepy] = useState(false);
  const [bottom, setBottom] = useState(104);

  // safe zone: сидит над композером, не наезжает на кнопки и текст
  useEffect(() => {
    const el = composerRef?.current || document.querySelector(".composer");
    if (!el) return;
    const sync = () => setBottom(Math.round(el.getBoundingClientRect().height) + 16);
    sync();
    let ro;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(sync);
      ro.observe(el);
    }
    window.addEventListener("resize", sync);
    return () => { ro?.disconnect(); window.removeEventListener("resize", sync); };
  }, [composerRef]);

  // взгляд за курсором и наклон головы ±5°
  useEffect(() => {
    if (REDUCED || !enabled) return;
    const onMove = (e) => {
      const r = wrap.current?.getBoundingClientRect();
      if (!r) return;
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      const dx = e.clientX - cx, dy = e.clientY - cy;
      const d = Math.hypot(dx, dy) || 1;
      const k = Math.min(1, d / 240);
      setLook({ x: (dx / d) * 2.6 * k, y: (dy / d) * 2.2 * k });
      setTilt(Math.max(-5, Math.min(5, (dx / 380) * 5)));
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    return () => window.removeEventListener("pointermove", onMove);
  }, [enabled]);

  // радуется, когда меняют тему / акцент / паттерн
  useEffect(() => {
    const on = () => { setPop(true); window.setTimeout(() => setPop(false), 700); };
    window.addEventListener("stick:appearance", on);
    return () => window.removeEventListener("stick:appearance", on);
  }, []);

  // засыпает после 120 с бездействия, если ничего не происходит
  useEffect(() => {
    if (!enabled) return;
    let t = 0;
    const wake = () => { setSleepy(false); clearTimeout(t); t = window.setTimeout(() => setSleepy(true), 120000); };
    wake();
    window.addEventListener("pointermove", wake, { passive: true });
    window.addEventListener("keydown", wake);
    window.addEventListener("wheel", wake, { passive: true });
    return () => {
      clearTimeout(t);
      window.removeEventListener("pointermove", wake);
      window.removeEventListener("keydown", wake);
      window.removeEventListener("wheel", wake);
    };
  }, [enabled]);

  if (!enabled) return null;

  const shown = pop ? "HAPPY" : (state === "IDLE" && sleepy ? "SLEEPY" : state);
  const style = {
    bottom: `${bottom}px`,
    "--look-x": `${look.x.toFixed(2)}px`,
    "--look-y": `${look.y.toFixed(2)}px`,
    "--look-tilt": `${tilt.toFixed(2)}deg`,
  };
  const cheer = () => { setPop(true); window.setTimeout(() => setPop(false), 900); };

  return (
    <div className="mascot" data-state={shown} style={style} ref={wrap}>
      <svg className="orb-svg" viewBox="0 0 120 120" role="img" aria-label="Стик" tabIndex={0}
        onClick={cheer} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") cheer(); }}>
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
            <path className="orb-mouth mouth-sad" d="M56 80 Q60 76 64 80" />
          </g>
          <g className="orb-zzz"><text x="91" y="25">z</text><text x="98" y="16">z</text></g>
        </g>
      </svg>
    </div>
  );
}
