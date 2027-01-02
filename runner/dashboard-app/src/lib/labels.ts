// The words for what the server sends as codes.
import type {Schemas} from "../api/client";
import {clock, nowMs, since, span} from "./time";

type Status = Schemas["Status"];
export type Tone = "good" | "warn" | "bad" | "";

export const STATUS: Record<Schemas["TaskStatus"], [string, Tone]> = {
  working: ["Working", "good"], queued: ["Queued", "good"], approve: ["Approve a push", "warn"],
  blocked: ["Needs an answer", "warn"], review: ["Ready for review", "good"], yours: ["Only you can do this", "warn"],
  proposal: ["Proposal", ""], idle: ["Not queued", ""], closed: ["Closed", ""],
};
export const EFFORTS: Record<Schemas["Effort"], string> = {
  uplift: "Standards uplift", security: "Security fix", bug: "Bug fix", feature: "Feature", maintenance: "Maintenance",
  plan: "Plan", research: "Research", "new-repo": "New project", release: "Release",
};
/** The kinds of code work that you choose from. */
export type Kind = Extract<Schemas["Effort"], "feature" | "bug" | "security" | "maintenance">;
export const CODE_KINDS: Kind[] = ["feature", "bug", "security", "maintenance"];
const KINDS: Record<string, string> = {
  code: "Code", review: "PR review", followup: "PR follow-up", proposal: "Answer on a proposal", dream: "Memory: dream",
  memory: "Memory: condensing", chat: "Chat",
};
/** A kind of task or of work, on the Metrics page. */
export const kindName = (kind: string) =>
  (EFFORTS as Record<string, string>)[kind] ?? KINDS[kind] ?? (kind ? capital(kind) : "Unknown");
export type Model = Schemas["Task"]["model"];
export const MODELS: Record<Model, string> = {"": "Default", opus: "Opus", sonnet: "Sonnet"};
export const taskStatus = (t: Pick<Schemas["Task"], "type" | "status">): [string, Tone] =>
  t.status !== "review" ? STATUS[t.status] : t.type === "research" ? ["Answered", "good"]
    : t.type === "plan" ? ["Plan ready", "good"] : STATUS.review;

const OUTCOMES: Record<string, string> = {
  review: "PR ready", usage_limit: "stopped by a usage limit", "no-op": "nothing to change",
  "runner-error": "runner error", "runner-lost": "its runner went away", "review (workflow token)": "workflow change pushed",
};
/** How a run ended. `effort`: of its task, as a plan or an answer has no PR. */
export const outcome = (name: string | null, effort?: string) =>
  name === "review" && effort === "plan" ? "plan ready" : name === "review" && effort === "research" ? "answered"
    : name ? OUTCOMES[name] ?? name : "";

export const GROUPS: [Schemas["PrGroup"], string][] =
  [["need", "Needs you"], ["ready", "Ready for review"], ["testing", "Still testing"]];
const BUSY: Record<string, string> = {merge: "merging…", hold: "putting on hold…", unhold: "taking off hold…"};
export const busyText = (kind: string) => BUSY[kind] ?? `${kind}…`;
export const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
export const plain = (text: string | null | undefined) => (text ?? "").replaceAll("**", ""); // summaries are Markdown

/** Whether a pause keeps the queue from running: a session burn overrides it. */
export const pauseHolds = (s: Status | undefined) => Boolean(s?.paused) && s?.burn?.phase !== "active";
/** Run now on one task also runs it during a pause; the button says so. */
export const despitePause = (text: string, s: Status | undefined) => (pauseHolds(s) ? `${text} despite the pause` : text);

export const both = (names: string[]) =>
  (names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0] ?? "");
/** A CLI that is on and has sessions, so there is something to burn. */
const hasPlan = (c: Schemas["Cli"]) => c.state !== "off" && c.auth === "subscription";
/** The CLIs that work with your own model server. A pause doesn't hold them. */
const ownServers = (s: Status) => both(s.clis.filter((c) => c.state !== "off" && c.auth === "none").map((c) => c.label));

/** The CLIs that you resumed while everything is paused. */
const goesOn = (s: Status) => both(s.clis.filter((c) => c.resumed).map((c) => c.label));

