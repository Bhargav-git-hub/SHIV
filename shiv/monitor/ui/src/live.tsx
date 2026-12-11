// Live updates. The server's /api/stream sends "change" whenever anything the views read has
// changed; views fetch only then. If the stream fails, views poll every 5 s instead.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { getJSON, TOKEN } from "./api";

type Health = { ok: boolean | null; why: string; at: Date | null };
type Live = { version: number; streaming: boolean; health: Health; report: (ok: boolean, why?: string) => void };

const LiveContext = createContext<Live>({
  version: 0, streaming: false, health: { ok: null, why: "", at: null }, report: () => {},
});

export function LiveProvider({ children }: { children: ReactNode }) {
  const [version, setVersion] = useState(0);
  const [streaming, setStreaming] = useState(false);
  const [health, setHealth] = useState<Health>({ ok: null, why: "", at: null });
  const bump = useCallback(() => setVersion(v => v + 1), []);

  useEffect(() => {
    const es = new EventSource("/api/stream?t=" + encodeURIComponent(TOKEN));
    es.onopen = () => { setStreaming(true); bump(); }; // resync on every (re)connect
    es.addEventListener("change", bump);
    es.onerror = () => setStreaming(false); // the browser retries; polling covers the gap
    return () => es.close();
  }, [bump]);

  useEffect(() => {
    if (streaming) return;
    const t = setInterval(() => { if (!document.hidden) bump(); }, 5000);
    return () => clearInterval(t);
  }, [streaming, bump]);

  useEffect(() => {
    const onShow = () => { if (!document.hidden) bump(); };
    document.addEventListener("visibilitychange", onShow);
    return () => document.removeEventListener("visibilitychange", onShow);
  }, [bump]);

  const report = useCallback((ok: boolean, why = "") => setHealth({ ok, why, at: new Date() }), []);
  return <LiveContext.Provider value={{ version, streaming, health, report }}>{children}</LiveContext.Provider>;
}

export const useLive = () => useContext(LiveContext);

// Data for one view: refetched on every change signal and when `tick` moves. One request in flight;
// a change that arrives meanwhile queues one more fetch. A request belongs to one generation (path
// and mount); an answer from an older one changes nothing, not even the header's health. When a
// fetch fails, the last good data stays on screen with the error, and the fetch is retried with
// backoff even while the stream is up.
export function useData<T>(path: string | null, tick = 0): { data?: T; error?: string } {
  const { version, report } = useLive();
  const [state, setState] = useState<{ path: string | null; data?: T; error?: string }>({ path });
  const [retry, setRetry] = useState(0);
  const gen = useRef(0);
  const inflight = useRef(false);
  const again = useRef(false);
  const failures = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  const pathRef = useRef(path);
  pathRef.current = path;

  const run = useCallback(async () => {
    const p = pathRef.current;
    if (!p) return;
    if (inflight.current) { again.current = true; return; }
    const my = gen.current;
    inflight.current = true;
    try {
      const data = await getJSON<T>(p);
      if (my !== gen.current) return;
      failures.current = 0;
      setState({ path: p, data });
      report(true);
    } catch (err) {
      if (my !== gen.current) return;
      const why = (err as Error).message;
      setState(s => ({ path: p, data: s.path === p ? s.data : undefined, error: why }));
      report(false, why);
      failures.current += 1;
      clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setRetry(r => r + 1), Math.min(30000, 2000 * 2 ** (failures.current - 1)));
    } finally {
      if (my === gen.current) { // a newer generation owns the flags
        inflight.current = false;
        if (again.current) { again.current = false; void run(); }
      }
    }
  }, [report]);

  useEffect(() => { // a new path or mount: start a new generation
    gen.current += 1;
    inflight.current = false;
    again.current = false;
    failures.current = 0;
    setState({ path });
    void run();
    return () => { gen.current += 1; clearTimeout(timer.current); };
  }, [path, run]);

  useEffect(() => { void run(); }, [version, tick, retry, run]);

  return state.path === path ? state : {};
}

// Re-render every `ms` so "3m ago" labels stay true.
export function useNow(ms = 15000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(t); }, [ms]);
  return now;
}
