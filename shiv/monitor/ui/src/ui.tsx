// Shared pieces. React renders every value as text; nothing here sets HTML.
import { createContext, useCallback, useContext, useLayoutEffect, useRef, useState, type ReactNode } from "react";

export const fmt = (n?: number | null) => n == null ? "–" : n >= 1e9 ? (n / 1e9).toFixed(2) + "B"
  : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(Math.round(n));
export const dur = (s?: number | null) => s == null ? "–" : s < 60 ? Math.round(s) + "s"
  : s < 3600 ? (s / 60).toFixed(1) + "m" : (s / 3600).toFixed(1) + "h";
export const usd = (v?: number | null) => v == null ? "–" : v > 0 && v < 0.005 ? "<$0.01" : "$" + Number(v).toFixed(2);
export const short = (s?: string | null) => s ? String(s).slice(0, 12) : "";
export const when = (s?: string | null) => s ? String(s).replace("T", " ").slice(0, 16) : "";
export const pct = (v?: number | null) => v == null ? "–" : Math.round(v * 100) + "%";
export const sumKnown = (vals: (number | null | undefined)[]) => {
  const v = vals.filter((x): x is number => x != null);
  return v.length ? v.reduce((a, b) => a + b, 0) : null;
};
export function ago(iso: string | null | undefined, now: number) {
  if (!iso) return "–";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "–";
  const s = Math.max(0, (now - t) / 1000);
  return s < 60 ? "just now" : s < 3600 ? Math.floor(s / 60) + "m ago" : s < 172800 ? (s / 3600).toFixed(1) + "h ago"
    : Math.floor(s / 86400) + "d ago";
}

const KIND: Record<string, string> = {
  pass: "good", ok: "good", done: "good", valid: "good", passed: "good", right: "good", integrated: "good",
  active: "info", launched: "info", running: "info", working: "info", "team working": "info", info: "info",
  fail: "critical", failed: "critical", wrong: "critical", "invalid answer": "critical", "wrong definition": "critical",
  changed: "warning", paused: "warning", "incomplete answer": "warning", "not finished": "warning",
  "no record": "warning", quiet: "warning", unconfirmed: "warning", overdue: "serious", "rule broken": "serious",
};
export const statusClass = (s?: string | null) => "s-" + String(s || "none").replace(/\s+/g, "-");
export function Badge({ label, kind }: { label: string; kind?: string }) {
  return <span className={"badge b-" + (kind || KIND[String(label).toLowerCase()] || "neutral")}>{String(label)}</span>;
}

export function Tile({ k, v, hint, children }: { k: string; v: ReactNode; hint?: ReactNode; children?: ReactNode }) {
  return <div className="tile"><div className="k">{k}</div><div className="v">{v}</div>
    {hint ? <div className="h">{hint}</div> : null}{children}</div>;
}

export function Meter({ label, used, limit }: { label: string; used?: number | null; limit?: number | null }) {
  if (!limit || used == null) return null;
  const f = Math.min(1, used / limit), p = Math.round(100 * used / limit) + "% used";
  return <div className={"meter" + (f >= .9 ? " hot" : "")} role="meter" aria-label={label} aria-valuemin={0}
    aria-valuemax={limit} aria-valuenow={Math.min(used, limit)} aria-valuetext={p} title={p}>
    <i style={{ width: (f * 100).toFixed(1) + "%" }} /></div>;
}

export type Col<R> = { label: string; num?: boolean; cell: (r: R) => ReactNode };
// A table wider than its box becomes focusable, so it can be scrolled by keyboard.
export function Table<R>({ cols, rows, label, empty, rowKey }:
  { cols: Col<R>[]; rows: R[]; label: string; empty?: string; rowKey: (r: R, i: number) => string }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const w = ref.current;
    if (!w) return;
    const fit = () => { if (w.scrollWidth > w.clientWidth) w.tabIndex = 0; else w.removeAttribute("tabindex"); };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(w);
    return () => ro.disconnect();
  });
  return <div className="tablewrap" role="region" aria-label={label} ref={ref}>
    {!rows.length ? <div className="empty">{empty || "Nothing yet."}</div> :
      <table><thead><tr>{cols.map(c => <th key={c.label} className={c.num ? "num" : undefined} scope="col">{c.label}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={rowKey(r, i)}>{cols.map(c =>
          <td key={c.label} className={c.num ? "num" : undefined}>{c.cell(r)}</td>)}</tr>)}</tbody></table>}
  </div>;
}

export function Bars({ items }: { items: { label: string; value: number | null }[] }) {
  const max = Math.max(1, ...items.map(i => i.value || 0));
  return <div className="card bars" role="img" aria-label={items.map(i => i.label + ": " + fmt(i.value)).join(", ")}>
    {items.map(i => [
      <div key={i.label + ":l"} className="l" title={i.label}>{i.label}</div>,
      <div key={i.label + ":t"} className="track" title={i.label + ": " + fmt(i.value)}>
        <div className="fill" style={{ width: (100 * (i.value || 0) / max).toFixed(1) + "%" }} /></div>,
      <div key={i.label + ":v"} className="v">{fmt(i.value)}</div>])}
  </div>;
}

export function Disclosure({ label, children }: { label: string; children: ReactNode }) {
  return <details><summary>{label}</summary>{children}</details>;
}

export function Kv({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="kv">{rows.map(([k, v]) => [<dt key={k + ":k"}>{k}</dt>, <dd key={k + ":v"}>{v}</dd>])}</dl>;
}

export function Stale({ error }: { error?: string }) {
  return error ? <p className="note" role="alert"><Badge label="not updated" kind="warning" /> {error}; showing the last good data.</p> : null;
}

export function Shell({ title, side, children }: { title: string; side: ReactNode; children: ReactNode }) {
  return <div className="shell">
    <aside aria-label={title}><div className="side-title">{title}</div>{side}</aside>
    <section className="body">{children}</section>
  </div>;
}

export function Item({ label, meta, current, onClick, mini }:
  { label: string; meta: ReactNode[]; current: boolean; onClick: () => void; mini?: number | null }) {
  return <button className="item" type="button" aria-current={current ? "true" : "false"} onClick={onClick}>
    <span className="t">{label}</span>
    <span className="m">{meta.map((m, i) => <span key={i}>{m}</span>)}</span>
    {mini != null ? <div className="mini"><i style={{ width: mini.toFixed(1) + "%" }} /></div> : null}
  </button>;
}

type ToastFn = (msg: string, err?: boolean) => void;
const ToastContext = createContext<ToastFn>(() => {});
export const useToast = () => useContext(ToastContext);
export function ToastProvider({ children }: { children: ReactNode }) {
  const [t, setT] = useState<{ msg: string; err: boolean; on: boolean }>({ msg: "", err: false, on: false });
  const timer = useRef<number | undefined>(undefined);
  const show = useCallback<ToastFn>((msg, err = false) => {
    setT({ msg, err, on: true });
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setT(x => ({ ...x, on: false })), 3500);
  }, []);
  return <ToastContext.Provider value={show}>{children}
    <div className={"toast" + (t.on ? " on" : "") + (t.err ? " err" : "")} role="alert">{t.msg}</div>
  </ToastContext.Provider>;
}