/** The headline and the sentence under it, on Home. */
export function describe(s: Status): [string, string] {
  const next: string[] = [];
  const others = s.runners.filter((r) => r.name !== "local" && (r.state === "working" || r.task)).map((r) => r.name); // also one that waits to update
  const burned = s.burn?.clis ?? [], several = burned.length > 1;
  const until = s.burn?.until ? `until ${clock(s.burn.until)}` : several ? "until they reset" : "until it resets";
  const burning = several ? `Burning the ${both(burned)} sessions ${until}` : s.clis.filter(hasPlan).length > 1
    ? `Burning the ${burned[0]} session ${until}` : `Burning this session ${until}`;
  if (s.version.stop_requested) next.push("Stops after this task to update.");
  else if (s.burn?.phase === "active") next.push(`${burning}.`);
  else if (s.paused) next.push(goesOn(s) ? `Everything but ${goesOn(s)} is paused.` : s.stopped ? "Stops after this task." : `Paused: after this, only work on open PRs${ownServers(s) && ` and for ${ownServers(s)}`}.`);
  if (s.burn && s.mode !== "working" && s.mode !== "checking") {
    if (s.burn.phase === "finishing") return ["Finishing one task after the reset",
      `The session is used up${s.cooldown?.until ? `. The interrupted task goes on after ${clock(s.cooldown.until)}` : ""}. Nothing else starts for this burn.`];
    if (!s.cooldown) return [burning, "Nothing to do right now. The runner looks for work every 15 minutes."];
  }
  switch (s.mode) {
    case "working": return s.task
      ? [s.task.label, [`Running for ${span(since(s.task.started))}.`, ...next].join(" ")] : ["Working", next.join(" ")];
    case "checking": return ["Checking for work", ["Syncing with GitHub and choosing the next task.", ...next].join(" ")];
    case "paused": {
      const end = s.local_pause ? "Press Resume to end this." : `${s.paused}. Remove the PAUSE file on GitHub to resume.`;
      const but = "Nothing else starts, also not for open PRs, but what you start yourself: Run now on a task, or a session burn.";
      if (goesOn(s)) return [`Paused, except ${goesOn(s)}`, `${goesOn(s)} ${s.clis.filter((c) => c.resumed).length > 1 ? "take the tasks that they" : "takes the tasks that it"} may do. ${but} ${end}`];
      if (s.stopped) return ["Paused", `${others.length ? `${both(others)} ${others.length > 1 ? "finish their current tasks" : "finishes its current task"} first. ` : ""}${but} ${end}`];
      const own = ownServers(s), goes = own && !s.cooldown ? `${own} keeps working, as your own model server costs no tokens. ` : "";
      const prs = s.cooldown ? `Open PRs wait ${s.cooldown.until ? `for a ${s.cooldown.cli} usage limit until ${clock(s.cooldown.until)}` : `until you resume ${s.cooldown.cli} in Settings`}. `
        : s.window.closed && !s.window.closed.startsWith("outside burn window") ? `Open PRs wait too: ${s.window.closed}. ` : "";
      return ["Paused: finishing open PRs, no new tasks", `${prs}${goes}Of the other tasks, only those you start with Run now run. ${end}`];
    }
    case "cooldown": return s.cooldown?.until ? [`Waiting for a ${s.cooldown.cli} usage limit`,
      `No task starts: ${s.cooldown.reason}, until ${clock(s.cooldown.until)}. It carries on by itself.`]
      : [`${s.cooldown?.cli} is paused`, "No task starts until you resume it in Settings."];
    case "window": return ["Waiting for the burn window", s.window.opens
      ? `Opens ${clock(s.window.opens)}. Until then only run-now issues and work on open PRs run.`
      : s.window.closed?.startsWith("outside burn window") ? `${s.window.closed}. Until then only run-now issues and work on open PRs run.`
        : `${s.window.closed}. Until then only run-now issues run.`];
    case "idle": if (others.length) return [`Working on ${both(others)}`, "This server has nothing to do right now."];
      return ["Idle", "Nothing to do right now. The runner looks for work every 15 minutes."];
  }
}

export type RunnerAction = "pause" | "resume" | "run" | "update" | "clear-cooldown" | "burn-session" | "stop-burn" | "refresh-usage";
export function runnerButtons(s: Status): {action: RunnerAction; text: string; primary?: boolean}[] {
  const running = s.mode === "working" || s.mode === "checking";
  return [
    ...(s.local_pause ? [{action: "resume" as const, text: "Resume", primary: true}] : []),
    // A PAUSE file without `mode: stop` holds only new tasks: Pause then holds the rest too.
    // While a CLI goes on that you resumed, it holds that one again.
    ...(!s.local_pause || !s.stopped || goesOn(s) ? [{action: "pause" as const, text: s.paused && (!s.stopped || goesOn(s)) ? "Pause everything" : "Pause"}] : []),
    // Each CLI's own are below these (Clis in Home.tsx).
    ...(s.can_burn && s.clis.filter((c) => c.can_burn).length > 1 ? [{action: "burn-session" as const, text: "Burn all sessions"}] : []),
    ...(s.burn && s.burn.clis.length > 1 ? [{action: "stop-burn" as const, text: "Stop all burns"}] : []),
    ...(!running && !(s.stopped && pauseHolds(s) && !goesOn(s)) ? [{action: "run" as const, text: "Check for work"}] : []),
    ...(s.cooldown?.until ? [{action: "clear-cooldown" as const, text: "Clear cooldown"}] : []),
    ...(!s.version.stop_requested ? [{action: "update" as const, text: "Update now", primary: Boolean(s.version.waiting)}] : []),
  ];
}

