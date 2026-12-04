import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { createPortal } from "react-dom";
import mermaid from "mermaid";
import DOMPurify from "dompurify";
import Mascot from "./Mascot.jsx";
import "./chat.css";

mermaid.initialize({ startOnLoad: false, theme: "neutral", securityLevel: "strict", fontFamily: "Manrope, system-ui, sans-serif" });

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body && !(opts.body instanceof FormData) ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let detail = await res.text();
    try { detail = JSON.parse(detail).error || detail; } catch { /* text */ }
    const err = new Error(detail.slice(0, 500));
    err.status = res.status;
    throw err;
  }
  const type = res.headers.get("content-type") || "";
  return type.includes("json") ? res.json() : res.text();
}

const fmtSize = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + " МБ" : n > 1024 ? Math.round(n / 1024) + " КБ" : (n || 0) + " Б";
const isImage = (v) => /\.(png|jpe?g|gif|webp|bmp|avif|svg)$/i.test(String(v || ""));
const safeJson = (v, fallback) => { try { return JSON.parse(v); } catch { return fallback; } };

function agentOf(agents, id) {
  return agents.find((a) => a.id === id) || agents.find((a) => a.is_main) || null;
}

function groupRows(rows, attachments, runs, agents) {
  const attByMsg = new Map();
  for (const a of attachments) {
    if (!a.message_id) continue;
    if (!attByMsg.has(a.message_id)) attByMsg.set(a.message_id, []);
    attByMsg.get(a.message_id).push(a);
  }
  const runsByMsg = new Map();
  for (const r of runs) {
    if (!r.message_id) continue;
    if (!runsByMsg.has(r.message_id)) runsByMsg.set(r.message_id, []);
    const owner = agents.find((a) => a.id === r.agent_id);
    runsByMsg.get(r.message_id).push({
      id: r.id, name: r.name, agent_id: r.agent_id, emoji: owner?.emoji, model: r.model,
      task: r.task, text: r.result, status: r.status, usage: safeJson(r.usage, {}), steps: [],
    });
  }
  const turns = [];
  let cur = null;
  for (const row of rows) {
    if (row.role === "user") {
      cur = null;
      turns.push({ role: "user", id: row.id, content: row.content || "",
        attachments: attByMsg.get(row.id) || [] });
      continue;
    }
    if (!cur) {
      cur = { role: "assistant", parts: [], content: "", reasoning: "", tin: 0, tout: 0,
        agent_id: "", runs: [] };
      turns.push(cur);
    }
    if (row.role === "assistant") {
      cur.id = row.id;
      cur.agent_id = row.agent_id || cur.agent_id;
      if (row.reasoning) cur.reasoning += (cur.reasoning ? "\n" : "") + row.reasoning;
      cur.tin += row.tin || 0;
      cur.tout += row.tout || 0;
      if ((row.content || "").trim()) cur.parts.push({ type: "text", text: row.content });
      const calls = safeJson(row.tools || "[]", []);
      if (Array.isArray(calls)) {
        for (const c of calls) {
          cur.parts.push({ type: "tool", id: c.id || "", name: c.function?.name || "tool",
            args: c.function?.arguments || "", result: "" });
        }
      }
      if (runsByMsg.has(row.id)) cur.runs.push(...runsByMsg.get(row.id));
    } else if (row.role === "tool") {
      const meta = safeJson(row.tools || "{}", {});
      const cid = meta.tool_call_id || "";
      let part = null;
      for (let i = cur.parts.length - 1; i >= 0; i -= 1) {
        const p = cur.parts[i];
        if (p.type === "tool" && (p.id === cid || (!p.result && p.name === meta.name))) {
          part = p; break;
        }
      }
      if (!part) {
        part = { type: "tool", id: cid, name: meta.name || "tool", args: "", result: "" };
        cur.parts.push(part);
      }
      part.result = row.content || "";
    }
  }
  return turns;
}

function useAutoscroll(ref, deps) {
  const near = useRef(true);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (near.current) el.scrollTop = el.scrollHeight;
  }, deps);
  const onScroll = () => {
    const el = ref.current;
    if (el) near.current = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
  };
  return onScroll;
}

/* ---------- rich output ---------- */

const SPECIAL = /```(mermaid|chart|compare|svg)[ \t]*\r?\n([\s\S]*?)```|(<svg[\s\S]*?<\/svg>)/gi;

function splitRich(text) {
  const parts = [];
  let last = 0;
  let m;
  SPECIAL.lastIndex = 0;
  while ((m = SPECIAL.exec(text || ""))) {
    if (m.index > last) parts.push({ type: "md", text: text.slice(last, m.index) });
    if (m[3]) parts.push({ type: "svg", text: m[3] });
    else parts.push({ type: m[1].toLowerCase(), text: m[2] });
    last = m.index + m[0].length;
  }
  if (last < (text || "").length) parts.push({ type: "md", text: text.slice(last) });
  return parts.length ? parts : [{ type: "md", text: text || "" }];
}

function wrapTables(root) {
  root.querySelectorAll("table").forEach((table) => {
    if (table.parentElement?.classList.contains("table-wrap")) return;
    const box = document.createElement("div");
    box.className = "table-wrap";
    table.parentNode.insertBefore(box, table);
    box.appendChild(table);
  });
}

function tableSpec(table) {
  const headers = [...table.querySelectorAll("thead th")].map((x) => x.textContent.trim());
  const rows = [...table.querySelectorAll("tbody tr")].filter((r) => r.querySelectorAll("td").length);
  if (!headers.length || !rows.length) return null;
  const labels = rows.map((r) => r.querySelector("td")?.textContent.trim() || "");
  const series = [];
  for (let c = 1; c < headers.length && series.length < 4; c += 1) {
    const values = rows.map((r) => Number((r.querySelectorAll("td")[c]?.textContent || "").replace(/[^\d.,-]/g, "").replace(",", ".")));
    if (values.every((v) => Number.isFinite(v)) && values.some((v) => v !== 0)) {
      series.push({ name: headers[c] || ("ряд " + c), values });
    }
  }
  return series.length ? { type: "bar", title: headers.join(" / "), labels, series } : null;
}

function Markdown({ text }) {
  const ref = useRef(null);
  const [autoChart, setAutoChart] = useState(null);
  useLayoutEffect(() => {
    if (!ref.current) return;
    ref.current.innerHTML = window.STICK?.md(text || "") || "";
    window.STICK?.enhance(ref.current);
    wrapTables(ref.current);
    const table = ref.current.querySelector("table");
    if (table) {
      const spec = tableSpec(table);
      if (spec) {
        const box = table.closest(".table-wrap") || table.parentElement;
        if (box && !box.querySelector(".table-chart-btn")) {
          const btn = document.createElement("button");
          btn.className = "table-chart-btn";
          btn.textContent = "график";
          btn.onclick = () => setAutoChart(spec);
          box.prepend(btn);
        }
      }
    }
  }, [text]);
  return <><div className="md" ref={ref} />{autoChart && <ChartBlock code={JSON.stringify(autoChart)} />}</>;
}

