// Org chart: OpenShiv's own org only (owner, Shiv as CEO, directors, managers, engineers, and the
// subagents of Shiv's own sessions that no assignment links to).
// Status, live work and sign-offs come from /api/org; the chart redraws when the server says the
// data changed, and again when a status is due to change (next_change).
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Background, Controls, Handle, Position, ReactFlow, type Edge, type Node, type NodeProps, type ReactFlowInstance } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useData, useNow } from "../live";
import { ago, Badge, dur, fmt, Kv, short, Stale, statusClass, when } from "../ui";

type Live = { tool: string; at: string | null; open: boolean } | null;
type Executor = {
  kind: string; id: string; status: string; reason: string; model?: string; started?: string; ended?: string;
  duration_s?: number; output_tokens?: number; budget_tokens?: number; tokens?: number; tool_calls?: number;
  limit_s?: number; stage?: string; verdict?: string; live?: Live; last_activity?: string | null;
  session?: string; role?: string | null; description?: string | null; // Shiv session agents only
};
type Gate = {
  run?: string; stage: string; verdict: string; by_role?: string; by_task?: string; actor_role?: string;
  actor_task?: string; source?: string; ts?: string; candidate?: string; merge?: string;
};
type Assignment = {
  id: string; run: string; run_title: string; run_state: string; role: string; function: string | null;
  title: string; depth: number; parent: string | null; requested_by: string | null; state: string; status: string;
  reason: string; created: string; updated: string; last_activity: string | null; executors: Executor[];
  judged: Gate[]; signoffs: Gate[]; scope: string[]; depends_on: string[];
  budget: { tokens: number | null; seconds: number | null; used_tokens: number | null };
  director: string | null; rank: string;
};
type Director = {
  id: string; function: string; role: string; title: string; status: string; reason: string;
  team_status: string; assignments: string[]; counts: Record<string, number>;
};
type Run = { id: string; title: string; state: string; stage: string };
type OrgData = {
  basis: string; scope: string; generated: string; working_seconds: number; session_window_seconds: number;
  next_change: string | null;
  ceo: {
    name: string; title: string; status: string; reason: string; team_status: string; last_activity: string | null;
    assignments: Assignment[]; runs: Run[]; owner_actions: { run: string; task: string | null; kind: string; ts: string }[];
    counts: Record<string, number>; sessions: Executor[]; session_agents: Executor[];
  };
  directors: Director[]; agents: Assignment[]; unattributed: Gate[];
};

const FUNCTION_NAME: Record<string, string> = {
  architect: "Architecture", coder: "Engineering", tester: "Quality", validator: "Validation",
  evaluator: "Evaluation", orchestrator: "Shiv (CEO)",
};
const MEANING: [string, string][] = [
  ["working", "activity seen in the last 2 minutes"],
  ["running", "started within its time limit; no live signal, so unconfirmed"],
  ["quiet", "no activity seen for over 2 minutes"],
  ["overdue", "past its time limit with no result"],
  ["no record", "launched, but nothing is linked to the launch"],
  ["unconfirmed", "a result was recorded, but the records do not say which attempt it belongs to"],
  ["waiting", "requested or admitted, not launched"],
  ["done", "the task is closed"],
  ["offline", "no open assignment"],
];
const W = 248, H = 128, GX = 28, GY = 64;

type Pick = { kind: "owner" } | { kind: "ceo" } | { kind: "director"; id: string } | { kind: "agent"; id: string }
  | { kind: "session"; id: string };
type Card = {
  key: string; pick: Pick; cls: string; who: string; what: string; status: string; now: string;
  chips: ReactNode[]; live: boolean;
};
type TreeNode = { card: Card; children: TreeNode[] };

function nowText(a: Assignment) {
  const live = a.executors.find(e => e.live && (e.status === "working" || e.status === "running"));
  if (live?.live) return (live.live.open ? "in " : "last: ") + live.live.tool + " · " + a.title;
  return a.title;
}

function countChips(counts: Record<string, number>) {
  return Object.entries(counts).map(([s, n]) => <Badge key={s} label={n + " " + s} />);
}

// The team chip only when it says something the own status does not.
const teamChip = (own: string, team: string) => team === own ? [] : [<Badge key="t" label={team} />];

