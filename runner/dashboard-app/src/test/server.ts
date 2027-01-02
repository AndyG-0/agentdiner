// A stand-in for the server: answers by "METHOD /path", and remembers what was asked.
import {vi} from "vitest";
import type {Schemas} from "../api/client";

export type Asked = {method: string; path: string; query: Record<string, string>; body: unknown; token: string | null};
type Reply = {status?: number; data: unknown} | "down";
type Routes = Record<string, unknown | ((asked: Asked) => Reply)>;

export const fail = (status: number, message: string): (() => Reply) =>
  () => ({status, data: {error: {code: "failed", message}}});
export const down = (): Reply => "down";

export function serve(routes: Routes) {
  const asked: Asked[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const at = new URL(url, "http://queue.test");
    const headers = init.headers as Record<string, string>;
    const one: Asked = {method: init.method ?? "GET", path: at.pathname.replace("/api/v1", ""),
      query: Object.fromEntries(at.searchParams), body: init.body ? JSON.parse(String(init.body)) : undefined,
      token: headers.Authorization ?? null};
    asked.push(one);
    const route = routes[`${one.method} ${one.path}`];
    const reply: Reply = route === undefined ? fail(404, `No ${one.method} ${one.path}`)()
      : typeof route === "function" ? (route as (a: Asked) => Reply)(one) : {data: route};
    if (reply === "down") throw new TypeError("Failed to fetch");
    return new Response(JSON.stringify(reply.data), {status: reply.status ?? 200});
  });
  return {asked, routes, posts: () => asked.filter((a) => a.method !== "GET")};
}

const AT = "2026-01-05T10:00:00+00:00";

export const cli = (some: Partial<Schemas["Cli"]> = {}): Schemas["Cli"] => ({
  name: "claude", label: "Claude", tested: true, state: "ready", until: "", reason: "", switched: false, work: null, note: "", auth: "subscription", model: "opus", version: "2.1.348",
  cap: null, spent: null, limits: null, refresh: "call", usage_check: null, burn: null, can_burn: false, cannot_burn: "", resumed: false, tests: [], ...some,
});

export const status = (some: Partial<Schemas["Status"]> = {}): Schemas["Status"] => ({
  now: new Date().toISOString(), build: "one", at: AT, synced_at: AT, mode: "idle", task: null, crashed: false, paused: null,
  stopped: false, local_pause: false, cooldown: null, window: {closed: null, opens: null}, burn: null, can_burn: false, store: "local", store_problem: null, queue: [],
  queue_at: AT, tasks: {needs: [], unread: [], proposals: 0}, blocked: [], prs: [], recent: [], limits: null, clis: [cli()], runners: [], runner_order_set: false, usage_check: null,
  version: {sha: "abcdef1234", at: AT, subject: "Newest commit", waiting: null, last_pull: AT, source: "https://github.com/someone/agentdiner", stop_requested: false},
  ...some,
});

