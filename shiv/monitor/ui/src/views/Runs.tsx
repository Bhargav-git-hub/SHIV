// Runs: stages, budget, the run's org table, gates and events.
import { useState } from "react";
import { useData } from "../live";
import { Badge, Disclosure, dur, fmt, Item, Meter, Shell, short, Stale, Table, Tile, when } from "../ui";

export type Task = {
  id: string; parent: string | null; role: string; title: string; state: string; depth: number;
  scope: string[]; budget_tokens: number | null;
};
export type GateRow = { stage: string; verdict: string; actor_task: string; actor_role: string; candidate: string | null; source: string; evidence: string };
export type Ev = { seq: number; ts: string; kind: string; actor: string | null; data: Record<string, unknown> };
export type RunX = {
  run: { id: string; title: string; state: string; stage: string };
  tasks: Task[]; gates: Record<string, GateRow>; events: Ev[];
  budget: {
    limits: { tokens: number | null; seconds: number | null }; observed: { budget_tokens: number; seconds: number };
    observed_complete: boolean; unlinked_launches: number; reserved_tokens: number; over: string[];
    per_task: Record<string, { budget_tokens: number; agents: number; unlinked_launches?: number }>;
  };
};
const STAGES = ["plan", "build", "test", "validate", "evaluate", "integrate"];

function orgOrder(tasks: Task[]): [Task, number][] {
  const ceo = tasks.find(t => t.role === "orchestrator");
  const kids: Record<string, Task[]> = {};
  const out: [Task, number][] = [];
  tasks.forEach(t => { if (t !== ceo) (kids[t.parent || (ceo ? ceo.id : "_")] ||= []).push(t); });
  const walk = (id: string, lvl: number) => (kids[id] || []).forEach(t => { out.push([t, lvl]); walk(t.id, lvl + 1); });
  if (ceo) { out.push([ceo, 0]); walk(ceo.id, 1); } else walk("_", 0);
  return out;
}

function Evidence({ e }: { e: string }) {
  let text = e;
  try { text = JSON.stringify(JSON.parse(e), null, 1); } catch { /* plain text evidence */ }
  return <Disclosure label="Evidence"><pre>{text || ""}</pre></Disclosure>;
}

