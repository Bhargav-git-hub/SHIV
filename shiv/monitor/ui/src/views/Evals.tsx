// Evals: role scores per run and validator trials.
import { useData } from "../live";
import { Badge, fmt, pct, Shell, Stale, sumKnown, Table, Tile, usd, when } from "../ui";

type Trial = {
  ts: string; case_id: string; set_name: string; subject?: string; validity?: string;
  metrics: { valid_answer?: boolean; planted?: number; found?: number; missed_ids?: string[]; false_alarms?: string[]; verdict_correct?: boolean | null };
  provenance?: { engine_run?: { engine?: string; cost_usd?: number | null } } | null;
};
type Role = {
  run: string; title: string; accepted: boolean;
  tester: { caught?: number; of?: number; catch_rate?: number | null };
  coder: { first_suite: string; test_attempts: number; reworks: number };
  run_cost: { budget_tokens: number | null };
};

export default function Evals() {
  const { data: e, error } = useData<{ roles: Role[]; trials: Trial[] }>("/api/evals");
  const side = <div className="small muted" style={{ padding: "0 8px" }}>
    Role scores come from run records. Validator trials score an agent on cases with planted problems and on pass controls.</div>;
  if (!e) return error ? <div className="empty" role="alert">Could not load this view: {error}</div> : <div className="empty">Loading…</div>;
  const trials = e.trials.slice().reverse();
  const valid = trials.filter(t => t.validity === "valid");
  const right = valid.filter(t => t.metrics.verdict_correct).length;
  const alarms = valid.reduce((a, t) => a + (t.metrics.false_alarms || []).length, 0);
  const engineOf = (t: Trial) => t.provenance?.engine_run || {};
  const cost = sumKnown(trials.map(t => engineOf(t).cost_usd));
  const answered = (t: Trial) => t.metrics.valid_answer !== false;
  return <Shell title="Evals" side={side}>
    <Stale error={error} />
    <div className="head"><h2>Evals</h2></div>
    <p className="note">Each trial is scored once; results compare only within one case revision.</p>
    <div className="tiles">
      <Tile k="Validator trials" v={String(trials.length)} hint={`${valid.length} valid`} />
      <Tile k="Verdicts right" v={valid.length ? pct(right / valid.length) : "–"} hint={`${right} of ${valid.length} valid trials`} />
      <Tile k="False alarms" v={valid.length ? String(alarms) : "–"} hint="true claims marked unsupported" />
      <Tile k="Engine cost" v={usd(cost)} hint="trials with a recorded cost" />
    </div>
    <h3>Role scores per run</h3>
    <Table label="Role scores per run" empty="No runs scored yet." rows={e.roles} rowKey={r => r.run} cols={[
      { label: "Run", cell: r => <><div>{r.title}</div><div className="mono muted">{r.run}</div></> },
      { label: "Accepted", cell: r => r.accepted ? <Badge label="yes" kind="good" /> : <Badge label="no" kind="neutral" /> },
      { label: "Tester caught", num: true, cell: r => `${r.tester.caught ?? "–"} / ${r.tester.of ?? "–"} (${pct(r.tester.catch_rate)})` },
      { label: "First suite", cell: r => <Badge label={r.coder.first_suite} kind={r.coder.first_suite === "pass" ? "good" : r.coder.first_suite === "fail" ? "critical" : "neutral"} /> },
      { label: "Test runs", num: true, cell: r => String(r.coder.test_attempts) },
      { label: "Reworks", num: true, cell: r => String(r.coder.reworks) },
      { label: "Run cost (tok)", num: true, cell: r => fmt(r.run_cost.budget_tokens) },
    ]} />
    <h3>Validator trials (newest first)</h3>
    <Table label="Validator trials" empty="No trials yet." rows={trials} rowKey={(t, i) => t.ts + t.case_id + i} cols={[
      { label: "When", cell: t => <span className="small">{when(t.ts)}</span> },
      { label: "Case", cell: t => <><div className="mono">{t.case_id}</div><div className="small muted">{t.set_name}</div></> },
      { label: "Agent", cell: t => <><div className="small">{t.subject || ""}</div><div className="small muted">{engineOf(t).engine ? engineOf(t).engine + " engine" : "subagent"}</div></> },
      { label: "Validity", cell: t => <Badge label={t.validity || "–"} /> },
      { label: "Found", num: true, cell: t => !answered(t) ? "–" : t.metrics.planted ? `${t.metrics.found} / ${t.metrics.planted}` : "control" },
      { label: "Missed", cell: t => <span className="mono">{!answered(t) ? "–" : (t.metrics.missed_ids || []).join(", ") || "none"}</span> },
      { label: "False alarms", cell: t => <span className="mono">{!answered(t) ? "–" : (t.metrics.false_alarms || []).join(", ") || "none"}</span> },
      { label: "Verdict", cell: t => t.metrics.verdict_correct == null ? <Badge label="no credit" kind="warning" />
        : t.metrics.verdict_correct ? <Badge label="right" kind="good" /> : <Badge label="wrong" kind="critical" /> },
      { label: "Cost", num: true, cell: t => usd(engineOf(t).cost_usd) },
    ]} />
  </Shell>;
}