export const metrics = (some: Partial<Schemas["Metrics"]> = {}): Schemas["Metrics"] => ({
  days: 30, start: "2026-01-01T07:00:00Z", since: "2025-12-01T10:00:00Z", timezone: "America/Hermosillo", week_hours: 48,
  totals: {tasks: 12, prs: 7, runs: 20, minutes: 300, cost: 41.5}, before: {tasks: 9, prs: 7, runs: 11, minutes: 330, cost: null},
  problems: {tasks: 12, stopped: 3, before: {tasks: 9, stopped: 1}, minutes: 80, cost: 9.5, causes: [
    {cause: "tests", tasks: 2, before: 0, minutes: 60, cost: 8, last: {at: "2026-01-05T06:00:00Z", label: "#5 Fix the login", url: "#/task/5"}},
    {cause: "question", tasks: 1, before: null, minutes: 20, cost: null, last: {at: "2026-01-04T06:00:00Z", label: "maint:deps", url: ""}}]},
  tools: [
    {tool: "uvx actionlint", problem: "refused", runs: 4, times: 6, repos: ["me/app", "me/site"], last: {at: "2026-01-05T06:00:00Z", label: "#5 Fix the login", url: "#/task/5"}},
    {tool: "psql", problem: "missing", runs: 1, times: 2, repos: ["me/app"], last: {at: "2026-01-04T06:00:00Z", label: "", url: ""}}],
  addresses: [
    {host: "cdn.example.com", port: 443, listed: false, private: false, rule: "cdn.example.com", runs: 3, times: 9, failed: 0, repos: ["me/app"], last: {at: "2026-01-05T06:00:00Z", label: "#5 Fix the login", url: "#/task/5"}},
    {host: "nas.example.com", port: 8080, listed: false, private: true, rule: "", runs: 1, times: 2, failed: 2, repos: [], last: {at: "2026-01-04T06:00:00Z", label: "", url: ""}},
    {host: "pypi.org", port: 443, listed: true, private: false, rule: "", runs: 5, times: 40, failed: 0, repos: ["me/app", "me/site"], last: {at: "2026-01-05T06:00:00Z", label: "#5 Fix the login", url: "#/task/5"}}],
  results: [{day: "2026-01-05", pr: 7, done: 2, blocked: 1, limit: 0, failed: 2}],
  fixes: {reasons: [{reason: "ci", times: 3, prs: 2}], merged: 5, at_once: 3},
  reviews: {clean: 3, low: 0, medium: 1, high: 0},
  by_model: [{model: "claude-opus-5-5", tasks: 10, stopped: 2, minutes: 240, cost: 30}],
  weeks: [{start: "2026-01-01T06:00:00Z", reset: "2026-01-08T06:00:00Z", tasks: 12, runs: 20, minutes: 300, cost: 41.5, used: 0.62,
    points: [{at: "2026-01-02T06:00:00Z", used: 0.2}, {at: "2026-01-05T06:00:00Z", used: 0.62}]}],
  sessions: [
    {start: "2026-01-05T05:00:00Z", reset: "2026-01-05T10:00:00Z", tasks: 2, runs: 3, minutes: 60, cost: 8, used: 0.4, burn: false},
    {start: "2026-01-05T10:00:00Z", reset: "2026-01-05T15:00:00Z", tasks: 5, runs: 6, minutes: 90, cost: 20, used: 0.97, burn: true}],
  models: [{day: "2026-01-05", model: "claude-opus-5-5", runs: 9, output: 120000, cost: 28}],
  kinds: [{kind: "bug", pr: 7, done: 2, blocked: 1, limit: 0, failed: 2}],
  run_times: [{kind: "bug", runs: 9, median: 24, most: 70, longest: 95.5, total: 290, turns: 41}, {kind: "chat", runs: 2, median: 0.4, most: 0.5, longest: 0.5, total: 0.8, turns: null}],
  prs: {sources: [{source: "task", merged: 3, closed: 1, open: 0}, {source: "proposal", merged: 2, closed: 0, open: 1}], to_merge: 300},
  proposals: {waiting: 4, dropped: 1, no_pr: 0, open: 1, closed: 0, merged: 2, needs_user: 1, to_run: 1500, to_pr: 35, to_merge: 200},
  repos: [{repo: "me/app", tasks: 12, stopped: 3, runs: 18, minutes: 290, cost: 40}, {repo: "", tasks: 0, stopped: 0, runs: 2, minutes: 10, cost: 1.5}],
  runners: [{runner: "big-pc", tasks: 8, stopped: 2, minutes: 200}, {runner: "local", tasks: 4, stopped: 1, minutes: 90}],
  burns: [{cli: "Claude", start: "2026-01-05T11:00:00Z", end: "2026-01-05T15:00:00Z", tasks: 4, used_from: 0.3, used_to: 0.97}],
  ...some,
});

export const runner = (some: Partial<Schemas["Runner"]> = {}): Schemas["Runner"] =>
  ({name: "local", state: "ready", reason: "", seen: "", task: null, problems: [], ...some});

export const task = (some: Partial<Schemas["Task"]> = {}): Schemas["Task"] => ({
  number: 5, title: "Fix the login", url: "#/task/5", repo: "me/app", type: "code", effort: "feature", status: "queued", run_now: false, model: "", runner: "",
  unread: false, risk: "", created: AT, updated: AT, ...some,
});

export const detail = (some: Partial<Schemas["TaskDetail"]> = {}): Schemas["TaskDetail"] => ({
  ...task(), body: "### Repository\n\nme/app\n\n### Notes\n\n_No response_\n\n### Task\n\nIt **fails**.", author: "You", version: 3,
  github_url: null, prs: [], held: null, plan: null, actions: ["run_now", "unqueue", "edit", "close", "comment"], timeline: [],
  seen: {comment: 0, event: 0}, runs: [], masked: false, addresses: [],
  chat: {enabled: true, state: "idle", log: "", wait: "", offer: "", start: ""}, ...some,
});

export const pr = (some: Partial<Schemas["PrDetail"]> = {}): Schemas["PrDetail"] => ({
  key: "me/app#7", repo: "me/app", number: 7, url: "https://github.com/me/app/pull/7", title: "Fix it", effort: "bug", group: "ready",
  risk: "low", summary: "", draft: false, hold: false, merge_at: "", merge_note: "", waiting: "", busy: "", merged: false, seen: "seen", risk_reasons: [], state: "OPEN",
  head: "c0ffee", branch: "agent/fix", base: "main", body: "Text", created: AT, conflict: false, rows: [["✅", "CI", "passed"]],
  review: null, files: [], changed_files: 0, additions: 0, deletions: 0, own_files: [], comments: [], request: null,
  actions: ["comment", "hold", "merge"], preview: "", runs: [], ...some,
});