function CopyButton({ text }) {
  const [label, setLabel] = useState("копировать");
  return <button className="mini" onClick={async () => {
    try { await navigator.clipboard.writeText(text); setLabel("скопировано"); }
    catch { setLabel("Ctrl+C"); }
    setTimeout(() => setLabel("копировать"), 1400);
  }}>{label}</button>;
}

function SvgBlock({ code }) {
  const [view, setView] = useState("graphic");
  const clean = useMemo(() => DOMPurify.sanitize(code, {
    USE_PROFILES: { svg: true, svgFilters: true },
    FORBID_TAGS: ["script", "foreignObject", "iframe", "object", "embed"],
    FORBID_ATTR: ["onload", "onclick", "onerror", "href", "xlink:href"],
  }), [code]);
  return <div className="special svg-card">
    <div className="special-bar"><span>svg</span><button className="mini" onClick={() => setView(view === "graphic" ? "code" : "graphic")}>{view === "graphic" ? "код" : "графика"}</button></div>
    {view === "graphic" ? <div className="svg-view" dangerouslySetInnerHTML={{ __html: clean }} /> :
      <pre className="special-code">{code}</pre>}
  </div>;
}

function MermaidBlock({ code }) {
  const [svg, setSvg] = useState("");
  const [error, setError] = useState("");
  const [showCode, setShowCode] = useState(false);
  const id = useRef("mmd" + Math.random().toString(36).slice(2));
  useEffect(() => {
    let alive = true;
    mermaid.render(id.current, code).then((res) => { if (alive) setSvg(res.svg); })
      .catch((exc) => { if (alive) setError(String(exc.message || exc)); });
    return () => { alive = false; };
  }, [code]);
  return <div className="special mermaid-card">
    <div className="special-bar"><span>mermaid</span>
      <button className="mini" onClick={() => setShowCode(!showCode)}>{showCode ? "схема" : "код"}</button>
    </div>
    {showCode || error ? <pre className="special-code">{error || code}</pre> :
      <div className="svg-view" dangerouslySetInnerHTML={{ __html: svg }} />}
  </div>;
}

function CompareBlock({ code }) {
  const spec = useMemo(() => safeJson(code, null), [code]);
  if (!spec || typeof spec !== "object") return <div className="special"><div className="special-bar"><span>compare</span></div><pre className="special-code">{code}</pre></div>;
  const sides = [spec.left || spec.a || {}, spec.right || spec.b || {}];
  return <div className="special compare-card">
    <div className="special-bar"><span>{spec.title || "сравнение"}</span></div>
    <div className="compare-grid">{sides.map((side, i) => <div className={"compare-side " + (i ? "right" : "left")} key={i}>
      <b>{side.title || (i ? "B" : "A")}</b>
      <ul>{(side.points || side.items || []).map((p, j) => <li key={j}>{String(p)}</li>)}</ul>
    </div>)}</div>
  </div>;
}

const PALETTE = ["#2563eb", "#0ea5e9", "#14b8a6", "#f59e0b", "#ef4444", "#8b5cf6", "#84cc16"];

function ChartBlock({ code }) {
  const spec = useMemo(() => safeJson(code, null), [code]);
  const [showCode, setShowCode] = useState(false);
  if (!spec || typeof spec !== "object") {
    return <div className="special"><div className="special-bar"><span>chart</span></div>
      <pre className="special-code">{code}</pre></div>;
  }
  const labels = Array.isArray(spec.labels) ? spec.labels.map(String) : [];
  let series = Array.isArray(spec.series) ? spec.series : [];
  if (!series.length && Array.isArray(spec.values)) series = [{ name: spec.title || "series", values: spec.values }];
  if (!series.length && Array.isArray(spec.data)) {
    if (typeof spec.data[0] === "object") {
      labels.length || labels.push(...spec.data.map((x) => String(x.label ?? x.name ?? "")));
      series = [{ name: spec.title || "series", values: spec.data.map((x) => Number(x.value ?? x.y ?? 0)) }];
    } else series = [{ name: spec.title || "series", values: spec.data.map(Number) }];
  }
  series = series.filter((s) => Array.isArray(s.values)).map((s) => ({ ...s, values: s.values.map(Number) }));
  if (!series.length) {
    return <div className="special"><div className="special-bar"><span>chart</span></div>
      <pre className="special-code">{code}</pre></div>;
  }
  const type = String(spec.type || "bar").toLowerCase();
  const W = 760, H = 360, L = 56, R = 24, T = 42, B = 56;
  const max = Math.max(1, ...series.flatMap((s) => s.values));
  const min = Math.min(0, ...series.flatMap((s) => s.values));
  const span = max - min || 1;
  const y = (v) => T + (H - T - B) * (1 - (v - min) / span);
  const x = (i) => L + (labels.length ? i / Math.max(1, labels.length - 1) : 0) * (W - L - R);
  const colors = spec.colors || PALETTE;
  let body = null;
  if (type === "pie") {
    const vals = series[0].values.map((v) => Math.max(0, v));
    const total = vals.reduce((a, b) => a + b, 0) || 1;
    let angle = -Math.PI / 2;
    const cx = W / 2, cy = H / 2, rad = Math.min(W, H) / 2 - 42;
    body = <g>{vals.map((v, i) => {
      const a = (v / total) * Math.PI * 2;
      const x1 = cx + rad * Math.cos(angle), y1 = cy + rad * Math.sin(angle);
      const x2 = cx + rad * Math.cos(angle + a), y2 = cy + rad * Math.sin(angle + a);
      const large = a > Math.PI ? 1 : 0;
      const d = `M ${cx} ${cy} L ${x1} ${y1} A ${rad} ${rad} 0 ${large} 1 ${x2} ${y2} Z`;
      const mid = angle + a / 2;
      const label = <text x={cx + rad * 0.62 * Math.cos(mid)} y={cy + rad * 0.62 * Math.sin(mid)}
        textAnchor="middle" fontSize="11" fill="#fff">{Math.round((v / total) * 100)}%</text>;
      const node = <g key={i}><path d={d} fill={colors[i % colors.length]} className="pie-slice" />{label}</g>;
      angle += a;
      return node;
    })}</g>;
  } else {
    const grid = [0, 0.25, 0.5, 0.75, 1].map((f, i) => {
      const v = min + span * f;
      return <g key={i}><line x1={L} y1={y(v)} x2={W - R} y2={y(v)} className="grid-line" />
        <text x={L - 8} y={y(v) + 4} textAnchor="end" fontSize="10" className="grid-label">{Math.round(v)}</text></g>;
    });
    const step = labels.length ? (W - L - R) / labels.length : 0;
    const barW = Math.max(2, step / (series.length + 1));
    body = <g>{grid}{labels.map((label, i) => <text key={"l" + i} x={L + step * (i + 0.5)} y={H - B + 20}
      textAnchor="middle" fontSize="10" className="grid-label">{label.slice(0, 14)}</text>)}
      {series.map((s, si) => s.values.map((v, i) => {
        if (type === "line") return null;
        const bx = L + step * (i + 0.5) - (series.length * barW) / 2 + si * barW;
        return <rect key={si + "-" + i} x={bx} y={y(v)} width={barW * 0.82}
          height={Math.max(1, y(min) - y(v))} rx="2" fill={colors[si % colors.length]} />;
      }))}
      {type === "line" && series.map((s, si) => {
        const pts = s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ");
        return <g key={si}><polyline points={pts} fill="none" stroke={colors[si % colors.length]} strokeWidth="2.5" />
          {s.values.map((v, i) => <circle key={i} cx={x(i)} cy={y(v)} r="3" fill={colors[si % colors.length]} />)}</g>;
      })}</g>;
  }
  return <div className="special chart-card">
    <div className="special-bar"><span>{spec.title || "chart"}</span>
      <button className="mini" onClick={() => setShowCode(!showCode)}>{showCode ? "график" : "код"}</button>
    </div>
    {showCode ? <pre className="special-code">{code}</pre> : <>
      <div className="chart-wrap"><svg viewBox={`0 0 ${W} ${H}`} role="img">{body}</svg></div>
      <div className="legend">{series.map((s, i) => <span key={i}><i style={{ background: (spec.colors || PALETTE)[i % PALETTE.length] }} />{s.name || "series"}</span>)}</div>
    </>}
  </div>;
}