function buildTree(d: OrgData): TreeNode {
  const agentCard = (a: Assignment): Card => ({
    key: a.id, pick: { kind: "agent", id: a.id }, cls: statusClass(a.status), who: a.title,
    what: (a.rank === "manager" ? "Manager" : "Engineer") + " · " + (FUNCTION_NAME[a.role] || a.role),
    status: a.status, now: a.reason, chips: [<Badge key="s" label={a.status} />], live: ["working", "running"].includes(a.status),
  });
  const lower = d.agents.filter(a => a.depth >= 2);
  const kids = (parent: string, director: string): TreeNode[] => lower
    .filter(a => a.director === director && (a.parent === parent || (parent === director && !lower.some(x => x.id === a.parent))))
    .map(a => ({ card: agentCard(a), children: kids(a.id, director) }));
  const byId = Object.fromEntries(d.agents.map(a => [a.id, a]));
  const directors = d.directors.map(dir => {
    const current = dir.assignments.map(id => byId[id]).find(a => a && !["done", "failed", "rejected", "cancelled"].includes(a.status));
    return {
      card: {
        key: dir.id, pick: { kind: "director", id: dir.id } as Pick, cls: statusClass(dir.status), who: dir.title,
        what: dir.role + " · " + dir.function, status: dir.status, now: current ? nowText(current) : dir.reason,
        chips: [<Badge key="s" label={dir.status} />, ...teamChip(dir.status, dir.team_status), ...countChips(dir.counts)],
        live: ["working", "running"].includes(dir.status),
      },
      children: kids(dir.id, dir.id),
    };
  });
  const sessionAgents = d.ceo.session_agents.map(e => ({
    card: {
      key: "sa:" + e.id, pick: { kind: "session", id: "sa:" + e.id } as Pick, cls: statusClass(e.status),
      who: e.description || "Session agent", what: "Session agent · " + (e.role || "unknown") + " · session " + e.session,
      status: e.status, now: e.live && e.status === "working" ? (e.live.open ? "in " : "last: ") + e.live.tool : e.reason,
      chips: [<Badge key="s" label={e.status} />], live: e.status === "working",
    },
    children: [],
  }));
  const ceo = d.ceo;
  const active = ceo.runs.filter(r => r.state === "active" || r.state === "paused");
  return {
    card: {
      key: "owner", pick: { kind: "owner" }, cls: "owner", who: "Owner", what: "board · approves outward actions",
      status: "owner", now: ceo.owner_actions.length ? "last action: " + ceo.owner_actions[ceo.owner_actions.length - 1].kind.replace(/_/g, " ") : "no owner action in these runs",
      chips: [], live: false,
    },
    children: [{
      card: {
        key: "ceo", pick: { kind: "ceo" }, cls: statusClass(ceo.status), who: ceo.name + " · " + ceo.title,
        what: "orchestrator · main Claude Code session", status: ceo.status,
        now: active.length ? active.length + " open run" + (active.length > 1 ? "s" : "") + " · " + ceo.reason : ceo.reason,
        chips: [<Badge key="s" label={ceo.status} />, ...teamChip(ceo.status, ceo.team_status)],
        live: ["working", "running"].includes(ceo.status),
      },
      children: [...directors, ...sessionAgents],
    }],
  };
}

// Tidy tree: each subtree is as wide as its children; a parent sits centred over them.
function layout(root: TreeNode) {
  const pos = new Map<string, { x: number; y: number }>();
  const width = (n: TreeNode): number =>
    Math.max(W, n.children.reduce((s, c, i) => s + width(c) + (i ? GX : 0), 0));
  const place = (n: TreeNode, x0: number, level: number) => {
    const w = width(n);
    pos.set(n.card.key, { x: x0 + (w - W) / 2, y: level * (H + GY) });
    const total = n.children.reduce((s, c, i) => s + width(c) + (i ? GX : 0), 0);
    let x = x0 + (w - total) / 2;
    for (const c of n.children) { place(c, x, level + 1); x += width(c) + GX; }
  };
  place(root, 0, 0);
  return pos;
}

function NodeCard({ card, current, onOpen }: { card: Card; current: boolean; onOpen: (p: Pick) => void }) {
  return <button type="button" className={"node " + card.cls} aria-current={current ? "true" : "false"}
    data-node={card.key} onClick={() => onOpen(card.pick)}
    aria-label={`${card.who}, ${card.what}${card.status !== "owner" ? ", status " + card.status : ""}. ${card.now}`}>
    <span className="who"><span className={"dot " + card.cls} aria-hidden="true" />{card.who}</span>
    <span className="what">{card.what}</span>
    <span className="now">{card.now}</span>
    {card.chips.length ? <span className="row">{card.chips}</span> : null}
  </button>;
}

