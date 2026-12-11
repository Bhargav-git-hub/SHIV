// The monitor shell: header, keyboard tabs, live state and theme. Each view mounts fresh when chosen.
import { useEffect, useRef, useState } from "react";
import { useLive } from "./live";
import Roster from "./views/Roster";
import Control from "./views/Control";
import Evals from "./views/Evals";
import Org from "./views/Org";
import Runs from "./views/Runs";

const VIEWS = [["org", "Org"], ["agents", "Agents"], ["runs", "Runs"], ["evals", "Evals"], ["control", "Control"]] as const;
type View = typeof VIEWS[number][0];
const THEMES = ["system", "light", "dark"] as const;
type Theme = typeof THEMES[number];

function initialView(): View {
  const h = location.hash.slice(1);
  return (VIEWS.some(([v]) => v === h) ? h : "org") as View;
}
function initialTheme(): Theme {
  try { const t = localStorage.getItem("shiv-theme"); return (THEMES as readonly string[]).includes(t || "") ? t as Theme : "system"; }
  catch { return "system"; }
}

export default function App() {
  const [view, setView] = useState<View>(initialView);
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const { health, streaming } = useLive();

  useEffect(() => {
    if (theme === "system") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("shiv-theme", theme); } catch { /* private mode */ }
  }, [theme]);

  const go = (v: View, focus = false) => {
    setView(v);
    history.replaceState(null, "", location.search + "#" + v);
    if (focus) tabs.current[VIEWS.findIndex(([x]) => x === v)]?.focus();
  };
  const onKey = (e: React.KeyboardEvent, i: number) => {
    const j = ({ ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: VIEWS.length - 1 } as Record<string, number>)[e.key];
    if (j == null) return;
    e.preventDefault();
    go(VIEWS[(j + VIEWS.length) % VIEWS.length][0], true);
  };
  const state = health.ok === null ? "connecting…" : health.ok ? "live" : "unreachable";
  const detail = health.at ? " · " + (health.ok ? health.at.toLocaleTimeString() + (streaming ? "" : " (polling)") : health.why) : "";

  return <>
    <header className="top">
      <div className="brand"><span className="logo" aria-hidden="true" /><h1>OpenShiv</h1><span className="sub">monitor</span></div>
      <div role="tablist" aria-label="Views">
        {VIEWS.map(([v, label], i) => <button key={v} role="tab" id={"tab-" + v} aria-controls="view" type="button"
          aria-selected={view === v} tabIndex={view === v ? 0 : -1} ref={el => { tabs.current[i] = el; }}
          onClick={() => go(v)} onKeyDown={e => onKey(e, i)}>{label}</button>)}
      </div>
      <div className="right">
        <span className={"live" + (health.ok === false ? " down" : "")}>
          <span className="pulse" aria-hidden="true" /><span role="status">{state}</span><span>{detail}</span></span>
        <button className="icon-btn" type="button"
          onClick={() => setTheme(x => THEMES[(THEMES.indexOf(x) + 1) % THEMES.length])}>Theme: {theme}</button>
      </div>
    </header>
    <main id="view" role="tabpanel" aria-labelledby={"tab-" + view}>
      {view === "org" ? <Org key="org" /> : view === "agents" ? <Roster key="agents" /> : view === "runs" ? <Runs key="runs" />
        : view === "evals" ? <Evals key="evals" /> : <Control key="control" />}
    </main>
  </>;
}