function Rich({ text }) {
  return <>{splitRich(text).map((part, i) => {
    if (part.type === "svg") return <SvgBlock key={i} code={part.text} />;
    if (part.type === "mermaid") return <MermaidBlock key={i} code={part.text} />;
    if (part.type === "chart") return <ChartBlock key={i} code={part.text} />;
    if (part.type === "compare") return <CompareBlock key={i} code={part.text} />;
    return <Markdown key={i} text={part.text} />;
  })}</>;
}

/* ---------- messages ---------- */

function ImagePreview({ src, alt }) {
  return <a className="image-link" href={src} target="_blank" rel="noreferrer">
    <img className="msg-image" src={src} alt={alt || ""} loading="lazy" />
  </a>;
}

function ToolBlock({ part }) {
  const result = part.result || "";
  const [open, setOpen] = useState(result.length > 0 && result.length <= 420);
  const img = result.trim().startsWith("{") ? (() => {
    const data = safeJson(result, null);
    if (!data || typeof data !== "object") return "";
    for (const key of ["saved", "path", "file", "url", "image", "src"]) {
      if (typeof data[key] === "string" && isImage(data[key])) return data[key].trim();
    }
    return "";
  })() : "";
  const src = img ? (img.startsWith("http") ? img : "/api/file?path=" + encodeURIComponent(img)) : "";
  return <details className="tool" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary><span className="tool-icon">{result ? "✓" : "…"}</span><b>{part.name}</b>
      <span className="tool-hint">{String(part.args || "").slice(0, 140)}</span></summary>
    <div className="tool-body">
      {part.args && <pre className="tool-args">{part.args}</pre>}
      {src && <ImagePreview src={src} alt={part.name} />}
      {result && <pre className="tool-result">{result}</pre>}
    </div>
  </details>;
}

function SubagentRun({ run }) {
  const [open, setOpen] = useState(run.status === "running");
  return <details className="subrun" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary>
      <span className={"run-dot " + (run.status || "running")} />
      <b>{run.emoji || "🤖"} {run.name || "субагент"}</b>
      <span className="run-model">{run.model || "model"}</span>
      <span className="run-status">{run.status}</span>
    </summary>
    <div className="run-body">
      <div className="run-task"><span>задача</span>{run.task}</div>
      {run.steps?.map((s, i) => <div className="run-step" key={i}>
        <span className={"step-kind " + s.type}>{s.type === "tool" ? "tool" : "text"}</span>
        {s.name && <b>{s.name}</b>}
        <pre>{s.text || ""}</pre>
      </div>)}
      {run.text && <pre className="run-result">{run.text}</pre>}
    </div>
  </details>;
}

function AttachmentChip({ att, onRemove }) {
  const isImg = att.kind === "image";
  return <div className={"attachment" + (onRemove ? " removable" : "")}>
    {isImg ? <img src={`/api/attachment/${att.id}/raw`} alt="" /> : <span className="file-icon">📄</span>}
    <span className="att-name" title={att.path}>{att.name}</span>
    <span className="att-meta">{fmtSize(att.size)}{att.ocr ? " · OCR" : ""}</span>
    {onRemove && <button onClick={() => onRemove(att.id)} aria-label="убрать">×</button>}
  </div>;
}

function Message({ msg, agents }) {
  const agent = agentOf(agents, msg.agent_id);
  if (msg.role === "user") {
    return <article className="msg user">
      <div className="msg-head">вы</div>
      <div className="msg-body">
        {msg.attachments?.length > 0 && <div className="attachments">{msg.attachments.map((a) => <AttachmentChip key={a.id} att={a} />)}</div>}
        {msg.content && <Rich text={msg.content} />}
      </div>
    </article>;
  }
  return <article className="msg assistant">
    <div className="msg-head">{agent?.emoji || "✦"} {agent?.name || "агент"}
      {(msg.tin || msg.tout) ? <span className="usage">{msg.tin}→{msg.tout}</span> : null}
    </div>
    <div className="msg-body">
      {msg.runs?.length > 0 && <div className="subruns">{msg.runs.map((r) => <SubagentRun key={r.id} run={r} />)}</div>}
      {msg.reasoning && <details className="reasoning"><summary>рассуждение</summary><pre>{msg.reasoning}</pre></details>}
      {msg.parts?.map((part, i) => part.type === "tool" ? <ToolBlock key={part.id || i} part={part} /> :
        part.text ? <Rich key={i} text={part.text} /> : null)}
    </div>
  </article>;
}

/* ---------- live stream ---------- */

function LiveMessage({ live, agents, running }) {
  if (!live) return null;
  return <article className="msg assistant">
    <div className="msg-head">{live.agent?.emoji || "✦"} {live.agent?.name || "агент"}
      <span className={"live-badge " + (running ? "on" : "")}>{running ? "пишет…" : ""}</span>
    </div>
    <div className="msg-body">
      {live.runs?.length > 0 && <div className="subruns">{live.runs.map((r) => <SubagentRun key={r.id} run={r} />)}</div>}
      {live.reasoning && <details className="reasoning"><summary>рассуждение</summary><pre>{live.reasoning}</pre></details>}
      {live.parts?.map((part, i) => part.type === "tool" ? <ToolBlock key={part.id || i} part={part} /> :
        part.text ? <Rich key={i} text={part.text} /> : null)}
      {live.status && <div className="live-status">{live.status}</div>}
    </div>
  </article>;
}

/* ---------- attachments ---------- */

function Attachments({ items, onRemove }) {
  if (!items.length) return null;
  return <div className="composer-attachments">{items.map((a) => <AttachmentChip key={a.id} att={a} onRemove={onRemove} />)}</div>;
}

/* ---------- agent panel ---------- */