type FlowData = { card: Card; current: boolean; onOpen: (p: Pick) => void };
function PersonNode({ data }: NodeProps<Node<FlowData>>) {
  return <>
    <Handle type="target" position={Position.Top} isConnectable={false} />
    <NodeCard card={data.card} current={data.current} onOpen={data.onOpen} />
    <Handle type="source" position={Position.Bottom} isConnectable={false} />
  </>;
}
const nodeTypes = { person: PersonNode };

// Return focus to a node's button. React Flow re-renders its nodes after the panel closes, which drops
// focus to the page; for a few frames, put it back on the node while nothing else holds it. A node
// that left the view hands focus to the scope selector.
function focusNode(key: string, frames = 10) {
  const lost = !document.activeElement || document.activeElement === document.body;
  if (lost) {
    const el = document.querySelector(`[data-node="${CSS.escape(key)}"]`) as HTMLElement | null;
    if (el) el.focus();
    else if (frames === 0) document.getElementById("org-scope")?.focus();
  }
  if (frames > 0) requestAnimationFrame(() => focusNode(key, frames - 1));
}

const sameCard = (p: Pick, key: string) =>
  p.kind === "owner" ? key === "owner" : p.kind === "ceo" ? key === "ceo" : p.id === key;

export default function Org() {
  const [scope, setScope] = useState("active");
  const [mode, setMode] = useState<"chart" | "list">("chart");
  const [pick, setPick] = useState<Pick | null>(null);
  const [tick, setTick] = useState(0);
  const runs = useRef(new Map<string, Run>());
  const flow = useRef<ReactFlowInstance<Node<FlowData>, Edge> | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const { data, error } = useData<OrgData>("/api/org?scope=" + encodeURIComponent(scope), tick);

  useEffect(() => { // redraw when a status is due to change, even if no record changed
    if (!data?.next_change) return;
    const ms = Math.max(1000, Date.parse(data.next_change) - Date.now() + 500);
    const t = setTimeout(() => setTick(x => x + 1), ms);
    return () => clearTimeout(t);
  }, [data?.next_change]);
  data?.ceo.runs.forEach(r => runs.current.set(r.id, r));

  const tree = useMemo(() => data ? buildTree(data) : null, [data]);
  const { nodes, edges } = useMemo(() => {
    if (!tree) return { nodes: [] as Node<FlowData>[], edges: [] as Edge[] };
    const pos = layout(tree);
    const nodes: Node<FlowData>[] = [], edges: Edge[] = [];
    const walk = (n: TreeNode) => {
      nodes.push({ id: n.card.key, type: "person", position: pos.get(n.card.key)!, draggable: false, selectable: false,
        data: { card: n.card, current: !!pick && sameCard(pick, n.card.key), onOpen: setPick } });
      n.children.forEach(c => {
        edges.push({ id: n.card.key + ">" + c.card.key, source: n.card.key, target: c.card.key, type: "smoothstep",
          animated: c.card.live, className: c.card.live ? "live" : undefined });
        walk(c);
      });
    };
    walk(tree);
    return { nodes, edges };
  }, [tree, pick]);

  // Keep the whole org in view when the chart's box changes size (window, detail panel) or the
  // number of people changes.
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    let t: number | undefined;
    const ro = new ResizeObserver(() => {
      clearTimeout(t);
      t = window.setTimeout(() => void flow.current?.fitView({ duration: 150 }), 120);
    });
    ro.observe(el);
    return () => { ro.disconnect(); clearTimeout(t); };
  }, [mode, !!data]);
  useEffect(() => { void flow.current?.fitView({ duration: 150 }); }, [nodes.length]);

  const close = () => {
    const key = pick ? (pick.kind === "owner" ? "owner" : pick.kind === "ceo" ? "ceo" : pick.id) : null;
    setPick(null);
    if (key) focusNode(key);
  };

  if (!data) return <div className="view-full">{error
    ? <div className="empty" role="alert">Could not load the org chart: {error}</div>
    : <div className="empty">Loading…</div>}</div>;

  const scopeOptions = [...runs.current.values()];
  return <div className="view-full">
    <div className="toolbar">
      <h2>Org chart</h2>
      {error ? <span className="small"><Badge label="stale" kind="warning" /> last good {when(data.generated).slice(11)}</span>
        : <span className="muted small">live · updated {when(data.generated).slice(11)}</span>}
      <span className="grow" />
      <label className="small muted" htmlFor="org-scope">Show</label>
      <select id="org-scope" className="input" value={scope} onChange={e => { setScope(e.target.value); setPick(null); }}>
        <option value="active">Open runs</option>
        <option value="all">All runs</option>
        {scopeOptions.map(r => <option key={r.id} value={r.id}>{r.title}</option>)}
      </select>
      <div className="seg" role="group" aria-label="Layout">
        <button type="button" aria-pressed={mode === "chart"} onClick={() => setMode("chart")}>Chart</button>
        <button type="button" aria-pressed={mode === "list"} onClick={() => setMode("list")}>List</button>
      </div>
    </div>
    <p className="note" style={{ marginTop: 0 }}>{data.basis}</p>
    <Stale error={error} />
    <details className="legend-box"><summary>What the statuses mean</summary>
      <ul className="list-plain small">{MEANING.map(([s, m]) => <li key={s}><Badge label={s} /> {m}</li>)}</ul>
    </details>
    <div className={"org-wrap" + (pick ? " with-drawer" : "")} style={{ marginTop: 10 }}>
      {mode === "chart"
        ? <div className="chart" role="region" aria-label="Org chart" ref={box}>
            <ReactFlow key={scope} onInit={i => { flow.current = i; }} nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView minZoom={0.25} maxZoom={1.5}
              nodesDraggable={false} nodesConnectable={false} nodesFocusable={false} edgesFocusable={false}
              elementsSelectable={false}>
              <Background gap={22} size={1} />
              <Controls showInteractive={false} />
            </ReactFlow>
          </div>
        : <div className="card pad" role="region" aria-label="Org list"><ListTree n={tree!} pick={pick} onOpen={setPick} /></div>}
      {pick ? <Drawer data={data} pick={pick} onPick={setPick} onClose={close} /> : null}
    </div>
  </div>;
}