export default function Runs() {
  const { data: runs, error } = useData<RunX[]>("/api/runs");
  const [sel, setSel] = useState<string | null>(null);
  if (!runs) return error ? <div className="empty" role="alert">Could not load this view: {error}</div> : <div className="empty">Loading…</div>;
  const x = runs.find(r => r.run.id === sel) || runs[0];
  const side = runs.length ? runs.map(r => <Item key={r.run.id} label={r.run.title} current={r.run.id === x?.run.id}
    onClick={() => setSel(r.run.id)} meta={[<Badge label={r.run.state} />, r.run.stage]} />) : <div className="empty small">Nothing yet.</div>;
  if (!x) return <Shell title="Runs (newest first)" side={side}><div className="empty">No runs yet.</div></Shell>;
  const b = x.budget, cur = STAGES.indexOf(x.run.stage);
  const order = (k: string) => { const i = STAGES.indexOf(k); return i < 0 ? 99 : i; };
  const gateRows = Object.entries(x.gates).sort((p, q) => order(p[0]) - order(q[0]) || p[0].localeCompare(q[0]));
  const adapter = x.events.find(e => e.kind === "adapter_bound")?.data as { name?: string; base_sha?: string } | undefined;
  const partial = b.observed_complete === false;
  const lower = partial ? `lower bound: ${b.unlinked_launches} launch${b.unlinked_launches > 1 ? "es" : ""} without a record` : null;
  const events = x.events.slice(-80).reverse();
  return <Shell title="Runs (newest first)" side={side}>
    <Stale error={error} />
    <div className="head"><h2>{x.run.title}</h2><Badge label={x.run.state} /><span className="mono muted">{x.run.id}</span></div>
    <p className="note">{adapter ? `Project adapter ${adapter.name} · base ${short(adapter.base_sha)}` : "No project adapter: a framework run."}</p>
    <ol className="steps" aria-label="Stages" style={{ listStyle: "none", padding: 0 }}>{STAGES.map((s, i) => {
      const gate = x.gates[s];
      return <li key={s} className={"step" + (i < cur ? " done" : "") + (i === cur ? " cur" : "")} aria-current={i === cur ? "step" : undefined}>
        <div className="n">Stage {i + 1}</div><div className="s">{s}</div>
        <div className="g">{gate ? <Badge label={gate.verdict} /> : <span className="muted small">{i === cur ? "current" : ""}</span>}</div>
      </li>;
    })}</ol>
    <div className="tiles" style={{ marginTop: 14 }}>
      <Tile k="Tokens used" v={`${fmt(b.observed.budget_tokens)} / ${fmt(b.limits.tokens)}`} hint={lower || "budgeted; cache reads excluded"}>
        <Meter label="Tokens used" used={b.observed.budget_tokens} limit={b.limits.tokens} /></Tile>
      <Tile k="Time used" v={`${dur(b.observed.seconds)} / ${dur(b.limits.seconds)}`} hint={lower || "observed"}>
        <Meter label="Time used" used={b.observed.seconds} limit={b.limits.seconds} /></Tile>
      <Tile k="Reserved by tasks" v={fmt(b.reserved_tokens)} hint="at admission" />
      <Tile k="Budget" v={b.over.length ? "over" : partial ? "within so far" : "within"}
        hint={b.over.length ? b.over.join(", ") : partial ? "launches without a record are not counted" : "no limit passed"} />
    </div>
    <h3>Org</h3>
    <Table label="Org" empty="No tasks admitted." rows={orgOrder(x.tasks)} rowKey={([t]) => t.id} cols={[
      { label: "Rank · function", cell: ([t, lvl]) => <span className="mono" style={{ paddingLeft: lvl * 16 }}>
        {`${["CEO", "Director", "Manager", "Engineer"][t.depth] || "?"} · ${t.role === "orchestrator" ? "shiv" : t.role}`}</span> },
      { label: "Task", cell: ([t]) => <><div>{t.title}</div><div className="mono muted">{t.id}</div></> },
      { label: "State", cell: ([t]) => <Badge label={t.state} /> },
      { label: "Scope", cell: ([t]) => (t.scope || []).map(p => <span key={p} className="chip">{p}</span>) },
      { label: "Budget tok", num: true, cell: ([t]) => fmt(t.budget_tokens) },
      { label: "Used tok", num: true, cell: ([t]) => fmt(b.per_task[t.id]?.budget_tokens) },
      { label: "Agents", num: true, cell: ([t]) => { const u = b.per_task[t.id]; return u ? String(u.agents) + (u.unlinked_launches ? ` (+${u.unlinked_launches} no record)` : "") : "–"; } },
    ]} />
    <h3>Gates</h3>
    <Table label="Gates" empty="No gates recorded." rows={gateRows} rowKey={([k]) => k} cols={[
      { label: "Gate", cell: ([k]) => <span className="mono">{k}</span> },
      { label: "Verdict", cell: ([, g]) => <Badge label={g.verdict} /> },
      { label: "Judged by", cell: ([, g]) => <><div>{`${g.actor_role} · ${g.source}`}</div><div className="mono muted">{g.actor_task || ""}</div></> },
      { label: "Candidate", cell: ([, g]) => <span className="mono">{short(g.candidate)}</span> },
      { label: "Evidence", cell: ([, g]) => <Evidence e={g.evidence} /> },
    ]} />
    <h3>Events</h3>
    <Disclosure label={`Show the latest ${Math.min(80, x.events.length)} of ${x.events.length} events`}>
      <Table label="Events" rows={events} rowKey={e => String(e.seq)} cols={[
        { label: "#", num: true, cell: e => String(e.seq) },
        { label: "Time", cell: e => when(e.ts).slice(11) },
        { label: "Kind", cell: e => <span className="mono">{e.kind}</span> },
        { label: "By", cell: e => <span className="small">{e.actor || ""}</span> },
        { label: "Data", cell: e => <Disclosure label="data"><pre>{JSON.stringify(e.data, null, 1)}</pre></Disclosure> },
      ]} />
    </Disclosure>
  </Shell>;
}
