// Control: owner actions. Sign-in needs the code printed by the monitor; the anti-forgery value stays
// in memory (api.ts). Every action is recorded as "owner (monitor)" and in the audit log.
import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { authStore, HttpError, post } from "../api";
import { useData, useLive } from "../live";
import { Badge, Shell, short, Stale, Table, useToast, when } from "../ui";
import type { RunX } from "./Runs";

type State = {
  decisions: { run: string; stage: string; candidate: string; inputs: string[]; evidence: unknown }[];
  unlinked?: { run: string; task: string; role: string; agent_id: string; launched: string }[];
  processes: { pid: number; run?: string; cmd?: string[]; since?: string }[];
  drafts: { run: string; path: string }[];
  knowledge: Record<string, unknown>; walls: Record<string, unknown>; engines: Record<string, unknown>; roles: Record<string, unknown>;
  connectors?: { rows: ConnectorRow[]; reader: { generated_at: string | null; stale: boolean } };
};
type Args = Record<string, unknown>;

const vscodeLink = (path: string) => "vscode://file" + String(path).split("/").map(encodeURIComponent).join("/");

const useAuth = () => useSyncExternalStore(authStore.subscribe, authStore.get);

type ConnectorRow = {
  service: string; server: string | null; read_tools?: number; other_tools?: number; headless: string;
  account_match?: boolean | null; age_days?: number | null; agent_path: string; action_policy?: string;
  ready_for_agents: boolean;
};
const account = (m?: boolean | null) => m === true ? "verified" : m === false ? "mismatch" : "unknown";

export default function Control() {
  const auth = useAuth();
  const side = <div className="small muted" style={{ padding: "0 8px" }}>
    Actions are recorded as “owner (monitor)” and in the audit log. Limit: an agent running as the same OS user could in principle obtain these credentials.</div>;
  return <Shell title="Owner control" side={side}>{auth.csrf ? <Panel /> : <SignIn />}</Shell>;
}

function SignIn() {
  const auth = useAuth();
  const [code, setCode] = useState("");
  const [msg, setMsg] = useState("");
  const go = async () => {
    if (authStore.get().busy) return;
    authStore.set({ busy: true });
    setMsg("");
    try { authStore.set({ csrf: (await post<{ csrf: string }>("/api/control/signin", { code: code.trim() })).csrf }); }
    catch (err) { setMsg("Sign-in refused: " + (err as Error).message); }
    finally { authStore.set({ busy: false }); }
  };
  return <div className="card pad signin">
    <h2 style={{ margin: "0 0 4px", fontSize: 18 }}>Owner sign-in</h2>
    <div className="small muted">Enter the control code printed in the terminal that started the monitor. It is never in a URL or a file.</div>
    <label htmlFor="code" className="sr">Control code</label>
    <input id="code" autoComplete="off" spellCheck={false} placeholder="xxxxxx-xxxxxx-xxxxxx" aria-describedby="code-msg"
      value={code} onChange={e => setCode(e.target.value)} onKeyDown={e => { if (e.key === "Enter") void go(); }} />
    <button className="btn primary" type="button" disabled={auth.busy} onClick={() => void go()}>Sign in</button>
    <div id="code-msg" role="alert" className="small" style={{ color: "var(--critical-ink)", minHeight: 18, marginTop: 8 }}>{msg}</div>
  </div>;
}