function ListTree({ n, pick, onOpen }: { n: TreeNode; pick: Pick | null; onOpen: (p: Pick) => void }) {
  return <ul className="tree"><li>
    <NodeCard card={n.card} current={!!pick && sameCard(pick, n.card.key)} onOpen={onOpen} />
    {n.children.length ? n.children.map(c => <ListTree key={c.card.key} n={c} pick={pick} onOpen={onOpen} />) : null}
  </li></ul>;
}

function Drawer({ data, pick, onPick, onClose }: { data: OrgData; pick: Pick; onPick: (p: Pick) => void; onClose: () => void }) {
  const now = useNow();
  const head = useRef<HTMLHeadingElement>(null);
  const key = pick.kind === "owner" || pick.kind === "ceo" ? pick.kind : pick.id;
  const byId = Object.fromEntries(data.agents.map(a => [a.id, a]));
  const sa = pick.kind === "session" ? data.ceo.session_agents.find(e => "sa:" + e.id === pick.id) : undefined;
  const missing = (pick.kind === "agent" && !byId[pick.id]) || (pick.kind === "session" && !sa);
  // Focus the heading on open, and again when a live update removes what had focus inside.
  useEffect(() => { head.current?.focus(); }, [key, missing]);
  let title = "", body: ReactNode = null;
  if (pick.kind === "owner") {
    title = "Owner (board)";
    body = <>
      <p className="small">Sets goals and approves every outward action: pushes, merge requests, messages, hardware and external runs.
        Those approvals happen outside this page; the owner actions recorded in these runs are listed here.</p>
      <h3>Owner actions in these runs</h3>
      {data.ceo.owner_actions.length ? <ul className="list-plain small">{data.ceo.owner_actions.slice().reverse().map((o, i) =>
        <li key={i}><b>{o.kind.replace(/_/g, " ")}</b> · {ago(o.ts, now)} · <span className="mono">{o.task || o.run}</span></li>)}</ul>
        : <p className="muted small">None recorded.</p>}
    </>;
  } else if (pick.kind === "ceo") {
    const c = data.ceo;
    title = c.name + " · " + c.title;
    body = <>
      <Kv rows={[["Status", <><Badge label={c.status} /> <span className="small">{c.reason}</span></>],
        ["Team", <><Badge label={c.team_status} /> {countChipsInline(c.counts)}</>],
        ["Last action", c.last_activity ? ago(c.last_activity, now) + " (" + when(c.last_activity) + ")" : "–"]]} />
      <h3>Live Shiv sessions</h3>
      {c.sessions.length ? c.sessions.map(e => <ExecutorCard key={e.id} e={e} now={now} />)
        : <p className="muted small">No Shiv session active in the last {dur(data.session_window_seconds)}.</p>}
      <h3>Session agents ({c.session_agents.length})</h3>
      {c.session_agents.length ? <ul className="list-plain small">{c.session_agents.map(e => <li key={e.id}>
        <button type="button" className="linkish" onClick={() => onPick({ kind: "session", id: "sa:" + e.id })}>{e.description || e.id}</button>
        {" "}<Badge label={e.status} /> <span className="muted">{e.role} · session {e.session}</span></li>)}</ul>
        : <p className="muted small">No subagent of a live Shiv session outside the assignments.</p>}
      <h3>Runs in view</h3>
      {c.runs.length ? <ul className="list-plain small">{c.runs.map(r =>
        <li key={r.id}><Badge label={r.state} /> {r.title} · stage <b>{r.stage}</b> <span className="mono muted">{r.id}</span></li>)}</ul>
        : <p className="muted small">No runs in this view.</p>}
      <h3>Shiv's own assignments</h3>
      {c.assignments.length ? c.assignments.map(a => <AssignmentCard key={a.id} a={a} now={now} byId={byId} onPick={onPick} />)
        : <p className="muted small">None in this view.</p>}
      {data.unattributed.length ? <><h3>Gates not linked to an assignment</h3>
        <ul className="list-plain small">{data.unattributed.map(g =>
          <li key={(g.run || "") + g.stage}><b>{g.stage}</b> <Badge label={g.verdict} /> by {FUNCTION_NAME[g.by_role || ""] || g.by_role}
            {" "}<span className="mono muted">{g.run}</span></li>)}</ul></> : null}
    </>;
  } else if (pick.kind === "director") {
    const d = data.directors.find(x => x.id === pick.id)!;
    const mine = d.assignments.map(id => byId[id]).filter(Boolean);
    const team = data.agents.filter(a => a.director === d.id && a.depth >= 2);
    title = d.title;
    body = <>
      <Kv rows={[["Function", d.function + " (" + d.role + ")"], ["Reports to", "Shiv (CEO)"],
        ["Status", <><Badge label={d.status} /> <span className="small">{d.reason}</span></>],
        ["Team", <><Badge label={d.team_status} /> {countChipsInline(d.counts)}</>]]} />
      <h3>Assignments ({mine.length})</h3>
      {mine.length ? mine.map(a => <AssignmentCard key={a.id} a={a} now={now} byId={byId} onPick={onPick} />)
        : <p className="muted small">No assignment in this view.</p>}
      <h3>Managers and engineers ({team.length})</h3>
      {team.length ? <ul className="list-plain small">{team.map(a => <li key={a.id}>
        <button type="button" className="linkish" onClick={() => onPick({ kind: "agent", id: a.id })}>{a.title}</button>
        {" "}<Badge label={a.status} /> <span className="muted">{a.rank}</span></li>)}</ul>
        : <p className="muted small">Works alone in this view.</p>}
    </>;
  } else if (pick.kind === "session") {
    title = sa ? sa.description || "Session agent" : "No longer in this view";
    body = sa ? <>
      <Kv rows={[["Agent type", sa.role || "–"], ["Shiv session", <span className="mono">{sa.session}</span>],
        ["Reports to", "Shiv (CEO); not linked to an assignment"]]} />
      <ExecutorCard e={sa} now={now} />
    </> : <p className="small">This session agent is no longer active in a live Shiv session.</p>;
  } else if (byId[pick.id]) {
    const a = byId[pick.id];
    title = a.title;
    body = <AssignmentCard a={a} now={now} byId={byId} onPick={onPick} open />;
  } else { // its run left the view during a live update
    title = "No longer in this view";
    body = <p className="small">This assignment is not in the runs shown now. Choose “All runs” to see it again.</p>;
  }
  return <aside className="side-panel" aria-labelledby="drawer-title" onKeyDown={e => { if (e.key === "Escape") onClose(); }}>
    <div className="head">
      <h2 id="drawer-title" tabIndex={-1} ref={head}>{title}</h2>
      <button className="btn" type="button" style={{ marginLeft: "auto" }} onClick={onClose}>Close</button>
    </div>
    {body}
  </aside>;
}