const TOOL_OPTIONS = [
  ["fs_read", "чтение файлов"], ["fs_write", "запись файлов"], ["shell", "команды"],
  ["fetch_url", "интернет"], ["sql", "SQL"], ["memory_add", "память+"],
  ["memory_search", "память?"], ["skill_list", "скиллы"], ["skill_read", "читать скилл"],
];

function AgentPanel({ open, agents, project, editing, draftMode, onClose, onSaved, providers }) {
  const blank = { name: "", emoji: "🤖", system_prompt: "", provider: "", model: "",
    temperature: 0.4, tools: ["*"], full_access: 1, can_delegate: 0, can_be_delegated: 1 };
  const [form, setForm] = useState(blank);
  useEffect(() => { if (open) setForm(editing ? { ...blank, ...editing, tools: editing.tools || ["*"] } : blank); },
    [open, editing]);
  if (!open) return null;
  const set = (key, value) => setForm((f) => ({ ...f, [key]: value }));
  const provider = providers.find((p) => p.name === form.provider) || providers[0];
  const allTools = form.tools.includes("*");
  const toggleTool = (name) => {
    const cur = allTools ? TOOL_OPTIONS.map((x) => x[0]) : [...form.tools];
    const next = cur.includes(name) ? cur.filter((x) => x !== name) : [...cur, name];
    set("tools", next.length ? next : []);
  };
  const save = async () => {
    const body = { ...form, project_id: project.id };
    try {
      if (draftMode && editing?.proposal_id) {
        await api(`/api/agent-proposals/${editing.proposal_id}`, { method: "PATCH", body: { payload: body } });
        await api(`/api/agent-proposals/${editing.proposal_id}/accept`, { method: "POST", body: {} });
      } else if (form.id) {
        await api(`/api/agents/${form.id}`, { method: "PATCH", body });
      } else {
        await api("/api/agents", { method: "POST", body });
      }
      onSaved();
      onClose();
    } catch (exc) { alert(String(exc.message || exc)); }
  };
  const remove = async () => {
    if (!form.id || form.is_main || !confirm(`Удалить агента «${form.name}»?`)) return;
    await api(`/api/agents/${form.id}`, { method: "DELETE" });
    onSaved(); onClose();
  };
  return <div className="agent-overlay" onClick={(e) => e.target === e.currentTarget && onClose()}>
    <div className="agent-panel">
      <div className="agent-panel-head">
        <h3>{form.id ? "агент" : draftMode ? "черновик агента" : "новый агент"}</h3>
        <button className="icon-btn" onClick={onClose}>×</button>
      </div>
      {!draftMode && <div className="agent-list">
        {agents.map((a) => <button key={a.id} className={"agent-chip " + (form.id === a.id ? "on" : "")}
          onClick={() => setForm({ ...blank, ...a, tools: a.tools || ["*"] })}>
          {a.emoji} {a.name}{a.is_main ? " · main" : ""}
        </button>)}
        <button className="agent-chip add" onClick={() => setForm(blank)}>+ новый</button>
      </div>}
      <div className="agent-form">
        <label>имя<input value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="например, критик" /></label>
        <label>эмодзи<input className="emoji-input" value={form.emoji} maxLength={4} onChange={(e) => set("emoji", e.target.value)} /></label>
        <label>провайдер
          <select value={form.provider} onChange={(e) => set("provider", e.target.value)}>
            <option value="">по умолчанию</option>
            {providers.map((p) => <option key={p.name} value={p.name}>{p.label || p.name}</option>)}
          </select>
        </label>
        <label className="wide">модель
          <input list="model-list" value={form.model} onChange={(e) => set("model", e.target.value)}
            placeholder="пусто = модель провайдера по умолчанию" />
          <datalist id="model-list">
            {providers.flatMap((p) => (p.models || []).map((m) => <option key={p.name + m} value={m}>{p.name}</option>))}
          </datalist>
        </label>
        <label>температура<input type="range" min="0" max="2" step="0.1" value={form.temperature}
          onChange={(e) => set("temperature", +e.target.value)} /><span>{form.temperature}</span></label>
        <label className="wide">системный промпт<textarea rows="6" value={form.system_prompt}
          onChange={(e) => set("system_prompt", e.target.value)} placeholder="характер, стиль, рамки" /></label>
        <div className="wide"><span className="field-label">инструменты</span>
          <div className="tool-picker">
            <label className="check"><input type="checkbox" checked={allTools}
              onChange={(e) => set("tools", e.target.checked ? ["*"] : ["fs_read"])} /> все</label>
            {TOOL_OPTIONS.map(([name, label]) => <label className="check" key={name}>
              <input type="checkbox" disabled={allTools} checked={allTools || form.tools.includes(name)}
                onChange={() => toggleTool(name)} />{label}</label>)}
          </div>
        </div>
        <div className="wide checks">
          <label className="check"><input type="checkbox" checked={!!form.full_access}
            onChange={(e) => set("full_access", e.target.checked ? 1 : 0)} /> полный доступ</label>
          <label className="check"><input type="checkbox" checked={!!form.can_delegate}
            onChange={(e) => set("can_delegate", e.target.checked ? 1 : 0)} /> может делегировать</label>
          <label className="check"><input type="checkbox" checked={!!form.can_be_delegated}
            onChange={(e) => set("can_be_delegated", e.target.checked ? 1 : 0)} /> можно делегировать ему</label>
        </div>
      </div>
      <div className="agent-actions">
        {form.id && !form.is_main && <button className="ghost danger" onClick={remove}>удалить</button>}
        <button className="ghost" onClick={onClose}>отмена</button>
        <button className="primary" onClick={save}>{draftMode ? "сохранить черновик" : "сохранить"}</button>
      </div>
    </div>
  </div>;
}

function AgentsRail({ agents, activeId, onSelect, onEdit, onNew }) {
  return <>
    <div className="rail-head agents-head">
      <span>агенты</span>
      <button className="icon-btn" onClick={onNew} title="Новый агент">+</button>
    </div>
    <div className="agents-list">
      {agents.map((a) => <div key={a.id} className={"agent-item " + (activeId === a.id ? "on" : "")}
        onClick={() => onSelect(a.id)} title={a.system_prompt || a.name}>
        <span className="a-emoji">{a.emoji || "🤖"}</span>
        <span className="a-name">{a.name}{a.is_main ? <small>main</small> : null}</span>
        {a.can_be_delegated ? <span className="a-sub" title="можно делегировать">↳</span> : null}
        <button className="more" title="настроить" onClick={(e) => { e.stopPropagation(); onEdit(a); }}>⋯</button>
      </div>)}
    </div>
  </>;
}