function Panel() {
  const { version, report } = useLive();
  const auth = useAuth();
  const toast = useToast();
  const [tick, setTick] = useState(0);
  const [st, setSt] = useState<State | null>(null);
  const [stErr, setStErr] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const again = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const { data: runs, error } = useData<RunX[]>("/api/runs", tick);

  // One state request at a time; a change meanwhile queues one more. An answer for a session the
  // page dropped, or one that arrives during a sign-in or sign-out, changes nothing.
  const loadState = useCallback(async () => {
    const a = authStore.get();
    if (!a.csrf || a.busy) return;
    if (inflight.current) { again.current = true; return; }
    inflight.current = true;
    const mine = a.csrf;
    try {
      const next = await post<State>("/api/control/state", {});
      if (alive.current && authStore.get().csrf === mine) { setSt(next); setStErr(undefined); report(true); }
    } catch (err) {
      const now = authStore.get();
      if (!alive.current || now.csrf !== mine || now.busy) return;
      if ((err as HttpError).status === 400) { // only a refused session signs the page out
        toast("Signed out: " + (err as Error).message, true);
        authStore.set({ csrf: null });
        return;
      }
      setStErr((err as Error).message);
      report(false, (err as Error).message);
    } finally {
      inflight.current = false;
      if (again.current && alive.current) { again.current = false; void loadState(); }
    }
  }, [report, toast]);
  useEffect(() => { void loadState(); }, [version, tick, loadState, auth.busy]); // also once sign-in settles

  const act = async (action: string, args: Args, confirmText?: string) => {
    if (busy || !authStore.get().csrf) return;
    if (confirmText && !window.confirm(confirmText)) return;
    if (args.session === "__ask__") {
      const s = window.prompt(`Claude Code session id that launched agent ${args.agent_id} for task ${args.task}:`);
      if (!s || !s.trim()) return;
      args.session = s.trim();
    }
    if (args.reason === "__ask__") {
      const r = window.prompt(`Accept the changed outputs of stage ${args.stage} in run ${args.run} for candidate ${args.candidate}? Give the reason:`);
      if (!r) return;
      args.reason = r;
    }
    setBusy(true);
    const label = action.replace(/_/g, " ");
    try { await post("/api/control/act/" + action, args); toast(label + ": done"); }
    catch (err) { toast(label + " refused: " + (err as Error).message, true); }
    finally { setBusy(false); setTick(t => t + 1); }
  };
  const btn = (label: string, action: string, args: Args, confirmText?: string, cls?: string) =>
    <button key={label + action} className={"btn" + (cls ? " " + cls : "")} type="button" disabled={busy}
      onClick={() => void act(action, { ...args }, confirmText)}>{label}</button>;

  const signOut = async () => {
    if (authStore.get().busy) return;
    const mine = authStore.get().csrf; // the answer applies only to the session that asked
    authStore.set({ busy: true });
    try {
      try { await post("/api/control/signout", {}); }
      catch (err) { // 400: the session is already gone; anything else may have left it active
        if ((err as HttpError).status !== 400) { toast("Sign out failed (" + (err as Error).message + "); try again.", true); return; }
      }
      if (authStore.get().csrf === mine) authStore.set({ csrf: null });
    } finally { authStore.set({ busy: false }); }
  };

  if (!st || !runs) return (stErr || error) ? <div className="empty" role="alert">Could not load this view: {stErr || error}</div>
    : <div className="empty">Loading…</div>;
  return <>
    <Stale error={stErr || error} />
    <div className="head"><h2>Control</h2><Badge label="signed in" kind="good" />
      <button className="btn" type="button" style={{ marginLeft: "auto" }} onClick={() => void signOut()}>Sign out</button></div>
    <p className="note">Pushes, messages and live bench actions stay with you, outside this page.</p>
    <h3>Runs</h3>
    <Table label="Runs" empty="No runs yet." rows={runs} rowKey={x => x.run.id} cols={[
      { label: "Run", cell: x => <><div>{x.run.title}</div><div className="mono muted">{x.run.id}</div></> },
      { label: "State", cell: x => <Badge label={x.run.state} /> },
      { label: "Stage", cell: x => x.run.stage },
      { label: "Actions", cell: x => {
        const r = x.run, id = r.id, out: ReactNode[] = [];
        if (r.state === "active") out.push(btn("Pause", "pause", { run: id }));
        if (r.state === "paused") out.push(btn("Resume", "resume", { run: id }));
        if (["active", "paused"].includes(r.state)) {
          out.push(btn("Cancel", "cancel", { run: id }, `Cancel run ${id} and stop its processes?`, "danger"));
          out.push(btn("Close", "close", { run: id }, `Close run ${id}?`));
        }
        out.push(btn("Open in VS Code", "open_vscode", { run: id }));
        const test = x.gates.test;
        const ad = x.events.find(e => e.kind === "adapter_bound")?.data as { base_sha?: string } | undefined;
        if (r.stage === "evaluate" && test && test.verdict === "pass")
          out.push(btn("Integrate " + short(test.candidate), "integrate", { run: id, candidate: test.candidate, base: ad?.base_sha || "" },
            `Integrate candidate ${test.candidate} into run ${id}? This records your decision; merging stays your git action.`, "primary"));
        x.tasks.filter(t => !["done", "failed", "cancelled", "rejected"].includes(t.state))
          .forEach(t => out.push(btn("Cancel task " + t.id, "cancel_task", { task: t.id }, `Cancel task ${t.id}?`, "danger")));
        return out;
      } },
    ]} />
    <h3>Waiting for you</h3>
    <Table label="Waiting for you" empty="Nothing is waiting for you." rows={st.decisions} rowKey={d => d.run + d.stage + d.candidate} cols={[
      { label: "Run", cell: d => <span className="mono">{d.run}</span> },
      { label: "Stage", cell: d => d.stage },
      { label: "Candidate", cell: d => <span className="mono">{short(d.candidate)}</span> },
      { label: "Changed inputs", cell: d => d.inputs.map(i => <span key={i} className="chip">{i}</span>) },
      { label: "Decision", cell: d => btn("Accept changes", "replay_accept",
        { run: d.run, stage: d.stage, candidate: d.candidate, inputs: d.inputs, evidence: d.evidence, reason: "__ask__" }) },
    ]} />
    <h3>Launches without a session</h3>
    <p className="note">Recorded before launches stored their session, so their agents are not linked. Record the session only if you know which Claude Code session launched the agent; the transcript record must exist.</p>
    <Table label="Launches without a session" empty="Every launch has its session." rows={st.unlinked || []} rowKey={u => u.task + u.agent_id} cols={[
      { label: "Run", cell: u => <span className="mono">{u.run}</span> },
      { label: "Task", cell: u => <><div>{u.role}</div><div className="mono muted">{u.task}</div></> },
      { label: "Agent id", cell: u => <span className="mono">{u.agent_id}</span> },
      { label: "Launched", cell: u => <span className="small">{when(u.launched)}</span> },
      { label: "Action", cell: u => btn("Record session", "attach_session", { task: u.task, agent_id: u.agent_id, session: "__ask__" }) },
    ]} />
    <h3>Live runner processes</h3>
    <Table label="Live runner processes" empty="No runner processes are running." rows={st.processes} rowKey={p => String(p.pid)} cols={[
      { label: "PID", num: true, cell: p => String(p.pid) },
      { label: "Run", cell: p => <span className="mono">{p.run || ""}</span> },
      { label: "Command", cell: p => <span className="mono">{(p.cmd || []).join(" ")}</span> },
      { label: "Since", cell: p => <span className="small">{p.since || ""}</span> },
      { label: "Action", cell: p => btn("Stop", "stop", { pid: p.pid }, `Stop process ${p.pid}?`, "danger") },
    ]} />
    <h3>Live-run drafts (you run these)</h3>
    <Table label="Live-run drafts" empty="No drafts." rows={st.drafts} rowKey={d => d.path} cols={[
      { label: "Run", cell: d => <span className="mono">{d.run}</span> },
      { label: "Draft", cell: d => <a href={vscodeLink(d.path)} className="mono">{d.path}</a> },
    ]} />
    <h3>Connectors</h3>
    <p className="muted">Reviewed reads are pre-approved (managed ask and deny rules still apply). Writes, {st.connectors?.rows.find(r => r.action_policy)?.action_policy ?? "–"}. "Ready for agents" is routing guidance.
      Evidence reader {st.connectors?.reader.generated_at ? "generated " + when(st.connectors.reader.generated_at) : "not generated"}
      {st.connectors?.reader.stale ? " (stale: run probe, agent check and install-reader)" : ""}.</p>
    <Table label="Connectors" empty="No connectors listed." rows={st.connectors?.rows ?? []}
      rowKey={r => r.service + (r.server ?? "")} cols={[
      { label: "Service", cell: r => r.service },
      { label: "Connector", cell: r => <span className="mono">{r.server ?? "–"}</span> },
      { label: "Reads", cell: r => r.read_tools ?? "–" },
      { label: "Other tools (ask)", cell: r => r.other_tools ?? "–" },
      { label: "Headless check", cell: r => r.headless + (r.age_days != null ? ` (${r.age_days} d)` : "") },
      { label: "Account", cell: r => r.server ? account(r.account_match) : "–" },
      { label: "Agent path", cell: r => r.agent_path },
      { label: "Ready for agents", cell: r => <Badge label={r.ready_for_agents ? "ready" : "not ready"}
        kind={r.ready_for_agents ? "good" : "warning"} /> },
    ]} />
    <h3>System</h3>
    <div className="grid2"><KvCard title="Knowledge pack" obj={st.knowledge} /><KvCard title="Walls" obj={st.walls} />
      <KvCard title="Engines" obj={st.engines} /><KvCard title="Roles" obj={st.roles} /></div>
  </>;
}

function KvCard({ title, obj }: { title: string; obj: Record<string, unknown> }) {
  const entries = Object.entries(obj || {});
  const show = (v: unknown): ReactNode => v !== null && typeof v === "object"
    ? Object.entries(v as Record<string, unknown>).filter(([, x]) => x != null)
      .map(([a, b]) => <span key={a} className="chip">{`${a}: ${typeof b === "object" ? JSON.stringify(b) : String(b)}`}</span>)
    : typeof v === "boolean" ? (v ? <Badge label="yes" kind="good" /> : <Badge label="no" kind="neutral" />) : String(v);
  return <div className="card pad"><div style={{ fontWeight: 600, marginBottom: 8 }}>{title}</div>
    {entries.length ? <dl className="kv">{entries.map(([k, v]) => [<dt key={k + ":k"}>{k}</dt>, <dd key={k + ":v"}>{show(v)}</dd>])}</dl>
      : <div className="muted small">none</div>}</div>;
}