const countChipsInline = (counts: Record<string, number>) => <span>{countChips(counts)}</span>;

function AssignmentCard({ a, now, byId, onPick, open }:
  { a: Assignment; now: number; byId: Record<string, Assignment>; onPick: (p: Pick) => void; open?: boolean }) {
  const boss = a.parent && byId[a.parent];
  const inner = <>
    <Kv rows={[
      ["Status", <><Badge label={a.status} /> <span className="small">{a.reason}</span></>],
      ["Task state", a.state],
      ["Run", <>{a.run_title} <Badge label={a.run_state} /> <span className="mono muted">{a.run}</span></>],
      ["Function", (FUNCTION_NAME[a.role] || a.role) + " · " + a.rank],
      ["Reports to", boss ? <button type="button" className="linkish" onClick={() => onPick({ kind: "agent", id: boss.id })}>{boss.title}</button>
        : a.director ? <button type="button" className="linkish" onClick={() => onPick({ kind: "director", id: a.director! })}>
          {a.director.replace("director:", "Director of ").replace(/of (\w)/, (_m, c: string) => "of " + c.toUpperCase())}</button> : "Shiv (CEO)"],
      ["Last activity", a.last_activity ? ago(a.last_activity, now) + " (" + when(a.last_activity) + ")" : "–"],
      ["Budget", `tokens ${fmt(a.budget.used_tokens)} used of ${fmt(a.budget.tokens)} · time limit ${dur(a.budget.seconds)}`],
      ["Scope", a.scope.length ? a.scope.map(s => <span key={s} className="chip">{s}</span>) : "–"],
      ["Depends on", a.depends_on.length ? a.depends_on.map(s => <span key={s} className="chip mono">{s}</span>) : "–"],
      ["Created", when(a.created) + " · updated " + when(a.updated)],
      ["Task id", <span className="mono">{a.id}</span>],
    ]} />
    <h3>Live work</h3>
    {a.executors.length ? a.executors.map(e => <ExecutorCard key={e.id} e={e} now={now} />)
      : <p className="muted small">Nothing has run for this assignment yet.</p>}
    <h3>Who signed off this work</h3>
    {a.signoffs.length ? <ul className="list-plain small">{a.signoffs.map((g, i) => <li key={g.stage + i}>
      <b>{g.stage}</b> <Badge label={g.verdict} /> by <b>{FUNCTION_NAME[g.by_role || ""] || g.by_role}</b>
      {g.by_task ? <> <span className="mono muted">{g.by_task}</span></> : null}
      {" "}· {g.source} · {ago(g.ts, now)}{g.candidate ? <> · <span className="mono">{short(g.candidate)}</span></> : null}
      {g.merge ? <> → merge <span className="mono">{short(g.merge)}</span></> : null}</li>)}</ul>
      : <p className="muted small">No gate names this assignment's work yet.</p>}
    {a.judged.length ? <><h3>Gates this assignment judged</h3>
      <ul className="list-plain small">{a.judged.map(g => <li key={g.stage}><b>{g.stage}</b> <Badge label={g.verdict} />
        {" "}· {g.source} · {ago(g.ts, now)}{g.candidate ? <> · <span className="mono">{short(g.candidate)}</span></> : null}</li>)}</ul></> : null}
  </>;
  if (open) return inner;
  return <details className="ex" open={["working", "running", "quiet", "overdue"].includes(a.status)}>
    <summary><Badge label={a.status} /> {a.title} <span className="muted">· {a.run_title}</span></summary>
    {inner}
  </details>;
}

function ExecutorCard({ e, now }: { e: Executor; now: number }) {
  const tokens = e.budget_tokens !== undefined ? e.budget_tokens : e.tokens; // Claude transcripts carry budget_tokens
  return <div className="ex">
    <div className="top-line"><Badge label={e.status} /><b>{e.kind}</b>{e.model ? <span className="small muted">{e.model.replace("claude-", "")}</span> : null}
      <span className="mono muted small">{e.id}</span></div>
    <div className="why">{e.reason}</div>
    {e.live ? <div className="why">{e.live.open ? "In " : "Last tool: "}<b>{e.live.tool}</b>{e.live.at ? " · " + ago(e.live.at, now) : ""}</div> : null}
    <div className="why">
      {e.started ? "started " + when(e.started) : ""}{e.ended ? " → " + when(e.ended) : ""}
      {e.duration_s != null ? " · " + dur(e.duration_s) : ""}{tokens != null ? " · " + fmt(tokens) + " tokens" : ""}
      {e.output_tokens != null ? " (" + fmt(e.output_tokens) + " out)" : ""}{e.tool_calls != null ? " · " + e.tool_calls + " tool calls" : ""}
      {e.limit_s != null ? " · limit " + dur(e.limit_s) : ""}
    </div>
  </div>;
}