function QuestionForm({ data, onSubmit, onSkip }) {
  const [answers, setAnswers] = useState({});
  const [custom, setCustom] = useState({});
  useEffect(() => { setAnswers({}); setCustom({}); }, [data?.request_id]);
  if (!data) return null;
  const qs = data.questions || [];
  const pick = (q, value, multiple) => {
    const id = q.id || q.label;
    setAnswers((all) => {
      if (!multiple) return { ...all, [id]: value };
      const cur = Array.isArray(all[id]) ? all[id] : [];
      return { ...all, [id]: cur.includes(value) ? cur.filter((x) => x !== value) : [...cur, value] };
    });
  };
  const submit = () => {
    const out = {};
    for (const q of qs) {
      const id = q.id || q.label;
      const chosen = answers[id];
      const extra = (custom[id] || "").trim();
      if (q.multiple) out[id] = [...(Array.isArray(chosen) ? chosen : []), ...(extra ? [extra] : [])];
      else out[id] = extra || chosen || "";
    }
    onSubmit(out);
  };
  return <div className="question-card">
    <div className="question-head"><b>нужно уточнить</b><span>{data.intro || "ответь, чтобы я не угадывал"}</span></div>
    {qs.map((q, i) => {
      const id = q.id || q.label || ("q" + i);
      const multiple = !!q.multiple;
      const options = Array.isArray(q.options) ? q.options : [];
      return <div className="question" key={id}>
        <div className="q-label">{i + 1}. {q.label}</div>
        {options.length > 0 && <div className="q-options">
          {options.map((opt) => <label key={opt} className={"q-option " + ((multiple
            ? (answers[id] || []).includes(opt) : answers[id] === opt) ? "on" : "")}>
            <input type={multiple ? "checkbox" : "radio"} name={id} checked={multiple
              ? (answers[id] || []).includes(opt) : answers[id] === opt}
              onChange={() => pick(q, opt, multiple)} />{opt}
          </label>)}
        </div>}
        <input className="q-custom" value={custom[id] || ""} placeholder={q.placeholder || "свой вариант / уточнение"}
          onChange={(e) => setCustom((all) => ({ ...all, [id]: e.target.value }))} />
      </div>;
    })}
    <div className="question-actions">
      <button className="ghost" onClick={() => onSkip()}>пропустить</button>
      <button className="primary" onClick={submit}>ответить</button>
    </div>
  </div>;
}

function ProposalCard({ proposal, onApprove, onReject, onEdit }) {
  const p = proposal.payload || {};
  return <div className="proposal">
    <div className="proposal-head"><b>предложение агента</b><span>{proposal.action === "update" ? "изменение" : "создание"}</span></div>
    <div className="proposal-name">{p.emoji || "🤖"} {p.name || "без имени"} <small>{p.model || "модель по умолчанию"}</small></div>
    {p.system_prompt && <p className="proposal-prompt">{p.system_prompt}</p>}
    <div className="proposal-actions">
      <button className="ghost" onClick={() => onEdit(proposal)}>изменить</button>
      <button className="ghost" onClick={() => onReject(proposal.id)}>отклонить</button>
      <button className="primary" onClick={() => onApprove(proposal.id)}>подтвердить</button>
    </div>
  </div>;
}


/* ---------- выбор модели: дерево провайдер → модели ---------- */
const REASONING_MODEL = /reasoner|thinking|(^|[^a-z])o[34](-|$)|r1$|gigachat-3-(pro|ultra)/i;
const isReasoningModel = (m) => REASONING_MODEL.test(m || "");

function ModelMenu({ providers, provider, model, reasoning, onPick, onReasoning, busy }) {
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState("");
  const box = useRef(null);
  useEffect(() => { if (open) setExpanded(provider || ""); }, [open, provider]);
  useEffect(() => {
    if (!open) return;
    const onDoc = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const onKey = (e) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDoc); document.removeEventListener("keydown", onKey); };
  }, [open]);
  const current = providers.find((p) => p.name === provider);
  return <div className="model-menu" ref={box}>
    <button className="model-btn" onClick={() => setOpen((v) => !v)} aria-haspopup="true" aria-expanded={open}
      title="провайдер и модель">
      <span className="model-op">{current ? (current.label || current.name) : "провайдер"}</span>
      <span className="model-sep" aria-hidden="true">/</span>
      <span className="model-name">{model || current?.model_default || "по умолчанию"}</span>
      {reasoning ? <span className="model-badge" title="размышление включено">✦</span> : null}
      <span className={"model-caret" + (open ? " up" : "")} aria-hidden="true">▾</span>
    </button>
    {open && <div className="model-pop">
      <div className="model-pop-head">провайдер → модель</div>
      <div className="model-ops">
        {providers.map((p) => {
          const models = [...new Set([p.model_default, ...(p.models || [])].filter(Boolean))];
          const isOpen = expanded === p.name;
          const active = p.name === provider;
          return <div className={"op" + (active ? " active" : "")} key={p.name}>
            <button className="op-row" onClick={() => setExpanded(isOpen ? "" : p.name)} aria-expanded={isOpen}>
              <span className="op-dot" aria-hidden="true" />
              <span className="op-label">{p.label || p.name}</span>
              <span className="op-meta">{models.length}</span>
              <span className={"op-caret" + (isOpen ? " up" : "")} aria-hidden="true">▾</span>
            </button>
            {isOpen && <div className="op-models">
              {models.map((m) => <button key={m} className={"mdl" + (active && m === model ? " on" : "")}
                onClick={() => { onPick(p.name, m); setOpen(false); }}>
                <span className="mdl-name">{m}</span>
                {isReasoningModel(m) && <span className="mdl-tag">размышление</span>}
              </button>)}
              {!models.length && <div className="op-empty">модели не заданы</div>}
            </div>}
          </div>;
        })}
      </div>
      <div className="model-foot">
        <span className="model-foot-label">размышление в чате</span>
        <button className={"switch" + (reasoning ? " on" : "")} role="switch" aria-checked={!!reasoning}
          aria-label="размышление" disabled={busy} onClick={() => onReasoning(!reasoning)}><i /></button>
      </div>
    </div>}
  </div>;
}

/* ---------- main ---------- */