/** A CLI's usage limits. `resets`: 0 if it isn't counting yet. `seen`: when it reported them. `reset`: that was before its
 * last reset, so how much is used now isn't known. */
export function usageLimits(limits: Status["limits"]): {name: string; used: number; resets: number; seen: string; reset: boolean}[] {
  const windows = (limits?.unifiedWindows ?? {}) as Record<string, {utilization?: unknown; resetsAt?: unknown; at?: unknown} | undefined>;
  return ([["five_hour", "5-hour limit"], ["seven_day", "Weekly limit"]] as const).flatMap(([key, name]) => {
    const {utilization, resetsAt, at} = windows[key] ?? {};
    if (typeof utilization !== "number") return [];
    const resets = typeof resetsAt === "number" ? resetsAt * 1000 : 0;
    return [{name, used: Math.round(utilization * 100), resets, seen: typeof at === "string" ? at : "", reset: resets > 0 && resets <= nowMs()}];
  });
}

type Cli = Schemas["Cli"];
/** What a CLI is doing, for Settings. */
export function cliState(c: Cli): [string, Tone] {
  switch (c.state) {
    case "ready": return ["Ready", "good"];
    case "window": return ["Waits for its burn window", ""];
    case "reserve": return [capital(c.reason), "warn"];
    case "cap": return [`Daily spend cap reached, until ${clock(c.until)}`, "warn"];
    case "cooldown": return [`${capital(c.reason)}, until ${clock(c.until)}`, "warn"];
    case "paused": return ["Paused", "warn"];
    case "login": return ["Not signed in on the server", "bad"];
    case "server": return ["Its model server doesn't answer", "bad"];
    case "off": return [c.switched ? "Off" : "Off in config.toml", ""];
  }
}
/** What a CLI is doing, and which of its two buttons fits. While everything is paused, each one can be resumed alone. */
export function cliNow(c: Cli, s: Status): {text: string; tone: Tone; hold: "pause" | "resume"} {
  const [text, tone] = cliState(c), free = ["ready", "window"].includes(c.state);
  if (c.state === "paused") return {text, tone, hold: "resume"};
  if (!s.stopped || c.burn) return {text, tone, hold: "pause"};
  if (!c.resumed) return free ? {text: "Waits until you resume", tone: "", hold: "resume"} : {text, tone, hold: "resume"};
  return c.state === "ready" ? {text: "Ready, despite the pause", tone, hold: "pause"} : {text, tone, hold: "pause"};
}
type Runner = Schemas["Runner"];
export const runnerName = (name: string) => (name === "local" ? "This server" : name);
/** The runner that did something. Nothing if there is only this server. */
export const shownRunner = (name: string, runners: Runner[] | undefined) =>
  (name && (name !== "local" || (runners?.length ?? 0) > 1) ? runnerName(name) : "");
/** What a runner is doing. */
export function runnerState(r: Runner): [string, Tone] {
  switch (r.state) {
    case "ready": return ["Ready", "good"];
    case "working": return ["Working on a task", "good"];
    case "paused": return ["Paused", "warn"];
    case "offline": return [r.seen ? `Offline, last seen ${clock(r.seen)}` : "Offline, never seen", "warn"];
    case "updating": return ["Updating", ""];
    case "problem": return [capital(r.reason), "bad"];
  }
}
/** What a CLI's test on one runner came to. */
export function testState(t: Schemas["CliTest"]): [string, Tone] {
  switch (t.state) {
    case "works": return [`Works, tested ${clock(t.at)}`, "good"];
    case "failed": return [`Failed ${clock(t.at)}`, "bad"];
    case "waiting": return ["Waits for the runner", ""];
    case "untested": return ["Not tested", ""];
  }
}
/** Why a task that only one runner may do has to wait for it, or "". */
export function runnerWait(name: string, runners: Runner[] | undefined): string {
  if (!name || !runners) return "";
  const found = runners.find((r) => r.name === name);
  if (found && ["ready", "working"].includes(found.state)) return "";
  return `Waiting for ${found ? `${runnerName(name)} (${found.state === "problem" ? found.reason : found.state})` : `${name}, which isn't set up`}`;
}

/** The CLI and the model that did something. Nothing if no agent did. */
export const madeWith = (run: {cli: string | null; model: string | null}, clis: Cli[] | undefined) =>
  [run.cli && (clis?.find((c) => c.name === run.cli)?.label ?? run.cli), run.model].filter(Boolean).join(" · ");

/** The page here for a GitHub PR link, if that PR is open; else the link itself. */
export function prLink(url: string, prs: Schemas["StatusPr"][] | undefined): string {
  const pr = prs?.find((p) => p.url === url);
  return pr ? prPage(pr.key) : url;
}
export const prPage = (key: string) => `#/pr/${key.replace("#", "/")}`;
