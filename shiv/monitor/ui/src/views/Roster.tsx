// Agents: OpenShiv's own agents only, grouped by run, with engine trials and checks.
import { useRef, useState } from "react";
import { getJSON } from "../api";
import { useData } from "../live";
import { Badge, Bars, Disclosure, dur, fmt, Item, Kv, Shell, Stale, sumKnown, Table, Tile, usd, useToast, when } from "../ui";

type Row = {
  id: string; status?: string; kind: string; task?: string; task_role?: string; agent?: string; description?: string;
  model?: string; seconds?: number | null; output_tokens?: number | null; all_tokens?: number | null; cost_usd?: number | null;
};
type Group = { id: string; title: string; state: string; agents: Row[] };
type Summary = {
  basis: string; notes?: string[]; groups: Group[];
  total: { agents: number; unlinked_launches?: number; output_tokens: number | null; all_tokens: number | null; cost_usd: number | null; groups: number };
};
type Detail = {
  id: string; role?: string; description?: string; model?: string; started?: string; ended?: string; duration_s?: number;
  input_tokens?: number; output_tokens?: number; thinking_tokens?: number; cache_read_tokens?: number;
  cache_creation_tokens?: number; tool_calls?: Record<string, number>; files_read?: string[]; files_written?: string[];
};

export default function Roster() {
  const { data: s, error } = useData<Summary>("/api/summary");
  const [sel, setSel] = useState<string | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const detailSeq = useRef(0);
  const toast = useToast();
  if (!s) return error ? <div className="empty" role="alert">Could not load this view: {error}</div> : <div className="empty">Loading…</div>;

  const groups = s.groups;
  const current = groups.find(g => g.id === sel) || groups.find(g => g.agents.length) || groups[0];
  const outOf = (g: Group) => sumKnown(g.agents.map(x => x.output_tokens));
  const maxOut = Math.max(1, ...groups.map(g => outOf(g) || 0));
  const withTokens = groups.filter(x => (outOf(x) || 0) > 0);
  const unlinked = s.total.unlinked_launches || 0;
  const pickGroup = (id: string) => { setSel(id); setDetail(null); detailSeq.current++; };
  const open = async (id: string) => {
    const my = ++detailSeq.current, group = current?.id; // a late answer for an earlier click or group is dropped
    let rows: Detail[];
    try { rows = await getJSON<Detail[]>("/api/agents?id=" + encodeURIComponent(id)); }
    catch (err) { if (my === detailSeq.current) toast("Agent details failed: " + (err as Error).message, true); return; }
    if (my !== detailSeq.current || group !== current?.id) return;
    if (!rows[0]) { toast("No record for this agent.", true); return; }
    setDetail(rows[0]);
  };

  return <Shell title="Shiv runs and engine work" side={groups.length ? groups.map(g =>
    <Item key={g.id} label={g.title} current={g.id === current?.id} onClick={() => pickGroup(g.id)}
      meta={[<Badge label={g.state} />, `${g.agents.length} entries`, `${fmt(outOf(g))} out`]}
      mini={outOf(g) == null ? null : 100 * (outOf(g) || 0) / maxOut} />) : <div className="empty small">Nothing yet.</div>}>
    <Stale error={error} />
    <div className="head"><h2>Agents</h2><span className="muted small">OpenShiv's own agents only</span></div>
    <p className="note">{s.basis}</p>
    {(s.notes || []).map(n => <p key={n} className="note"><Badge label="partial read" kind="warning" /> {n}</p>)}
    <div className="tiles">
      <Tile k="Shiv agents" v={fmt(s.total.agents)}
        hint={`${s.total.groups} groups` + (unlinked ? ` · ${unlinked} launch${unlinked > 1 ? "es" : ""} without a record` : "")} />
      <Tile k="Output tokens" v={fmt(s.total.output_tokens)} hint="where recorded" />
      <Tile k="All tokens" v={fmt(s.total.all_tokens)} hint="incl. cache reads" />
      <Tile k="Engine cost" v={usd(s.total.cost_usd)} hint="validator trials only" />
    </div>
    {withTokens.length ? <><h3>Output tokens by run</h3><Bars items={withTokens.map(x => ({ label: x.title, value: outOf(x) }))} /></> : null}
    {current ? <><h3>{current.title}</h3>
      <Table label={current.title} empty="No agents in this group." rows={current.agents} rowKey={a => a.id} cols={[
        { label: "Status", cell: a => <Badge label={a.status || "unknown"} /> },
        { label: "Kind", cell: a => a.kind },
        { label: "Task", cell: a => <><div>{a.task_role || ""}</div><div className="mono muted">{a.task || ""}</div></> },
        { label: "Agent", cell: a => <span className="mono">{a.agent || ""}</span> },
        { label: "What", cell: a => a.description || "" },
        { label: "Model", cell: a => <span className="small" style={{ whiteSpace: "nowrap" }}>{(a.model || "").replace("claude-", "")}</span> },
        { label: "Time", num: true, cell: a => dur(a.seconds) },
        { label: "Out tok", num: true, cell: a => fmt(a.output_tokens) },
        { label: "All tok", num: true, cell: a => fmt(a.all_tokens) },
        { label: "Cost", num: true, cell: a => usd(a.cost_usd) },
        { label: "Details", cell: a => a.kind === "Claude subagent" ? <button className="btn" type="button"
          aria-label={"Details for " + (a.agent || "agent") + " " + a.id} onClick={() => open(a.id)}>Details</button> : "" },
      ]} /></> : null}
    {detail ? <DetailCard r={detail} onClose={() => { setDetail(null); detailSeq.current++; }} /> : null}
  </Shell>;
}

function DetailCard({ r, onClose }: { r: Detail; onClose: () => void }) {
  const tools = Object.entries(r.tool_calls || {}).sort((a, b) => b[1] - a[1]);
  return <section className="card pad drawer" aria-labelledby="agent-drawer-title" onKeyDown={e => { if (e.key === "Escape") onClose(); }}>
    <div className="head">
      <h2 id="agent-drawer-title" tabIndex={-1} ref={el => el?.focus()} style={{ fontSize: 16 }}>{r.role || "agent"}</h2>
      <span className="mono muted">{r.id}</span>
      <button className="btn" type="button" style={{ marginLeft: "auto" }} onClick={onClose}>Close</button>
    </div>
    <Kv rows={[
      ["Task", r.description || "–"], ["Model", r.model || "–"],
      ["Span", `${when(r.started)} → ${when(r.ended)} (${dur(r.duration_s)})`],
      ["Tokens", `input ${fmt(r.input_tokens)} · output ${fmt(r.output_tokens)} · thinking ${fmt(r.thinking_tokens)} · cache read ${fmt(r.cache_read_tokens)} · cache write ${fmt(r.cache_creation_tokens)}`],
      ["Tools", tools.length ? tools.map(([k, v]) => <span key={k} className="chip">{`${k} ×${v}`}</span>) : "none"],
    ]} />
    <Disclosure label={`Files written (${(r.files_written || []).length})`}><pre>{(r.files_written || []).join("\n") || "none"}</pre></Disclosure>
    <Disclosure label={`Files read (${(r.files_read || []).length})`}><pre>{(r.files_read || []).slice(0, 80).join("\n") || "none"}</pre></Disclosure>
  </section>;
}