function App() {
  const [project, setProject] = useState(null);
  const [chat, setChat] = useState(null);
  const [messages, setMessages] = useState([]);
  const [agents, setAgents] = useState([]);
  const [providers, setProviders] = useState([]);
  const [pending, setPending] = useState([]);
  const [proposals, setProposals] = useState([]);
  const [live, setLive] = useState(null);
  const [busy, setBusy] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [text, setText] = useState("");
  const [ocr, setOcr] = useState(false);
  const [agentOpen, setAgentOpen] = useState(false);
  const [agentEdit, setAgentEdit] = useState(null);
  const [draftMode, setDraftMode] = useState(false);
  const [context, setContext] = useState(null);
  const [question, setQuestion] = useState(null);
  const [notice, setNotice] = useState("");
  const [mood, setMood] = useState(null);
  const [draftFocus, setDraftFocus] = useState(false);
  const [mascotOn, setMascotOn] = useState(() => document.documentElement.dataset.mascot !== "off");
  const wasBusy = useRef(false);
  const composerRef = useRef(null);
  const fileRef = useRef(null);

  useEffect(() => {
    const sync = () => setMascotOn(document.documentElement.dataset.mascot !== "off");
    window.addEventListener("stick:appearance", sync);
    let mo;
    if (typeof MutationObserver !== "undefined") {
      mo = new MutationObserver(sync);
      mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-mascot"] });
    }
    return () => { mo?.disconnect(); window.removeEventListener("stick:appearance", sync); };
  }, []);

  useEffect(() => {
    if (wasBusy.current && !busy) {
      setMood("HAPPY");
      const t = setTimeout(() => setMood(null), 1600);
      wasBusy.current = busy;
      return () => clearTimeout(t);
    }
    wasBusy.current = busy;
  }, [busy]);

  useEffect(() => {
    if (!notice) return;
    setMood("ERROR");
    const t = setTimeout(() => setMood(null), 2600);
    return () => clearTimeout(t);
  }, [notice]);

  const liveTyping = !!live && (!!live.text || !!(live.parts || []).some((p) => p.type === "text" && p.text));
  const mascotState = mood || (busy ? (liveTyping ? "STREAMING" : "THINKING")
    : (draftFocus || text.trim() ? "CURIOUS" : "IDLE"));
  const canSend = !!text.trim() || pending.length > 0;
  const thread = useRef(null);
  const lastId = useRef(0);
  const busyRef = useRef(false);
  const chatRef = useRef(null);
  const controller = useRef(null);
  const near = useRef(true);
  const onScroll = () => { if (thread.current) near.current = thread.current.scrollHeight - thread.current.scrollTop - thread.current.clientHeight < 160; };

  const loadAgents = async (pid) => {
    const list = await api(`/api/agents?project=${encodeURIComponent(pid)}`);
    setAgents(list);
    return list;
  };
  const loadChat = async (c, opts = {}) => {
    if (!c?.id) { setMessages([]); lastId.current = 0; return; }
    const [rows, atts, runs] = await Promise.all([
      api(`/api/chats/${c.id}/messages`),
      api(`/api/attachments?chat=${encodeURIComponent(c.id)}`),
      api(`/api/subagent-runs?chat=${encodeURIComponent(c.id)}`),
    ]);
    if (chatRef.current?.id && chatRef.current.id !== c.id) return;
    const list = groupRows(rows, atts, runs, opts.agents || agents);
    lastId.current = rows.length ? rows[rows.length - 1].id : 0;
    setMessages(list);
    setPending([]);
    if (opts.scroll !== false) near.current = true;
  };
  const open = async (c, p) => {
    controller.current?.abort(); controller.current = null;
    setChat(c || null); chatRef.current = c || null;
    setProject(p || null);
    if (window.STICK?.state) {
      window.STICK.state.chat = c || null;
      window.STICK.state.project = p || null;
    }
    setLive(null); setBusy(false); busyRef.current = false; setNotice(""); setQuestion(null);
    if (!p) return;
    try {
      const [list, props, prov] = await Promise.all([
        api(`/api/agents?project=${encodeURIComponent(p.id)}`),
        api(`/api/agent-proposals?project=${encodeURIComponent(p.id)}`),
        api("/api/bootstrap"),
      ]);
      setAgents(list); setProposals(props); setProviders(prov.providers || []);
      if (c) {
        await loadChat(c, { agents: list });
        setContext(await api(`/api/chats/${c.id}/context`).catch(() => null));
        const st = await api(`/api/chats/${c.id}/state`).catch(() => null);
        if (st?.question) setQuestion(st.question);
      } else { setMessages([]); lastId.current = 0; setContext(null); }
    } catch (exc) { setNotice(String(exc.message || exc)); }
  };
  window.StickChat = { open };

  useEffect(() => {
    let tries = 0;
    const start = async () => {
      const pending = window.__pendingChat;
      const state = window.STICK?.state;
      const p = pending?.project || state?.project;
      const c = pending?.chat ?? state?.chat;
      if (p) { await open(c, p); return; }
      if (tries++ < 40) { setTimeout(start, 100); return; }
      try {
        const b = await api("/api/bootstrap");
        setProviders(b.providers || []);
        const first = b.projects?.[0] || null;
        if (first) await open(null, first);
      } catch { /* app not ready */ }
    };
    start();
  }, []);

  useEffect(() => {
    if (!chat?.id) return;
    chatRef.current = chat;
  }, [chat?.id]);

  // poll the server so another tab / subagent / external run appears without F5
  useEffect(() => {
    if (!chat?.id) return;
    let stop = false;
    const tick = async () => {
      if (busyRef.current || controller.current) return;
      try {
        const st = await api(`/api/chats/${chat.id}/state`);
        if (!stop && (st.last_id || 0) !== lastId.current) await loadChat(chat);
      } catch { /* server restarting */ }
    };
    const timer = setInterval(tick, 2500);
    const focus = () => { if (document.visibilityState === "visible") tick(); };
    window.addEventListener("focus", focus);
    document.addEventListener("visibilitychange", focus);
    return () => { stop = true; clearInterval(timer); window.removeEventListener("focus", focus); document.removeEventListener("visibilitychange", focus); };
  }, [chat?.id]);

  useLayoutEffect(() => {
    if (thread.current && near.current) thread.current.scrollTop = thread.current.scrollHeight;
  }, [messages, live]);

  const currentAgent = agentOf(agents, chat?.agent_id);
  const effectiveModel = currentAgent?.model || chat?.model || providers.find((p) => p.name === (currentAgent?.provider || chat?.provider))?.model_default || "";

  const ensureChat = async () => {
    if (chat?.id) return chat;
    if (!project) throw new Error("сначала выбери проект");
    const created = await api("/api/chats", { method: "POST", body: { project_id: project.id,
      agent_id: currentAgent?.id || "", provider: currentAgent?.provider || "", model: currentAgent?.model || "" } });
    setChat(created); chatRef.current = created;
    window.STICK.state.chat = created;
    window.STICK.state.boot?.chats?.unshift(created);
    window.StickShell?.refreshRail?.();
    return created;
  };

  const attachGiven = async (path) => {
    try {
      const res = await api("/api/attachments", { method: "POST", body: {
        path, project_id: project?.id || "", chat_id: chat?.id || "", ocr } });
      if (!res.ok) throw new Error(res.error || "не удалось прочитать файл");
      setPending((list) => [...list, res.attachment]);
      if (res.attachment.preview && ocr) setNotice("OCR: " + res.attachment.preview.slice(0, 160));
    } catch (exc) { setNotice(String(exc.message || exc)); }
  };
  const attachManual = async () => {
    const path = window.prompt("Путь к файлу (можно вне проекта)");
    if (path?.trim()) await attachGiven(path.trim());
  };

  const dropFiles = async (files) => {
    for (const file of files) {
      const q = new URLSearchParams({ name: file.name, project: project?.id || "",
        chat: chat?.id || "", ocr: ocr ? "1" : "0" });
      const res = await fetch("/api/upload?" + q.toString(), { method: "POST", body: file });
      if (!res.ok) { setNotice("не удалось загрузить " + file.name); continue; }
      const data = await res.json();
      if (data.attachment) setPending((list) => [...list, data.attachment]);
    }
  };

  const removePending = async (id) => {
    setPending((list) => list.filter((a) => a.id !== id));
    try { await api(`/api/attachments/${id}`, { method: "DELETE" }); } catch { /* already sent */ }
  };

  const syncAfterRun = async (c) => {
    try {
      const rows = await api(`/api/chats/${c.id}/messages`);
      const [atts, runs] = await Promise.all([
        api(`/api/attachments?chat=${encodeURIComponent(c.id)}`),
        api(`/api/subagent-runs?chat=${encodeURIComponent(c.id)}`),
      ]);
      lastId.current = rows.length ? rows[rows.length - 1].id : 0;
      setMessages(groupRows(rows, atts, runs, agents));
      setContext(await api(`/api/chats/${c.id}/context`).catch(() => null));
      if (project) {
        const list = await api(`/api/chats?project=${encodeURIComponent(project.id)}`).catch(() => []);
        const fresh = list.find((x) => x.id === c.id);
        if (fresh) {
          setChat(fresh); window.STICK.state.chat = fresh;
          window.STICK.state.boot.chats = list;
          window.StickShell?.refreshRail?.();
        }
      }
    } catch { /* keep live view */ }
  };

  const send = async () => {
    if (busy || (!text.trim() && !pending.length)) return;
    let c;
    try { c = await ensureChat(); } catch (exc) { setNotice(String(exc.message || exc)); return; }
    const userText = text.trim();
    const atts = pending;
    setText(""); setPending([]); setBusy(true); busyRef.current = true; setStopping(false);
    setNotice("");
    setMessages((list) => [...list, { role: "user", id: "local-" + Date.now(), content: userText, attachments: atts }]);
    setLive({ agent: agentOf(agents, c.agent_id), parts: [{ type: "text", text: "" }], reasoning: "",
      runs: [], status: "думаю…" });
    near.current = true;
    const ctrl = new AbortController(); controller.current = ctrl;
    try {
      const res = await fetch(`/api/chats/${c.id}/send`, { method: "POST",
        headers: { "Content-Type": "application/json" }, signal: ctrl.signal,
        body: JSON.stringify({ text: userText, attachment_ids: atts.map((a) => a.id) }) });
      if (!res.ok) {
        let msg = await res.text(); try { msg = JSON.parse(msg).error || msg; } catch { /* text */ }
        if (res.status === 409) msg = "в этом чате уже идёт генерация — дождитесь ответа";
        throw new Error(msg);
      }
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          let ev = "message", data = "";
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) ev = line.slice(6).trim();
            else if (line.startsWith("data:")) data += line.slice(5).trim();
          }
          if (!data) continue;
          let p = {}; try { p = JSON.parse(data); } catch { continue; }
          if (ev === "agent_offer") {
            setProposals((list) => [p, ...list.filter((x) => x.id !== p.id)]);
            continue;
          }
          if (ev === "question") { setQuestion(p); continue; }
          setLive((cur) => {
            if (!cur) return cur;
            const next = { ...cur, parts: cur.parts.map((x) => ({ ...x })), runs: (cur.runs || []).map((x) => ({ ...x })) };
            if (ev === "step") next.status = "думаю…";
            else if (ev === "delta") {
              if (p.kind === "reasoning") next.reasoning = (next.reasoning || "") + p.text;
              else {
                const last = next.parts[next.parts.length - 1];
                if (last?.type === "text") last.text += p.text;
                else next.parts.push({ type: "text", text: p.text });
              }
              next.status = "";
            } else if (ev === "tool_start") {
              next.parts.push({ type: "tool", id: "live-" + Date.now() + "-" + Math.random(), name: p.name, args: p.args || "", result: "" });
              next.status = "вызываю " + p.name + "…";
            } else if (ev === "tool_result") {
              for (let i = next.parts.length - 1; i >= 0; i -= 1) {
                if (next.parts[i].type === "tool" && !next.parts[i].result) { next.parts[i].result = p.result || ""; break; }
              }
              next.status = "думаю…";
            } else if (ev === "subagent_start") {
              next.runs.push({ id: p.id, name: p.name, emoji: p.emoji, model: p.model, task: p.task,
                text: "", status: "running", steps: [] });
              next.status = "субагент " + p.name + "…";
            } else if (ev === "subagent_delta") {
              const r = next.runs.find((x) => x.id === p.id);
              if (r && p.kind === "text") { r.text += p.text; r.steps.push({ type: "text", text: p.text }); }
            } else if (ev === "subagent_tool_start") {
              const r = next.runs.find((x) => x.id === p.id);
              if (r) r.steps.push({ type: "tool", name: p.name, text: p.args || "" });
            } else if (ev === "subagent_tool_result") {
              const r = next.runs.find((x) => x.id === p.id);
              if (r) r.steps.push({ type: "tool", name: p.name, text: String(p.result || "").slice(0, 2000) });
            } else if (ev === "subagent_done") {
              const r = next.runs.find((x) => x.id === p.id);
              if (r) { r.status = p.error ? "error" : "done"; r.text = p.text || r.text; }
            } else if (ev === "error") {
              next.status = "ошибка: " + (p.message || "");
            }
            return next;
          });
        }
      }
    } catch (exc) {
      if (stopping || exc.name === "AbortError") setLive((cur) => cur ? { ...cur, status: "⏹ остановлено" } : cur);
      else setNotice(String(exc.message || exc));
    } finally {
      controller.current = null; setBusy(false); busyRef.current = false;
      await syncAfterRun(c);
      setLive(null);
      loadAgents(project.id).catch(() => {});
    }
  };

  const stop = async () => {
    if (!busy || !chat?.id) return;
    setStopping(true);
    try { await api(`/api/chats/${chat.id}/stop`, { method: "POST", body: {} }); } catch { /* done */ }
    controller.current?.abort();
  };

  const selectAgent = async (id) => {
    const a = agents.find((x) => x.id === id);
    if (!a) return;
    if (chat?.id) {
      const updated = await api(`/api/chats/${chat.id}`, { method: "PATCH", body: { agent_id: id } });
      setChat(updated); chatRef.current = updated; window.STICK.state.chat = updated;
    } else {
      setChat((c) => ({ ...(c || {}), agent_id: id }));
    }
    setLive(null);
  };

  const pickModel = async (provider, model) => {
    try {
      if (chat?.id) {
        const updated = await api(`/api/chats/${chat.id}`, { method: "PATCH", body: { provider, model } });
        setChat(updated); chatRef.current = updated; window.STICK.state.chat = updated;
      } else {
        setChat((c) => ({ ...(c || {}), provider, model }));
      }
    } catch (exc) { setNotice(String(exc.message || exc)); }
  };

  const toggleReasoning = async (next) => {
    try {
      if (chat?.id) {
        const updated = await api(`/api/chats/${chat.id}`, { method: "PATCH", body: { reasoning: next ? 1 : 0 } });
        setChat(updated); chatRef.current = updated; window.STICK.state.chat = updated;
      } else {
        setChat((c) => ({ ...(c || {}), reasoning: next ? 1 : 0 }));
      }
    } catch (exc) { setNotice(String(exc.message || exc)); }
  };

  const approve = async (id) => {
    try { await api(`/api/agent-proposals/${id}/accept`, { method: "POST", body: {} }); }
    catch (exc) { setNotice(String(exc.message || exc)); }
    setProposals((list) => list.filter((x) => x.id !== id));
    if (project) loadAgents(project.id);
  };
  const reject = async (id) => {
    try { await api(`/api/agent-proposals/${id}/reject`, { method: "POST", body: {} }); } catch { /* ignore */ }
    setProposals((list) => list.filter((x) => x.id !== id));
  };
  const answerQuestion = async (answers) => {
    if (!chat?.id || !question?.request_id) return;
    try {
      await api(`/api/chats/${chat.id}/answer`, { method: "POST", body: {
        request_id: question.request_id, answers } });
      setQuestion(null);
    } catch (exc) { setNotice(String(exc.message || exc)); }
  };
  const editProposal = (p) => {
    setAgentEdit({ ...(p.payload || {}), proposal_id: p.id, id: "" });
    setDraftMode(true); setAgentOpen(true);
  };
  const railNode = typeof document !== "undefined" ? document.getElementById("agents-rail") : null;

  // без проекта чату не на чем работать — приглашаем создать проект
  if (!project) {
    return <div className="chat-shell">
      <div className="empty-project">
        <div className="empty-mark">✦</div>
        <h2>сначала проект</h2>
        <p>Проект — это папка, в которой агент читает и пишет файлы. Чат живёт внутри проекта.</p>
        <button className="ghost primary" onClick={() => window.StickShell?.newProject?.()}>+ создать проект</button>
      </div>
    </div>;
  }

  return <div className="chat-shell">
    <div className="chat-head">
      <div className="agent-pick">
        <select value={chat?.agent_id || currentAgent?.id || ""} onChange={(e) => selectAgent(e.target.value)}>
          {agents.map((a) => <option key={a.id} value={a.id}>{a.emoji} {a.name}{a.is_main ? " · main" : ""}</option>)}
        </select>
        <ModelMenu providers={providers} provider={currentAgent?.provider || chat?.provider || ""}
          model={effectiveModel} reasoning={!!(chat?.reasoning)} busy={busy}
          onPick={pickModel} onReasoning={toggleReasoning} />
      </div>
      <div className="chat-tools">
        {project && <button className="icon-pill" onClick={async () => {
          const value = !project.full_access;
          if (value && !confirm("Полный доступ разрешит агенту писать файлы и выполнять команды. Включить?")) return;
          const updated = await api(`/api/projects/${project.id}`, { method: "PATCH", body: { full_access: value } });
          setProject(updated); window.STICK.state.project = updated; window.StickShell?.refreshRail?.();
        }}>{project.full_access ? "полный доступ" : "только чтение"}</button>}
      </div>
    </div>

    <div className="thread" ref={thread} onScroll={onScroll}>
      <div className="thread-inner">
      {!messages.length && !live && <div className="empty-chat">
        <div className="empty-mark">✦</div>
        <h2>что делаем?</h2>
        <p>Прикрепи файл, выбери агента или просто напиши задачу. Всё локально, на этой машине.</p>
        <div className="empty-suggests">
          {["прочитай файл и сделай выжимку", "сравни два варианта таблицей", "построй график по данным", "сделай схему процесса"].map((s) =>
            <button key={s} onClick={() => setText(s)}>{s}</button>)}
        </div>
      </div>}
      {messages.map((m, i) => <Message key={m.id || i} msg={m} agents={agents} />)}
      <LiveMessage live={live} agents={agents} running={busy} />
      {proposals.length > 0 && <div className="proposals">{proposals.map((p) =>
        <ProposalCard key={p.id} proposal={p} onApprove={approve} onReject={reject} onEdit={editProposal} />)}</div>}
      </div>
    </div>

    <Mascot state={mascotState} enabled={mascotOn} composerRef={composerRef} />

    {notice && <div className="notice" onClick={() => setNotice("")}>{notice}</div>}
    <QuestionForm data={question} onSubmit={answerQuestion} onSkip={() => answerQuestion({})} />

    <div className="composer" ref={composerRef}
      onDragOver={(e) => { e.preventDefault(); }}
      onDrop={(e) => { e.preventDefault(); if (e.dataTransfer?.files?.length) dropFiles([...e.dataTransfer.files]); }}>
      <Attachments items={pending} onRemove={removePending} />
      <textarea id="input" rows="1" value={text} placeholder="что делаем?"
        onFocus={() => setDraftFocus(true)} onBlur={() => setDraftFocus(false)}
        onChange={(e) => { setText(e.target.value); e.target.style.height = "auto"; e.target.style.height = Math.min(e.target.scrollHeight, 220) + "px"; }}
        onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } }} />
      <div className="composer-bar">
        <div className="composer-left">
          <button className="icon-pill" onClick={() => fileRef.current?.click()} title="Прикрепить файл">📎</button>
          <input ref={fileRef} className="file-hidden" type="file" multiple
            onChange={(e) => { const files = [...(e.target.files || [])]; e.target.value = ""; if (files.length) dropFiles(files); }} />
          <button className="icon-pill" onClick={attachManual} title="Ввести путь вручную">путь</button>
          <label className="ocr-toggle"><input type="checkbox" checked={ocr} onChange={(e) => setOcr(e.target.checked)} /> OCR</label>
          <span className="context-label">{context ? `${context.pct}% · ${Math.round(context.used / 1000)}k/${Math.round(context.limit / 1000)}k` : ""}</span>
        </div>
        <div className="composer-right">
          <span className="hint">{busy ? (stopping ? "останавливаю…" : "генерация…") : "Enter — отправить"}</span>
          <button className={"send v5 " + (busy ? "stop" : "")} onClick={busy ? stop : send}
            disabled={!busy && !canSend} aria-label={busy ? "остановить" : "отправить"}
            title={busy ? "остановить" : "отправить"}>
            {busy ? <span className="stop-square" /> : <svg className="send-icon" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M21 3 3 10.5l6.6 2.2L21 3Z" />
              <path d="M9.6 12.7 12.9 21l8.1-18" />
            </svg>}
          </button>
        </div>
      </div>
    </div>

    <AgentPanel open={agentOpen} agents={agents} project={project} editing={agentEdit}
      draftMode={draftMode} providers={providers} onClose={() => { setAgentOpen(false); setAgentEdit(null); setDraftMode(false); }}
      onSaved={() => {
        if (!project) return;
        loadAgents(project.id);
        api(`/api/agent-proposals?project=${encodeURIComponent(project.id)}`).then(setProposals).catch(() => {});
      }} />
    {railNode && createPortal(<AgentsRail agents={agents} activeId={chat?.agent_id || currentAgent?.id}
      onSelect={selectAgent} onEdit={(a) => { setAgentEdit(a); setDraftMode(false); setAgentOpen(true); }}
      onNew={() => { setAgentEdit(null); setDraftMode(false); setAgentOpen(true); }} />, railNode)}
  </div>;
}

createRoot(document.getElementById("chat-root")).render(<App />);
