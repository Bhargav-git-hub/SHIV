// Requests to the monitor server. The access token comes from the page URL and goes in a header;
// the control session's anti-forgery value lives only in this module's memory (authStore).

export const TOKEN = new URLSearchParams(location.search).get("t") || "";

export class HttpError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

// Every request ends: a stalled one is aborted after 15 s.
async function request(path: string, init: RequestInit): Promise<{ ok: boolean; status: number; text: string }> {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 15000);
  try {
    const r = await fetch(path, { cache: "no-store", signal: ctl.signal, ...init });
    return { ok: r.ok, status: r.status, text: await r.text() };
  } catch (err) {
    throw new HttpError((err as Error).name === "AbortError" ? "timed out after 15 s" : "network error", 0);
  } finally {
    clearTimeout(timer);
  }
}

export async function getJSON<T>(path: string): Promise<T> {
  const r = await request(path, { headers: { "X-Shiv-Token": TOKEN } });
  if (!r.ok) throw new HttpError(r.status + " " + r.text.slice(0, 80), r.status);
  return JSON.parse(r.text) as T;
}

// Control sign-in state, shared by every view and kept across tab changes. `busy`: one sign-in or
// sign-out at a time for the whole page.
type Auth = { csrf: string | null; busy: boolean };
let auth: Auth = { csrf: null, busy: false };
const subscribers = new Set<() => void>();
export const authStore = {
  get: () => auth,
  set(patch: Partial<Auth>) { auth = { ...auth, ...patch }; subscribers.forEach(f => f()); },
  subscribe(f: () => void) { subscribers.add(f); return () => { subscribers.delete(f); }; },
};

export async function post<T = Record<string, unknown>>(path: string, body: unknown): Promise<T> {
  const r = await request(path, {
    method: "POST", credentials: "same-origin", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Shiv-Token": TOKEN, "X-Shiv-CSRF": auth.csrf || "" },
  });
  let j: Record<string, unknown> = {};
  try { j = JSON.parse(r.text); } catch { /* not JSON */ }
  if (!r.ok) throw new HttpError(String(j.error || r.status), r.status);
  return j as T;
}
