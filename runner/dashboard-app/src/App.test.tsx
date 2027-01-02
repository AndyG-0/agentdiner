import {act, cleanup, render, screen, waitFor, within} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {beforeEach, describe, expect, test, vi} from "vitest";
import {App} from "./App";
import {getDraft, setDraft} from "./lib/drafts";
import {getToken, setToken} from "./lib/session";
import type {Schemas} from "./api/client";
import {cli, detail, down, fail, metrics, pr, runner, serve, status, task} from "./test/server";

const open = (hash: string) => {
  window.location.hash = hash;
  return render(<App />);
};
const button = (name: string | RegExp) => screen.findByRole("button", {name});
const link = (name: string | RegExp) => screen.findByRole("link", {name});

describe("signing in", () => {
  test("a wrong password, then the right one", async () => {
    const server = serve({"POST /session": fail(401, "Wrong password."), "GET /status": status()});
    open("#/");
    await userEvent.type(screen.getByLabelText("Password"), "nope");
    await userEvent.click(await button("Sign in"));
    expect((await screen.findByRole("alert")).textContent).toBe("Wrong password.");
    server.routes["POST /session"] = {token: "t1"};
    await userEvent.click(await button("Sign in"));
    expect(await screen.findByRole("heading", {name: "Idle"})).toBeTruthy();
    expect(server.asked.at(-1)?.token).toBe("Bearer t1");
  });

  test("an ended session asks for the password and keeps unsent texts", async () => {
    setToken("old");
    setDraft("comment:5", "half a thought");
    serve({"GET /status": fail(401, "Sign in first.")});
    open("#/");
    expect(await screen.findByLabelText("Password")).toBeTruthy();
    expect(getDraft("comment:5")).toBe("half a thought");
  });
});

describe("signed in", () => {
  beforeEach(() => setToken("t"));

  test("Home shows what needs you, and links lead to pages here", async () => {
    serve({"GET /status": status({
      tasks: {needs: [task({number: 6, title: "Which one?", url: "#/task/6", status: "blocked"})], unread: [task({unread: true})], proposals: 3},
      prs: [{key: "me/app#7", group: "ready", url: "https://github.com/me/app/pull/7", title: "Fix it", effort: "uplift", risk: "low", risk_reasons: [],
        merge_at: "", summary: "", draft: false, preview: "javascript:alert(1)", seen: "new"}],
    })});
    open("#/");
    expect((await link("#6 Which one?")).getAttribute("href")).toBe("#/task/6");
    expect((await link("Fix it")).getAttribute("href")).toBe("#/pr/me/app/7");
    expect(screen.queryByRole("link", {name: "Open preview"})).toBeNull();
    expect(screen.getByText("Standards uplift")).toBeTruthy();
    expect(screen.getByRole("heading", {name: "Recent activity"})).toBeTruthy();
    const nav = within(screen.getByRole("navigation"));
    expect(nav.getByRole("link", {name: /Home/}).textContent).toBe("Home2");
    expect(nav.getByRole("link", {name: /Proposals/}).textContent).toBe("Proposals3");
  });

  test("Claude usage says how old each number is", async () => {
    const now = Date.now(), ago = (min: number) => new Date(now - min * 60_000).toISOString();
    serve({"GET /status": status({now: new Date(now).toISOString(), clis: [cli({state: "off", limits: {unifiedWindows: {
      five_hour: {utilization: 0.42, resetsAt: now / 1000 + 3600, at: ago(12)},
      seven_day: {utilization: 0.9, resetsAt: now / 1000 - 60, at: ago(90)}, // has reset since
    }}})]})});
    open("#/");
    expect(await screen.findByText("5-hour limit: 42%")).toBeTruthy();
    expect(screen.getByText(/^(1 h 0|60) min left$/)).toBeTruthy();
    expect(screen.getByText(/^resets .*, seen 12 min ago$/)).toBeTruthy();
    expect(screen.getByRole("heading", {name: "Claude Off"})).toBeTruthy(); // the plan may be in use elsewhere
    expect(screen.getByText(/^Weekly limit: reset at .*, no reading since$/)).toBeTruthy();
    expect(screen.queryByText(/90%/)).toBeNull();
  });

  test("Usage shows each plan, and only what a CLI can say", async () => {
    const unused = {unifiedWindows: {five_hour: {utilization: 0}, seven_day: {utilization: 0.25, resetsAt: Date.now() / 1000 + 3 * 86_400}}};
    serve({"GET /status": status({clis: [cli({name: "agy", label: "Antigravity", refresh: "free", limits: unused}),
      cli({name: "opencode", label: "OpenCode", refresh: "none"}), cli({name: "codex", label: "Codex", state: "off"})]})});
    open("#/");
    const agy = within(await screen.findByRole("group", {name: "Antigravity usage"}));
    expect(agy.getByText("not started")).toBeTruthy();
    expect(agy.getByText("3 days left")).toBeTruthy();
    expect(agy.getByText(/A refresh uses nothing of the plan\.$/)).toBeTruthy();
    expect(screen.getAllByRole("group", {name: /usage$/})).toHaveLength(1);
  });

  test("Refresh asks for a CLI's usage, and says when that failed", async () => {
    const asked_at = new Date().toISOString();
    const server = serve({
      "GET /status": status(),
      "POST /clis/claude/refresh-usage": () => {
        server.routes["GET /status"] = status({clis: [cli({usage_check: {asked_at, error: null}})]});
        return {data: {message: "Checking the usage."}};
      },
    });
    open("#/");
    expect(await screen.findByText("No usage reading yet.")).toBeTruthy();
    await userEvent.click(await button("Refresh the Claude usage"));
    expect((await screen.findByText("Checking…") as HTMLButtonElement).disabled).toBe(true);
    expect(server.posts().map((p) => p.path)).toEqual(["/clis/claude/refresh-usage"]);
    cleanup();
    server.routes["GET /status"] = status({clis: [cli({usage_check: {asked_at, error: "Claude didn't answer in time."}})]});
    open("#/");
    expect(await screen.findByText("Not refreshed. Claude didn't answer in time.")).toBeTruthy();
    expect((await button("Refresh the Claude usage") as HTMLButtonElement).disabled).toBe(false);
  });

  test("the runner's buttons say what happened", async () => {
    const server = serve({"GET /status": status(), "POST /runner/pause": {message: "Paused."}});
    open("#/");
    await userEvent.click(await button("Pause"));
    expect(await screen.findByText("Paused.")).toBeTruthy();
    server.routes["GET /status"] = status({mode: "paused", paused: "PAUSE", local_pause: true});
    server.routes["POST /runner/resume"] = fail(409, "Not now.");
    await userEvent.click(await button("Resume").catch(() => button("Pause")));
  });

  test("each CLI has its own pause and burn on Home", async () => {
    const paused = {mode: "paused" as const, paused: "PAUSE", local_pause: true, stopped: true}, until = new Date(Date.now() + 3_600_000).toISOString();
    const claude = cli({can_burn: true}), agy = cli({name: "agy", label: "Antigravity", refresh: "free", can_burn: true});
    const burned = {burn: {phase: "active" as const, until}, can_burn: false};
    const server = serve({
      "GET /status": status({...paused, can_burn: true, clis: [claude, agy]}),
      "POST /clis/agy/burn": () => {
        server.routes["GET /status"] = status({...paused, can_burn: true, burn: {...burned.burn, clis: ["Antigravity"]}, clis: [claude, {...agy, ...burned}]});
        return {data: {message: "Burning the Antigravity session."}};
      },
      "POST /clis/claude/burn": () => {
        server.routes["GET /status"] = status({...paused, burn: {...burned.burn, clis: ["Claude", "Antigravity"]},
          clis: [{...claude, ...burned}, {...agy, ...burned}]});
        return {data: {message: "Burning both."}};
      },
      "POST /clis/agy/stop-burn": {message: "Stopped that one."},
      "POST /clis/claude/pause": {message: "Claude is paused with the rest."},
    });
    open("#/");
    expect(await button("Burn all sessions")).toBeTruthy();
    expect(screen.getAllByText("Waits until you resume")).toHaveLength(2);
    await userEvent.click(await button("Burn this session: Antigravity"));
    expect(await button("Stop burn: Antigravity")).toBeTruthy();
    expect(await screen.findByRole("heading", {name: /^Burning the Antigravity session until /})).toBeTruthy();
    for (const name of ["Burn all sessions", "Stop all burns"]) expect(screen.queryByRole("button", {name})).toBeNull(); // one each
    await userEvent.click(await button("Burn this session: Claude"));
    expect(await button("Stop all burns")).toBeTruthy();
    await userEvent.click(await button("Stop burn: Antigravity"));
    expect(await screen.findByText("Stopped that one.")).toBeTruthy();
    await userEvent.click(await button("Pause Claude"));
    expect(await screen.findByText("Claude is paused with the rest.")).toBeTruthy();
  });

  test("while everything is paused, one CLI can be resumed", async () => {
    const paused = {mode: "paused" as const, paused: "PAUSE", local_pause: true, stopped: true};
    const own = cli({name: "opencode", label: "OpenCode", auth: "none", refresh: "none"});
    const server = serve({
      "GET /status": status({...paused, clis: [cli(), own]}),
      "POST /clis/opencode/resume": () => {
        server.routes["GET /status"] = status({...paused, clis: [cli(), {...own, resumed: true}]});
        return {data: {message: "OpenCode is resumed."}};
      },
      "POST /clis/opencode/pause": () => {
        server.routes["GET /status"] = status({...paused, clis: [cli(), own]});
        return {data: {message: "OpenCode is paused with the rest."}};
      },
    });
    open("#/");
    expect(screen.queryByRole("button", {name: "Check for work"})).toBeNull();
    await userEvent.click(await button("Resume OpenCode"));
    expect(await screen.findByRole("heading", {name: "Paused, except OpenCode"})).toBeTruthy();
    expect(screen.getByText("Ready, despite the pause")).toBeTruthy();
    expect(screen.getAllByText("Waits until you resume")).toHaveLength(1);
    for (const name of ["Resume", "Resume Claude", "Pause everything", "Check for work"]) expect(await button(name)).toBeTruthy();
    await userEvent.click(await button("Pause OpenCode"));
    expect(await screen.findByRole("heading", {name: "Paused"})).toBeTruthy();
    expect(await button("Resume OpenCode")).toBeTruthy();
  });

  test("a CLI that can't be burned says why", async () => {
    const until = new Date(Date.now() + 3_600_000).toISOString(), spent = "Antigravity has nothing to burn now: session usage limit.";
    serve({"GET /status": status({clis: [
      cli({name: "agy", label: "Antigravity", state: "cooldown", until, reason: "session usage limit", cannot_burn: spent}),
      cli({name: "opencode", label: "OpenCode", auth: "none", refresh: "none", cannot_burn: "OpenCode has no session to use up."}),
      cli({state: "off", cannot_burn: "Claude is off."})]})});
    open("#/");
    const row = async (name: string) => within(await screen.findByRole("listitem", {name}));
    const agy = await row("Antigravity"), own = await row("OpenCode"), claude = await row("Claude");
    for (const [one, name] of [[agy, "Antigravity"], [own, "OpenCode"], [claude, "Claude"]] as const) {
      expect((one.getByRole("button", {name: `Burn this session: ${name}`}) as HTMLButtonElement).disabled).toBe(true);
    }
    expect(agy.getByText(/^Session usage limit, until /)).toBeTruthy();
    expect(agy.queryByText(spent)).toBeNull(); // its state says so already
    expect(own.getByText("OpenCode has no session to use up.")).toBeTruthy();
    expect(claude.getByText("Off in config.toml")).toBeTruthy();
    expect(claude.queryByRole("button", {name: "Pause Claude"})).toBeNull();
  });

  test("another runner's task counts as work, also while it waits to update", async () => {
    const task = {id: "t", task_kind: "maint", repo: "me/app", label: "me/app: tidy up", effort: "maintenance" as const, url: "", started: "2026-01-05T10:00:00Z", log: "", cli: "", model: "", runner: "big"};
    const runner = {name: "big", state: "updating" as const, reason: "", seen: "", task, problems: []};
    serve({"GET /status": status({runners: [{...runner, name: "local", state: "ready", task: null}, runner]})});
    open("#/");
    expect(await screen.findByRole("heading", {name: "Working on big"})).toBeTruthy();
  });

  test("Pause holds everything, also after a PAUSE file that holds only new tasks", async () => {
    const paused = {mode: "paused" as const, paused: "PAUSE", local_pause: true};
    const server = serve({"GET /status": status({...paused, window: {closed: "weekly usage 90% >= reserve_pct 80%", opens: null},
      clis: [cli(), cli({name: "opencode", label: "OpenCode", auth: "none", refresh: "none"})]}),
      "POST /runner/pause": () => {
        server.routes["GET /status"] = status({...paused, stopped: true});
        return {data: {message: "Everything is paused."}};
      }});
    open("#/");
    expect(await screen.findByText(/Open PRs wait too: weekly usage 90%.*OpenCode keeps working/)).toBeTruthy();
    await userEvent.click(await button("Pause everything"));
    expect(await screen.findByRole("heading", {name: "Paused"})).toBeTruthy();
    expect(await button("Resume")).toBeTruthy();
    for (const name of ["Pause", "Pause everything", "Check for work"]) expect(screen.queryByRole("button", {name})).toBeNull();
  });

  test("a PR says what it waits for", async () => {
    serve({"GET /status": status(), "GET /prs/me/app/7": pr({waiting: "The automatic fix is queued."})});
    open("#/pr/me/app/7");
    expect(await screen.findByText("The automatic fix is queued.")).toBeTruthy();
  });

  test("a PR lists its runs, with the CLI and the model", async () => {
    const run = (label: string, model: string) => ({label, model, cli: "codex", runner: "local", at: "2026-01-05T10:00:00Z", outcome: "review", minutes: 5,
      has_log: false, log: null, link: "", needs_you: false});
    serve({"GET /status": status({clis: [cli(), cli({name: "codex", label: "Codex"})]}),
      "GET /prs/me/app/7": pr({runs: [run("review me/app#7", "gpt-y"), run("Fix it", "gpt-x")]})});
    open("#/pr/me/app/7");
    expect(await screen.findByText("Codex · gpt-x")).toBeTruthy();
    expect(screen.getByText("Codex · gpt-y")).toBeTruthy();
  });

  test("PRs you haven't opened are marked", async () => {
    const listed = (number: number, seen: Schemas["PrSeen"]): Schemas["Pr"] => ({key: `me/app#${number}`, repo: "me/app", number, seen,
      url: `https://github.com/me/app/pull/${number}`, title: `PR ${number}`, effort: "bug", group: "ready", risk: "low", summary: "",
      draft: false, hold: false, merge_at: "", busy: ""});
    serve({"GET /status": status(), "GET /prs": {prs: [listed(7, "new"), listed(8, "updated"), listed(9, "seen")]}});
    open("#/prs");
    const item = async (name: string) => within((await link(name)).closest("li")!);
    expect((await item("PR 7")).getByRole("img", {name: "Not opened yet"})).toBeTruthy();
    expect((await item("PR 8")).getByRole("img", {name: "New commits"})).toBeTruthy();
    expect(screen.getAllByText("Updated")).toHaveLength(1);
    expect((await item("PR 9")).queryByRole("img")).toBeNull();
  });

  test("opening a PR marks the commit you saw, once", async () => {
    const server = serve({"GET /status": status(), "GET /prs/me/app/7": pr({seen: "updated"}),
      "POST /prs/me/app/7/actions": () => {
        server.routes["GET /prs/me/app/7"] = pr();
        return {data: {message: ""}};
      }});
    open("#/pr/me/app/7");
    await waitFor(() => expect(server.posts()[0]?.body).toEqual({action: "seen", sha: "c0ffee"}));
    await waitFor(() => expect(server.asked.filter((a) => a.path === "/prs/me/app/7" && a.method === "GET")).toHaveLength(2));
    expect(server.posts()).toHaveLength(1);
  });

  test("during a pause, Run now says that it overrides it", async () => {
    const paused = {mode: "paused" as const, paused: "PAUSE", local_pause: true};
    const chat = {enabled: true, state: "idle" as const, log: "", wait: "", offer: "run_now" as const, start: ""};
    const server = serve({"GET /status": status(), "GET /forms": {repos: [], forms: {code: {label: "Code", help: "", fields: []}}},
      "GET /tasks/5": detail({actions: ["run_now"], chat})});
    const first = open("#/");
    expect(await button("Check for work")).toBeTruthy();
    first.unmount();
    server.routes["GET /status"] = status(paused);
    const home = open("#/");
    expect(await screen.findByRole("heading", {name: "Paused: finishing open PRs, no new tasks"})).toBeTruthy();
    expect(await button("Check for work")).toBeTruthy(); // for the open PRs
    home.unmount();
    const page = open("#/task/5");
    expect(await button("Run now despite the pause")).toBeTruthy();
    expect(await button("Start work despite the pause")).toBeTruthy();
    page.unmount();
    const form = open("#/new");
    expect(await button("Run now despite the pause")).toBeTruthy();
    form.unmount();
    server.routes["GET /status"] = status({...paused, burn: {phase: "active", until: new Date(Date.now() + 3_600_000).toISOString(), clis: ["Claude"]}});
    open("#/task/5");
    expect(await button("Run now")).toBeTruthy();
  });

  test("a burn waits for the reset to finish its last task", async () => {
    const until = new Date(Date.now() + 3_600_000).toISOString();
    serve({"GET /status": status({mode: "cooldown", cooldown: {cli: "Claude", until, reason: "session usage limit"}, burn: {phase: "finishing", until, clis: ["Claude"]}})});
    open("#/");
    expect(await screen.findByRole("heading", {name: "Finishing one task after the reset"})).toBeTruthy();
  });

  test("live activity grows, and a finished run opens in place", async () => {
    const log = "2026-01-05/run-1", line = (text: string) => ({at: null, kind: "text", text});
    let asked = 0;
    const server = serve({
      "GET /status": status({mode: "working", task: {id: "a", task_kind: "issue", effort: "maintenance", label: "me/app#5", repo: "me/app", url: "#/task/5",
        started: new Date().toISOString(), log, cli: "claude", model: "opus", runner: "local"}}),
      [`GET /runs/${log}/activity`]: () => ({data: {id: "x", offset: ++asked, fresh: false, cut: false, items: [line(`step ${asked}`)]}}),
    });
    open("#/");
    expect(await screen.findByText("step 1")).toBeTruthy();
    expect(await screen.findByText("step 2", {}, {timeout: 4000})).toBeTruthy();
    expect(screen.getByText("step 1")).toBeTruthy();
    expect(server.asked.filter((a) => a.path.includes("activity"))[1]?.query).toEqual({id: "x", offset: "1"});
  });

  test("GitHub mode has no task pages", async () => {
    serve({"GET /status": status({store: "github", tasks: null})});
    open("#/task/5");
    expect(await screen.findByRole("heading", {name: "Idle"})).toBeTruthy();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(window.location.hash).toBe("#/");
  });

  test("a lost connection keeps the page and says so", async () => {
    const server = serve({"GET /status": status()});
    open("#/");
    await screen.findByRole("heading", {name: "Idle"});
    server.routes["GET /status"] = down;
    expect((await screen.findByRole("alert", {}, {timeout: 8000})).textContent).toContain("Can't reach the server.");
    expect(screen.getByRole("heading", {name: "Idle"})).toBeTruthy();
  }, 10_000);

  test("a new server version offers a reload", async () => {
    const server = serve({"GET /status": status()});
    open("#/");
    await screen.findByRole("heading", {name: "Idle"});
    server.routes["GET /status"] = status({build: "two"});
    expect(await screen.findByText("The dashboard was updated.", {}, {timeout: 6000})).toBeTruthy();
  }, 10_000);

  test("the task list filters what it has", async () => {
    const {asked} = serve({"GET /status": status(), "GET /tasks": {more: 2, tasks: [task(),
      task({number: 9, title: "Look it up", url: "#/task/9", type: "research", effort: "research", status: "review"})]}});
    open("#/tasks");
    expect(await screen.findByText(/^2 tasks\. 2 older/)).toBeTruthy();
    await userEvent.selectOptions(screen.getByLabelText("type"), "research");
    expect(screen.queryByText(/Fix the login/)).toBeNull();
    expect(screen.getByText("Answered")).toBeTruthy();
    await userEvent.selectOptions(screen.getByLabelText("type"), "");
    await userEvent.type(screen.getByLabelText("Search tasks"), "log");
    await waitFor(() => expect(asked.at(-1)?.query).toEqual({state: "open", q: "log"}));
    await userEvent.clear(screen.getByLabelText("Search tasks"));
  });

  test("the task list offers every enabled repo, and links the proposals of the chosen one", async () => {
    serve({"GET /status": status(), "GET /forms": {repos: ["me/app", "me/new"], forms: {}},
      "GET /tasks": {more: 0, tasks: [task(), task({number: 8, repo: "me/gone"}), task({number: 9, repo: "me/new", status: "proposal"})]}});
    open("#/tasks");
    await screen.findByText("2 tasks");
    const menu = screen.getByLabelText("repo");
    await waitFor(() => expect([...menu.querySelectorAll("option")].map((o) => o.textContent))
      .toEqual(["All repos", "me/app", "me/gone", "me/new"]));
    expect(screen.queryByText(/proposal matches/)).toBeNull();
    await userEvent.selectOptions(menu, "me/new");
    expect(screen.getByText("0 tasks")).toBeTruthy();
    expect(screen.getByRole("link", {name: "1 proposal matches too"})).toBeTruthy();
    await userEvent.selectOptions(menu, "");
  });

  test("proposals: pick a repo, queue it", async () => {
    const server = serve({
      "GET /status": status(), "POST /tasks/triage": {message: "Queued 2 tasks."},
      "GET /tasks": {more: 0, tasks: [1, 2, 3].map((n) =>
        task({number: n, title: `P${n}`, url: `#/task/${n}`, status: "proposal", repo: n < 3 ? "me/app" : "me/site"}))},
    });
    open("#/proposals");
    await userEvent.click(await screen.findByRole("checkbox", {name: "me/app"}));
    expect(screen.getByText("2 selected")).toBeTruthy();
    await userEvent.click(await button("Queue"));
    expect(await screen.findByText("Queued 2 tasks.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({action: "queue", numbers: [1, 2]});
  });

  test("a new task: the draft survives a failure, and only its own fields are sent", async () => {
    const field = (id: string, label: string, kind: string, required = true) => ({id, label, kind, required, help: "", example: `Sample ${id}`});
    const server = serve({
      "GET /status": status(), "POST /tasks": down, "GET /tasks/5": detail(),
      "GET /forms": {repos: ["me/app"], forms: {
        code: {label: "Code", help: "", fields: [field("repo", "Repository", "repo"), field("task", "Task", "text")]},
        research: {label: "Research", help: "", fields: [field("question", "Question", "text")]},
      }},
    });
    setDraft("new", {type: "code", title: "", fields: {question: "left over"}});
    open("#/new");
    await userEvent.selectOptions(await screen.findByLabelText(/^Repository/), "me/app");
    expect(screen.getByPlaceholderText("Sample task")).toBe(screen.getByLabelText("Task"));
    await userEvent.type(screen.getByLabelText("Task"), "Fix it");
    await userEvent.selectOptions(screen.getByLabelText(/^Kind of work/), "bug");
    await userEvent.click(await button("Run now"));
    expect(await screen.findByText(/No answer from the server/)).toBeTruthy();
    expect(getDraft("new")).toMatchObject({fields: {task: "Fix it"}});
    server.routes["POST /tasks"] = {number: 5, message: "Task 5 starts now."};
    await userEvent.click(await button("Run now"));
    expect(await screen.findByText("Task 5 starts now.")).toBeTruthy();
    expect(server.posts().at(-1)?.body).toEqual({type: "code", title: "", effort: "bug", fields: {repo: "me/app", task: "Fix it"}, run_now: true});
    expect(window.location.hash).toBe("#/task/5");
    expect(getDraft("new")).toBeNull();
  });

  test("a new task's repository: from the list, another one, or a new name", async () => {
    const repo = (required = true) => ({id: "repo", label: "Repository", kind: "repo", required, help: "", example: "owner/name"});
    const server = serve({
      "GET /status": status(), "POST /tasks": {number: 5, message: "Queued."}, "GET /tasks/5": detail(),
      "GET /forms": {repos: ["me/app", "me/site"], forms: {
        code: {label: "Code", help: "", fields: [repo()]}, research: {label: "Research", help: "", fields: [repo(false)]},
        "new-repo": {label: "New project", help: "", fields: [repo()]},
      }},
    });
    const select = () => screen.findByLabelText<HTMLSelectElement>(/^Repository/);
    const other = () => screen.queryByRole<HTMLInputElement>("textbox", {name: "Another repository"});

    setDraft("new", {type: "code", title: "", fields: {repo: "me/site"}});
    const listed = open("#/new");
    expect((await select()).value).toBe("me/site");
    expect(other()).toBeNull();
    listed.unmount();

    setDraft("new", {type: "code", title: "", fields: {repo: "bot/tool"}});
    open("#/new");
    expect((await select()).selectedOptions[0]?.text).toBe("Another repository…");
    expect(other()?.value).toBe("bot/tool");

    await userEvent.selectOptions(await select(), "me/app");
    expect(other()).toBeNull();
    expect(getDraft("new")).toMatchObject({fields: {repo: "me/app"}});
    await userEvent.selectOptions(await select(), "Another repository…");
    await userEvent.click(await button("Queue"));
    expect(server.posts()).toHaveLength(0); // it is required
    await userEvent.type(other()!, "me/app2"); // on the way it matches a listed one
    expect(other()?.value).toBe("me/app2");

    await userEvent.click(screen.getByRole("radio", {name: "New project"}));
    const name = await screen.findByRole<HTMLInputElement>("textbox", {name: "Repository"});
    expect(name.value).toBe("me/app2");
    await userEvent.click(screen.getByRole("radio", {name: "Research"}));
    expect((await select()).required).toBe(false);
    expect(other()?.required).toBe(false);
    await userEvent.click(await button("Queue"));
    expect(await screen.findByText("Queued.")).toBeTruthy();
    expect(server.posts()[0]?.body).toMatchObject({type: "research", fields: {repo: "me/app2"}});
  });

  test("the model of a new task and of an open one", async () => {
    const task = {id: "question", label: "Question", kind: "text", required: true, help: "", example: "Why?"};
    const server = serve({
      "GET /status": status(), "POST /tasks": {number: 5, message: "Queued."},
      "GET /forms": {repos: [], forms: {research: {label: "Research", help: "", fields: [task]}}},
      "GET /tasks/5": detail({model: "sonnet", actions: ["set_model"]}),
      "POST /tasks/5/actions": {number: 5, message: "The next run uses Opus."},
    });
    setDraft("new", {type: "research", title: "", fields: {question: "Why?"}});
    open("#/new");
    await userEvent.selectOptions(await screen.findByLabelText(/^Model/), "sonnet");
    await userEvent.click(await button("Queue"));
    expect(await screen.findByText("Queued.")).toBeTruthy();
    expect(server.posts()[0]?.body).toMatchObject({type: "research", model: "sonnet"});
    const select = await screen.findByLabelText<HTMLSelectElement>(/^Model/);
    expect(select.value).toBe("sonnet");
    await userEvent.selectOptions(select, "opus");
    expect(await screen.findByText("The next run uses Opus.")).toBeTruthy();
    expect(server.posts().at(-1)?.body).toEqual({action: "set_model", model: "opus"});
  });

  test("a task: text, message, seen", async () => {
    const server = serve({
      "GET /status": status(), "POST /tasks/5/actions": {number: 5, message: ""}, "POST /tasks/5/messages": fail(409, "Not now."),
      "GET /tasks/5": detail({unread: true, seen: {comment: 4, event: 8}, timeline: [
        {id: "c1", at: "2026-01-05T10:00:00+00:00", who: "Bot", kind: "comment", text: "Done: <b>x</b>", log: ""},
        {id: "e1", at: "2026-01-05T10:00:00+00:00", who: "You", kind: "event", text: "queued it", log: ""}]}),
    });
    open("#/task/5");
    expect(await screen.findByRole("heading", {name: "Fix the login"})).toBeTruthy();
    expect(screen.queryByText("Notes")).toBeNull(); // an empty field
    expect(screen.getByText("Done: <b>x</b>")).toBeTruthy();
    await waitFor(() => expect(server.posts()[0]?.body).toEqual({action: "seen", comment: 4, event: 8}));
    const box = screen.getByLabelText<HTMLTextAreaElement>("Message");
    await userEvent.type(box, "Thanks");
    await userEvent.click(await button("Send"));
    expect(await screen.findByText("Not now.")).toBeTruthy();
    expect([box.value, getDraft("comment:5")]).toEqual(["Thanks", "Thanks"]);
    server.routes["POST /tasks/5/messages"] = {number: 5, message: "Sent."};
    await userEvent.click(await button("Send"));
    expect(await screen.findByText("Sent.")).toBeTruthy();
    expect([box.value, getDraft("comment:5")]).toEqual(["", null]);
    expect(server.posts().filter((p) => p.path.endsWith("actions"))).toHaveLength(1);
  });

  test("the task list has a heading for each section, and no proposals", async () => {
    const one = (number: number, status: Schemas["TaskStatus"]) => task({number, title: `T${number}`, url: `#/task/${number}`, status});
    serve({"GET /status": status(), "GET /tasks": {more: 0, tasks: [
      one(1, "blocked"), one(2, "working"), one(4, "queued"), one(3, "queued"), one(5, "review"), one(6, "idle"), one(7, "proposal")]}});
    open("#/tasks");
    await screen.findByText("6 tasks");
    expect(screen.getAllByRole("heading", {level: 2}).map((h) => h.textContent)).toEqual(
      ["Needs you 1", "Working 1", "Queued 2", "To review 1", "Not queued 1"]);
    expect(within(screen.getByRole("region", {name: "Queued"})).getAllByRole("link").map((a) => a.textContent)).toEqual(["#4 T4", "#3 T3"]);
    expect(screen.queryByText("T7")).toBeNull();
    await userEvent.type(screen.getByLabelText("Search tasks"), "T");
    expect(await screen.findByRole("link", {name: "1 proposal matches too"})).toBeTruthy();
    await userEvent.clear(screen.getByLabelText("Search tasks"));
  });

  test("the conversation: runs in between, the answer being written, then its offer", async () => {
    const say = (id: string, minute: number, who: string, text: string, log = "") =>
      ({id, at: `2026-01-05T10:0${minute}:00Z`, who, kind: "comment" as const, text, log});
    const timeline = [say("c1", 1, "You", "Why two?"), say("c2", 5, "You", "Still there?")];
    const chat = {enabled: true, state: "waiting" as const, log: "", wait: "", offer: "" as const, start: ""};
    const some = {status: "review" as const, actions: ["queue" as const, "run_now" as const, "comment" as const], timeline, runs: [
      {at: "2026-01-05T10:03:00+00:00", label: "First run", outcome: "report", minutes: 2, has_log: true, log: "2026-01-05/i5-1", link: null, needs_you: false, cli: "claude", model: "opus", runner: "local"}]};
    const server = serve({"GET /status": status(), "GET /tasks/5": detail({...some, chat: {...chat, wait: "Everything is paused: lunch."}}),
      "POST /tasks/5/actions": {number: 5, message: "Queued to run now."},
      "GET /runs/2026-01-05/c5-1/activity": {id: "a", offset: 1, cut: false, fresh: true, items: [{at: null, kind: "text", text: "Reading app.py", tool: ""}]}});
    open("#/task/5");
    expect(await screen.findByText("Everything is paused: lunch.")).toBeTruthy();
    const order = [...screen.getByRole("list", {name: "Conversation"}).children].map((li) => li.textContent ?? "");
    expect(["It fails.", "Why two?", "First run", "Still there?"].map((t, i) => order[i]?.includes(t))).toEqual([true, true, true, true]);
    server.routes["GET /tasks/5"] = detail({...some, chat: {...chat, state: "running", log: "2026-01-05/c5-1"}});
    const now = (await screen.findByText("Writing an answer…", {}, {timeout: 4000})).closest("section");
    await userEvent.click(within(now as HTMLElement).getByRole("button", {name: "Activity"}));
    expect(await screen.findByText("Reading app.py")).toBeTruthy();
    server.routes["GET /tasks/5"] = detail({...some, chat: {...chat, state: "idle", offer: "run_now"},
      timeline: [...timeline, say("c3", 6, "Bot", "Shall I?", "2026-01-05/c5-1")]});
    await userEvent.click(await screen.findByRole("button", {name: "Start work"}, {timeout: 4000}));
    expect(await screen.findByText("Queued to run now.")).toBeTruthy();
    expect(server.posts().at(-1)?.body).toEqual({action: "run_now"});
  }, 15_000);

  test("a message or the whole conversation can be copied", async () => {
    const copied: string[] = [];
    let works = true;
    document.execCommand = () => { // jsdom has none
      const box = document.activeElement as HTMLTextAreaElement;
      copied.push(box.value.slice(box.selectionStart, box.selectionEnd));
      return works;
    };
    const at = "2026-01-05T10:00:00Z";
    serve({"GET /status": status(), "GET /tasks/5": detail({timeline: [
      {id: "c1", at, who: "Bot", kind: "comment", text: "Use **two**.", log: ""},
      {id: "e1", at, who: "You", kind: "event", text: "queued it", log: ""}]})});
    open("#/task/5");
    const one = await button(/^Copy the message from Bot/);
    await userEvent.click(one);
    expect([copied[0], one.textContent, document.activeElement]).toEqual(["Use **two**.", "Copied", one]);
    await userEvent.click(await button("Copy the request"));
    expect(copied[1]).toContain("It **fails**.");
    expect(copied[1]).not.toContain("_No response_");
    works = false;
    const all = await button("Copy conversation");
    await userEvent.click(all);
    expect(all.textContent).toBe("Not copied");
    const parts = ["# Fix the login", "It **fails**.", "**Bot**", "Use **two**."].map((t) => copied[2]?.indexOf(t) ?? -1);
    expect(parts).toEqual([...parts].sort((a, b) => a - b));
    expect(parts).not.toContain(-1);
    expect(copied[2]).not.toContain("queued it");
    expect(document.querySelector("body > textarea")).toBeNull();
  });

  test("work that a message asked for can be undone", async () => {
    const chat = {enabled: true, state: "idle" as const, log: "", wait: "", offer: "" as const, start: "Starting work."};
    const server = serve({"GET /status": status(), "GET /tasks/5": detail({chat, actions: ["comment", "undo_start"]}),
      "POST /tasks/5/actions": {number: 5, message: "Undone. No work starts."}});
    open("#/task/5");
    expect(await screen.findByText("Starting work.")).toBeTruthy();
    server.routes["GET /tasks/5"] = detail({chat: {...chat, start: ""}});
    await userEvent.click(await button("Undo"));
    expect(await screen.findByText("Undone. No work starts.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({action: "undo_start"});
    expect(screen.queryByRole("button", {name: "Undo"})).toBeNull();
  });

  test("without the chat a message is a comment", async () => {
    serve({"GET /status": status(), "GET /tasks/5": detail({chat: {enabled: false, state: "idle", log: "", wait: "", offer: "", start: ""}})});
    open("#/task/5");
    expect(await button("Comment")).toBeTruthy();
  });

  test("editing keeps the version you started from", async () => {
    const server = serve({"GET /status": status(), "GET /tasks/5": detail(), "PATCH /tasks/5": {number: 5, message: "Saved."}});
    open("#/task/5");
    await userEvent.click(await button("Edit"));
    const title = screen.getByLabelText("Title");
    await userEvent.clear(title);
    await userEvent.type(title, "Better");
    server.routes["GET /tasks/5"] = detail({version: 4, title: "Changed elsewhere"});
    await userEvent.click(await button("Save"));
    expect(await screen.findByText("Saved.")).toBeTruthy();
    expect(server.posts()[0]?.body).toMatchObject({title: "Better", version: 3});
    expect(getDraft("edit:5")).toBeNull();
  });

  test("a held commit is approved by its hash", async () => {
    const server = serve({"GET /status": status(), "POST /tasks/5/actions": {number: 5, message: "Pushing it."},
      "GET /tasks/5": detail({status: "approve", actions: ["approve_push", "queue"],
        held: {sha: "abc123", repo: "me/app", branch: "agent/x", files: [".github/workflows/ci.yml"], tests_ok: false}})});
    open("#/task/5");
    expect(await button("Continue")).toBeTruthy();
    await userEvent.click(await button("Approve this commit"));
    expect(await screen.findByText("Pushing it.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({action: "approve_push", sha: "abc123"});
  });

  test("a plan is approved by its hash, and opens the task it became", async () => {
    const server = serve({"GET /status": status(), "POST /tasks/5/actions": {number: 9, message: "Approved. Task 9 carries out the plan."},
      "GET /tasks/5": detail({type: "plan", effort: "plan", status: "review", actions: ["approve_plan", "queue", "comment"],
        plan: {sha: "abc123", text: "## Steps\n\n<b>Do it</b>"}}), "GET /tasks/9": detail({number: 9, title: "The work"})});
    open("#/task/5");
    expect(await screen.findByText("Plan ready")).toBeTruthy();
    expect(screen.getByText(/<b>Do it<\/b>/)).toBeTruthy();
    await userEvent.selectOptions(screen.getByLabelText(/Kind of work/), "bug");
    await userEvent.click(await button("Approve plan"));
    expect(await screen.findByText("The work")).toBeTruthy();
    expect(await screen.findByText("Approved. Task 9 carries out the plan.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({action: "approve_plan", sha: "abc123", effort: "bug", model: "", runner: "", run_now: false});
  });

  test("a refused address is allowed", async () => {
    const address = {id: 3, address: "docs.example.com", private: false, status: "open", asked_at: "2026-12-20T10:00:00Z",
      urls: [], choices: ["task", "repo", "all", "ignore"]} as const;
    const server = serve({"GET /status": status(), "POST /tasks/5/addresses": {number: 5, message: "Allowed for this task."},
      "GET /tasks/5": detail({repo: "me/app", addresses: [{...address, urls: [], choices: [...address.choices]},
        {...address, id: 4, address: "nas.example.lan", private: true, urls: [], choices: ["ignore"]},
        {...address, id: 5, address: "old.example.com", status: "allowed", urls: [], choices: ["undo"]}]})});
    open("#/task/5");
    const card = await screen.findByRole("group", {name: "docs.example.com"});
    expect(within(card).getByRole("button", {name: "Always for me/app"})).toBeTruthy();
    expect(within(screen.getByRole("group", {name: "nas.example.lan"})).getAllByRole("button")).toHaveLength(1);
    expect(screen.getByText("Decided (1)")).toBeTruthy();
    await userEvent.click(within(card).getByRole("button", {name: "Allow for this task"}));
    expect(await screen.findByText("Allowed for this task.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({id: 3, choice: "task"});
  });

  test("only one page of a refused address is allowed", async () => {
    const server = serve({"GET /status": status(), "POST /tasks/5/addresses": {number: 5, message: "Allowed for this task."},
      "GET /tasks/5": detail({repo: "me/app", addresses: [{id: 3, address: "docs.example.com", private: false, status: "open",
        asked_at: "2026-12-20T10:00:00Z", choices: ["page", "task", "ignore"], urls: [
          {method: "GET", url: "https://docs.example.com/a/b?q=1", cut: false, rule: "read:docs.example.com/a/b"},
          {method: "GET", url: "https://docs.example.com/long", cut: true, rule: ""}]}]})});
    open("#/task/5");
    expect(await screen.findByText("GET https://docs.example.com/a/b?q=1")).toBeTruthy();
    expect(screen.getByText("GET https://docs.example.com/long…")).toBeTruthy();
    expect(within(screen.getByRole("group", {name: "docs.example.com"})).getAllByRole("button")).toHaveLength(2);
    await userEvent.click(await button("Allow only this page"));
    expect(await screen.findByText("Allowed for this task.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({id: 3, choice: "page", rule: "read:docs.example.com/a/b"});
  });

  test("a task that isn't there", async () => {
    serve({"GET /status": status(), "GET /tasks/5": fail(404, "There is no task 5.")});
    open("#/task/5");
    expect(await screen.findByText("There is no task 5.")).toBeTruthy();
  });

  test("merging a PR that isn't ready asks first, for the commit you saw", async () => {
    const server = serve({"GET /status": status(), "POST /prs/me/app/7/actions": {message: "Asked."},
      "GET /prs/me/app/7": pr({group: "need", summary: "**CI** failed"})});
    open("#/pr/me/app/7");
    await userEvent.click(await button("Merge"));
    expect(server.posts()).toHaveLength(0);
    expect(screen.getByText("CI failed")).toBeTruthy();
    await userEvent.click(await button("Merge anyway"));
    expect(await screen.findByText("Asked.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({action: "merge", sha: "c0ffee", force: true});
  });

  test("Settings lists the agent CLIs, and can hold one back", async () => {
    const other = cli({name: "codex", label: "Codex", tested: false, state: "cooldown", until: "2099-01-05T10:00:00+00:00",
      reason: "session usage limit", auth: "api_key", cap: 5, spent: 1.25});
    const said = {message: "Claude is paused."};
    const server = serve({"GET /status": status({clis: [cli(), other]}), "POST /clis/claude/pause": said,
      "POST /clis/codex/clear-cooldown": said});
    open("#/settings");
    const row = within(await screen.findByRole("listitem", {name: "Codex"}));
    expect(row.getByText("Experimental")).toBeTruthy();
    expect(row.getByText(/^Session usage limit, until/)).toBeTruthy();
    expect(row.getByText("$1.25 of $5.00 spent today")).toBeTruthy();
    await userEvent.click(row.getByRole("button", {name: "Clear cooldown"}));
    await userEvent.click(await button("Pause Claude"));
    expect(await screen.findByText("Claude is paused.")).toBeTruthy();
    expect(server.posts().map((p) => p.path)).toEqual(["/clis/codex/clear-cooldown", "/clis/claude/pause"]);
  });

  test("Settings shows a CLI with the owner's own model server", async () => {
    serve({"GET /status": status({clis: [cli({name: "opencode", label: "OpenCode", state: "server", auth: "none", work: ["lint-fix", "docs-drift"]})]})});
    open("#/settings");
    const row = within(await screen.findByRole("listitem", {name: "OpenCode"}));
    expect(row.getByText("Its model server doesn't answer")).toBeTruthy();
    expect(row.getByText("your own model server")).toBeTruthy();
    expect(row.getByText(/^Only for: lint-fix, docs-drift\./)).toBeTruthy();
  });

  test("Settings turns a CLI on and off, and says what follows", async () => {
    const codex = cli({name: "codex", label: "Codex", state: "off"});
    const claude = cli({state: "off", switched: true, note: "While it is off, messages wait."});
    const said = {message: "Codex is on."};
    const server = serve({"GET /status": status({clis: [cli({name: "agy", label: "agy"}), codex, claude]}), "POST /clis/codex/turn-on": said,
      "POST /clis/agy/turn-off": said, "POST /clis/claude/use-config": said});
    open("#/settings");
    const row = async (name: string) => within(await screen.findByRole("listitem", {name}));
    expect((await row("Codex")).getByText("Off in config.toml")).toBeTruthy();
    expect((await row("Codex")).queryByText("Use config.toml")).toBeNull();
    expect((await row("Claude")).getByText("Off")).toBeTruthy();
    expect((await row("Claude")).getByText("While it is off, messages wait.")).toBeTruthy();
    await userEvent.click(await button("Turn Codex on"));
    expect(await screen.findByText("Codex is on.")).toBeTruthy();
    await userEvent.click(await button("Turn agy off"));
    await userEvent.click(await button("Use config.toml for Claude"));
    expect(server.posts().map((p) => p.path)).toEqual(["/clis/codex/turn-on", "/clis/agy/turn-off", "/clis/claude/use-config"]);
  });

  test("Settings tests a CLI on every runner, and says what to do where it failed", async () => {
    const none = {at: "", text: "", hint: "", command: ""}, at = "2026-01-05T10:00:00+00:00";
    const off = cli({name: "codex", label: "Codex", state: "off", tests: [{...none, runner: "local", state: "works", at},
      {runner: "big-pc", state: "failed", at, text: "Codex needs a new login.", hint: "Run this there:", command: "/home/x/app/agentdiner login codex"}]});
    const server = serve({"GET /status": status({clis: [off], runners: [runner(), runner({name: "big-pc"})]}),
      "POST /clis/codex/test": {message: "Each runner tries Codex."}});
    open("#/settings");
    const tests = within(await screen.findByRole("list", {name: "Tests of Codex"}));
    expect(tests.getByText(/^Works, tested/)).toBeTruthy();
    expect(tests.getByText("/home/x/app/agentdiner login codex")).toBeTruthy();
    expect(tests.getByRole("button", {name: "Copy the command for: Codex on big-pc"})).toBeTruthy();
    await userEvent.click(await button("Test Codex on all runners"));
    expect(server.posts().map((p) => p.path)).toEqual(["/clis/codex/test"]);
  });

  test("a test that waits for an offline runner doesn't hold up a new one", async () => {
    const waits = {runner: "mac", state: "waiting" as const, at: "2026-01-05T10:00:00+00:00", text: "", hint: "", command: ""};
    const tests = [{...waits, runner: "local", state: "failed" as const}, waits];
    const runners = (state: "offline" | "ready") => status({clis: [cli({name: "codex", label: "Codex", tests})],
      runners: [runner(), runner({name: "mac", state})]});
    const server = serve({"GET /status": runners("offline"), "POST /clis/codex/test": {message: "Each runner tries Codex."}});
    open("#/settings");
    await userEvent.click(await button("Test Codex on all runners"));
    expect(server.posts().map((p) => p.path)).toEqual(["/clis/codex/test"]);
    cleanup();
    serve({"GET /status": runners("ready")});
    open("#/settings");
    expect((await button("Test Codex on all runners")).hasAttribute("disabled")).toBe(true);
  });

  test("a runner's problems are in Settings with the fix, and Home says that it needs you", async () => {
    const problem = {id: "disk", cli: "", text: "1 GB free for the agent's image", hint: "Free some space", command: ""};
    const offline = {...problem, id: "offline", text: "It doesn't answer."};
    serve({"GET /status": status({runners: [runner({problems: [problem]}), runner({name: "mac", state: "offline", problems: [offline]})]})});
    open("#/");
    expect(await screen.findByRole("link", {name: "This server needs you"})).toBeTruthy();
    expect(screen.queryByText("Runner mac needs you")).toBeNull();
    await userEvent.click(screen.getByRole("link", {name: "This server needs you"}));
    expect(within(await screen.findByRole("listitem", {name: "This server"})).getByText("Free some space")).toBeTruthy();
    expect(screen.getByText("It doesn't answer.")).toBeTruthy();
    const guides = screen.getAllByRole<HTMLAnchorElement>("link", {name: "More about this problem"}).map((l) => l.href);
    expect(guides.map((url) => url.replace(/.*\/docs\//, ""))).toEqual(["guides/fix-a-runner.md#disk", "guides/fix-a-runner.md#offline"]);
  });

  test("Settings lists the runners, and can pause one", async () => {
    const big = runner({name: "big-pc", state: "offline", seen: "2026-01-05T10:00:00+00:00"});
    const server = serve({"GET /status": status({runners: [big, runner({state: "paused"})]}),
      "POST /runners/big-pc/pause": {message: "big-pc is paused."}, "POST /runners/local/resume": {message: "local is resumed."}});
    open("#/settings");
    const row = within(await screen.findByRole("listitem", {name: "big-pc"}));
    expect(row.getByText(/^Offline, last seen/)).toBeTruthy();
    await userEvent.click(row.getByRole("button", {name: "Pause big-pc"}));
    await userEvent.click(await button("Resume This server"));
    expect(server.posts().map((p) => p.path)).toEqual(["/runners/big-pc/pause", "/runners/local/resume"]);
  });

  test("Settings adds a runner, moves it up and removes it", async () => {
    const server = serve({"GET /status": status({runners: [runner()]}),
      "POST /runners": () => ({status: 201, data: {name: "big-pc", code: "abc.def", message: "The code works once."}}),
      "PATCH /runners": {message: "big-pc picks first now."}, "DELETE /runners/big-pc": {message: "big-pc can't connect any more."}});
    open("#/settings");
    await userEvent.type(await screen.findByLabelText(/^Runner's name/), "big-pc");
    server.routes["GET /status"] = status({runners: [runner(), runner({name: "big-pc", state: "offline"})], runner_order_set: true});
    await userEvent.click(await button("Get a join code"));
    expect((await screen.findByLabelText<HTMLInputElement>("Join code")).value).toBe("app/agentdiner worker join abc.def");
    await userEvent.click(await button("Done"));
    expect(screen.queryByLabelText("Join code")).toBeNull();
    await userEvent.click(await button("Move big-pc up"));
    await userEvent.click(await button("Use the default order"));
    expect(screen.queryByRole("button", {name: "Remove This server"})).toBeNull();
    await userEvent.click(await button("Remove big-pc"));
    await userEvent.click(await button("Remove it"));
    expect(server.posts().map((p) => [p.method, p.path, p.body])).toEqual([["POST", "/runners", {name: "big-pc"}],
      ["PATCH", "/runners", {order: ["big-pc", "local"]}], ["PATCH", "/runners", {order: null}], ["DELETE", "/runners/big-pc", undefined]]);
  });

  test("Home shows what each runner works on, and which did a task", async () => {
    const at = {number: 7, effort: "bug" as const, url: "#/task/7", repo: "me/app", started: new Date().toISOString(), cli: "", model: "", runner: "big-pc"};
    const big = runner({name: "big-pc", state: "working", task: {...at, id: "i7", task_kind: "code", label: "#7 Speed it up", log: "2026-01-05/i7"}});
    const recent = [{id: "i1", task_kind: "code", effort: "bug" as const, label: "Fix it", repo: "me/app", url: "", log: "2026-01-05/i1",
      at: "2026-01-05T10:00:00Z", kind: "task_finished" as const, outcome: "review", minutes: 5, link: "", has_log: false, needs_you: false, cli: "", model: "", runner: "local"}];
    serve({"GET /status": status({runners: [big, runner()], recent})});
    open("#/");
    expect(await screen.findByRole("heading", {name: "Working on big-pc"})).toBeTruthy();
    expect(screen.getByRole("heading", {name: /^Live activity on big-pc/})).toBeTruthy();
    expect(screen.getAllByText("#7 Speed it up")).toHaveLength(2);
    expect(screen.getAllByText("This server")).toHaveLength(2); // in the list of runners, and who did the last task
  });

  test("a task for a runner that is off can go to any runner", async () => {
    const runners = [runner({name: "big-pc", state: "offline"}), runner()];
    const server = serve({"GET /status": status({runners}), "GET /tasks/5": detail({runner: "big-pc", actions: ["set_runner"]}),
      "POST /tasks/5/actions": {number: 5, message: "Any runner may work on this task."}});
    open("#/task/5");
    expect(await screen.findByText("Waiting for big-pc (offline)")).toBeTruthy();
    await userEvent.click(await button("Run on any runner"));
    expect(server.posts()[0]?.body).toEqual({action: "set_runner", runner: ""});
    await userEvent.click(screen.getByText("More"));
    await userEvent.selectOptions(screen.getByLabelText(/^Runner/), "local");
    expect(server.posts().at(-1)?.body).toEqual({action: "set_runner", runner: "local"});
  });

  test("Home names the CLI and the model, also if there is only one CLI", async () => {
    const recent = [{id: "i1", task_kind: "code", effort: "bug" as const, label: "Fix it", repo: "me/app", url: "", log: "2026-01-05/i1",
      at: "2026-01-05T10:00:00Z", kind: "task_finished" as const, outcome: "review", minutes: 5, link: "", has_log: false, needs_you: false, cli: "codex", model: "gpt-x", runner: "local"}];
    const server = serve({"GET /status": status({recent, clis: [cli(), cli({name: "codex", label: "Codex"})]})});
    const first = open("#/");
    expect(await screen.findByText("Codex · gpt-x")).toBeTruthy();
    first.unmount();
    server.routes["GET /status"] = status({recent, mode: "cooldown", cooldown: {cli: "Claude", until: "", reason: "paused"}, clis: [cli({state: "paused"})]});
    open("#/");
    expect(await screen.findByText("Claude is paused")).toBeTruthy();
    expect(screen.getByText("codex · gpt-x")).toBeTruthy();
    expect(screen.queryByRole("button", {name: "Clear cooldown"})).toBeNull();
  });

  test("tokens: made, shown once, revoked", async () => {
    const made = {id: "a1", name: "widget", scopes: ["status:read"], created: "2026-01-05T10:00:00+00:00", last_used: null};
    const scopes = {"status:read": "What the runner is doing.", "tasks:read": "Tasks."};
    const server = serve({"GET /status": status({store: "github"}), "GET /tokens": {tokens: [], scopes},
      "POST /tokens": {...made, token: "cq_secret"}, "DELETE /tokens/a1": {message: "Revoked."}});
    open("#/settings");
    await userEvent.type(await screen.findByLabelText(/^Name/), "widget");
    await userEvent.click(await button("Create token"));
    expect(await screen.findByText("Choose what the token may read.")).toBeTruthy();
    server.routes["GET /tokens"] = {tokens: [made], scopes};
    await userEvent.click(screen.getByRole("checkbox", {name: /What the runner is doing/}));
    await userEvent.click(await button("Create token"));
    expect((await screen.findByLabelText<HTMLInputElement>("Token")).value).toBe("cq_secret");
    await userEvent.click(await button("Done"));
    expect(screen.queryByLabelText("Token")).toBeNull();
    await userEvent.click(await button("Revoke"));
    await userEvent.click(await button("Revoke it"));
    expect(await screen.findByText("Revoked.")).toBeTruthy();
    expect(server.posts().map((p) => p.method)).toEqual(["POST", "DELETE"]);
  });

  test("MCP servers: added, changed without its secret, removed", async () => {
    const made = {name: "docs", type: "http", url: "https://mcp.example/x", command: null, repos: [], tasks: true, chat: false, tools: [],
      enabled: true, values: ["Authorization"], sign_in: null, last: null, built_in: false, paused_until: null};
    const server = serve({"GET /status": status(), "GET /mcp-servers": {servers: [], repos: ["me/app", "me/site"], problem: null},
      "POST /mcp-servers": made, "PATCH /mcp-servers/docs": made, "DELETE /mcp-servers/docs": {message: "Removed."}});
    open("#/settings");
    await userEvent.click(await button("Add a server"));
    await userEvent.type(screen.getAllByLabelText(/^Name/)[0]!, "docs"); // the second is the new token's
    await userEvent.type(screen.getByLabelText(/^Address/), "https://mcp.example/x");
    await userEvent.click(await button("Add a header"));
    await userEvent.type(screen.getByLabelText("Name of the header"), "Authorization");
    const secret = screen.getByLabelText<HTMLInputElement>("Value of the header");
    expect(secret.type).toBe("password");
    await userEvent.type(secret, "Bearer abc");
    await userEvent.click(screen.getByRole("checkbox", {name: /All repos/}));
    await userEvent.click(await button("Save"));
    expect(await screen.findByText("Choose at least one repo, or all of them.")).toBeTruthy();
    expect(server.posts()).toEqual([]);
    await userEvent.click(screen.getByRole("checkbox", {name: "me/app"}));
    server.routes["GET /mcp-servers"] = {servers: [{...made, last: {status: "failed", at: "2026-01-05T10:00:00+00:00"}}], repos: ["me/app"], problem: null};
    await userEvent.click(await button("Save"));
    expect(await screen.findByText("docs is saved.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({name: "docs", type: "http", url: "https://mcp.example/x", repos: ["me/app"],
      values: {Authorization: "Bearer abc"}, tasks: true, chat: true, tools: []});
    expect(await screen.findByText(/didn't connect \(failed\)/)).toBeTruthy();

    await userEvent.click(await button("Edit"));
    await userEvent.type(screen.getByLabelText(/^Tools/), "search, read");
    await userEvent.click(await button("Save"));
    expect(server.posts()[1]?.body).toEqual({url: "https://mcp.example/x", repos: [], values: {}, tasks: true, chat: false,
      tools: ["search", "read"]});
    await userEvent.click(await button("Turn off"));
    expect(server.posts()[2]?.body).toEqual({enabled: false});
    await userEvent.click(await button("Remove"));
    await userEvent.click(await button("Remove it"));
    expect(await screen.findByText("Removed.")).toBeTruthy();
    expect(server.posts().map((p) => p.method)).toEqual(["POST", "PATCH", "PATCH", "DELETE"]);
  });

  test("MCP servers: a built-in one at its limit", async () => {
    const made = {name: "context7", type: "http", url: "https://mcp.example/x", command: null, repos: [], tasks: true, chat: true, tools: [],
      enabled: true, values: [], sign_in: null, last: null, built_in: true, paused_until: "2026-01-05T10:00:00+00:00"};
    const server = serve({"GET /status": status(), "GET /mcp-servers": {servers: [made], repos: [], problem: null},
      "PATCH /mcp-servers/context7": made});
    open("#/settings");
    expect(await screen.findByText("built in")).toBeTruthy();
    expect(screen.getByText(/^usage limit reached, paused until /)).toBeTruthy();
    expect(screen.queryByRole("button", {name: "Remove"})).toBeNull();
    await userEvent.click(await button("Edit"));
    expect(screen.getByLabelText<HTMLInputElement>(/^Address/).readOnly).toBe(true);
    await userEvent.click(await button("Save"));
    expect(await screen.findByText("context7 is saved.")).toBeTruthy();
    expect(server.posts()[0]?.body).toEqual({repos: [], values: {}, tasks: true, chat: true, tools: []});
  });

  test("MCP servers: signing in with fewer permissions, and out", async () => {
    const made = {name: "docs", type: "http", url: "https://mcp.example/x", command: null, repos: [], tasks: true, chat: false, tools: [],
      enabled: true, values: [], sign_in: {state: "needed", service: null, scopes: []}, last: null, built_in: false, paused_until: null};
    const signedIn = {...made, sign_in: {state: "signed_in", service: "login.example", scopes: ["read"]}};
    const begun = {link: "https://login.example/a?state=1", service: "login.example", scopes: ["read", "write"], offered: ["read", "write"],
      needs_client: null};
    const server = serve({"GET /status": status(), "GET /mcp-servers": {servers: [made], repos: [], problem: null},
      "POST /mcp-servers/docs/sign-in": {...begun, link: null, service: null, scopes: [], offered: [], needs_client: "Make an app there."},
      "POST /mcp-servers/docs/sign-in/finish": signedIn, "DELETE /mcp-servers/docs/sign-in": made});
    open("#/settings");
    expect(await screen.findByText("needs a sign-in")).toBeTruthy();
    await userEvent.click(await button("Sign in to docs"));
    await userEvent.click(await button("Get the link"));
    await userEvent.type(await screen.findByLabelText("Client ID"), "mine");
    expect(screen.getByLabelText<HTMLInputElement>(/^Client secret/).type).toBe("password");
    server.routes["POST /mcp-servers/docs/sign-in"] = begun;
    await userEvent.click(await button("Get the link"));
    expect((await screen.findByRole("link", {name: "Sign in at login.example"})).getAttribute("href")).toBe(begun.link);
    await userEvent.click(screen.getByRole("checkbox", {name: "write"}));
    expect(screen.queryByRole("link", {name: "Sign in at login.example"})).toBeNull(); // it asks for too much
    server.routes["POST /mcp-servers/docs/sign-in"] = {...begun, scopes: ["read"]};
    await userEvent.click(await button("Update the link"));
    const pasted = "http://localhost:18090/callback?code=c&state=1";
    await userEvent.type(await screen.findByLabelText("Address of the page that didn't load"), pasted);
    server.routes["GET /mcp-servers"] = {servers: [signedIn], repos: [], problem: null};
    await userEvent.click(await button("Finish"));
    expect(await screen.findByText("Signed in to docs.")).toBeTruthy();
    expect(await screen.findByText("signed in at login.example (read)")).toBeTruthy();
    expect(screen.queryByDisplayValue(pasted)).toBeNull();
    await userEvent.click(await button("Sign out of docs"));
    expect(server.posts().map((p) => p.body)).toEqual([{}, {client_id: "mine", client_secret: ""}, {scopes: ["read"]}, {address: pasted},
      undefined]);
  });

  test("MCP servers: secrets that can't be read are cleared only after a second click", async () => {
    const server = serve({"GET /status": status(), "GET /mcp-servers": {servers: [], repos: [], problem: "It can't be decrypted."},
      "POST /mcp-servers/clear-secrets": {message: "Cleared."}});
    open("#/settings");
    expect(await screen.findByText("It can't be decrypted.")).toBeTruthy();
    await userEvent.click(await button("Clear the secrets"));
    expect(server.posts()).toEqual([]);
    await userEvent.click(await button("Clear them"));
    expect(await screen.findByText("Cleared.")).toBeTruthy();
  });

  test("metrics: totals, charts with a table each, another period", async () => {
    const server = serve({"GET /status": status({store: "github"}), "GET /metrics": metrics()});
    open("#/");
    await userEvent.click((await screen.findAllByRole("link", {name: "Metrics"}))[0]!);
    expect((await screen.findByText("Tasks finished")).parentElement?.textContent).toBe("Tasks finished12Up 3 from the 30 days before");
    expect(screen.getByText("Agent time", {selector: ".tile span"}).parentElement?.textContent).toContain("5 hDown 30 min from");
    expect(screen.getByText("$41.50").parentElement?.textContent).toBe("Estimated cost$41.50"); // nothing to compare with
    expect(screen.getByText(/On average 3.5/)).toBeTruthy();

    act(() => screen.getByRole("img", {name: "Tasks finished per session"}).focus());
    expect(screen.getByText("Limit used").parentElement?.textContent).toBe("97%Limit used");
    await userEvent.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(screen.getByText("Limit used").parentElement?.textContent).toBe("40%Limit used");

    await userEvent.click(await button("Show as table: Weekly usage"));
    expect(within(screen.getByRole("table", {name: "Weekly usage"})).getByText("62%")).toBeTruthy();
    expect(within(screen.getByRole("table", {name: "Repos"})).getByText("No repo")).toBeTruthy();
    expect(within(screen.getByRole("table", {name: "Session burns"})).getByText("30% → 97%")).toBeTruthy();
    expect(screen.getByRole("img", {name: "Bug fix: PR 7, Done without a PR 2, Needs you 1, Failed 2"})).toBeTruthy();

    expect(screen.getAllByRole("link", {name: "API list prices"})[0]!.getAttribute("href")).toBe("https://platform.claude.com/docs/en/about-claude/pricing");
    expect(screen.getByRole("img", {name: "Bug fix: Median 24 min"})).toBeTruthy();
    await userEvent.click(await button("Show as table: Time per run"));
    expect(within(screen.getByRole("table", {name: "Time per run"})).getByText("1 h 10 min")).toBeTruthy();
    expect(screen.getByText(/Of the 6 that ended, 5 were merged \(83%\). Half of the merges came within 5 h/)).toBeTruthy();
    expect(screen.getByRole("img", {name: "Its own proposals: Merged 2, Still open 1"})).toBeTruthy();
    expect(screen.getByText("Run, typically 25 h 0 min after the proposal").parentElement?.textContent).toMatch(/proposal3$/);
    expect(screen.getByText("Not merged: 4 waiting for a run, 1 closed without a run, 1 with an open PR.")).toBeTruthy();
    expect(screen.getByText(/1 more is for you to do/)).toBeTruthy();

    expect(screen.getByText(/3 of 12 finished tasks \(25%\) stopped/).textContent).toMatch(/1.3 h of agent time and \$9.50. In the 30 days before: 11%/);
    const problems = within(screen.getByRole("table", {name: "Problem points"}));
    expect(problems.getByRole("link", {name: "#5 Fix the login"}).getAttribute("href")).toBe("#/task/5");
    expect(problems.getByText("Had a question for you").closest("tr")!.textContent).toBe("Had a question for you1–20 min–maint:deps");
    expect(screen.getByRole("img", {name: "Results over time"})).toBeTruthy();
    expect(screen.getByRole("img", {name: "Failing checks: Times 3"})).toBeTruthy();
    expect(screen.getByText(/Of the 5 merged PRs opened in this period, 3 \(60%\) needed none/)).toBeTruthy();
    expect(screen.getByRole("img", {name: "Nothing found: Reviews 3"})).toBeTruthy();
    expect(within(screen.getByRole("table", {name: "Results per model"})).getByText("$3.00")).toBeTruthy();

    await userEvent.click(await button("90 days"));
    await waitFor(() => expect(server.asked.filter((a) => a.path === "/metrics").at(-1)?.query).toEqual({days: "90"}));
  });

  test("metrics: the tools that agents couldn't use", async () => {
    const server = serve({"GET /status": status(), "GET /metrics": metrics()});
    const {unmount} = open("#/metrics");
    const table = within(await screen.findByRole("table", {name: "Tools agents couldn't use"}));
    expect(table.getByText("uvx actionlint").closest("tr")!.textContent).toBe("uvx actionlintNot allowed46me/app, me/site#5 Fix the login");
    expect(table.getByText("psql").closest("tr")!.textContent).toMatch(/^psqlNot installed12me\/app.+/);
    expect(screen.getByText(/To allow it, add it to the repo's/)).toBeTruthy();
    expect(screen.getByText(/it isn't in the agent's image/)).toBeTruthy();
    unmount();
    const [refused] = metrics().tools!;
    server.routes["GET /metrics"] = metrics({tools: [{...refused!, tool: ""}]});
    const second = open("#/metrics");
    expect(await screen.findByText("Not clear which")).toBeTruthy();
    expect(screen.queryByText(/it isn't in the agent's image/)).toBeNull();
    second.unmount();
    server.routes["GET /metrics"] = metrics({tools: null}); // the runner is still an older version
    open("#/metrics");
    expect(await screen.findByText("Problem points")).toBeTruthy();
    expect(screen.queryByText("Tools agents couldn't use")).toBeNull();
  });

  test("metrics: the addresses that agents asked for, and adding one to the settings", async () => {
    const rules = {repos: ["me/app", "me/site"], requests: [] as Schemas["EgressRequest"][]};
    const server = serve({"GET /status": status(), "GET /metrics": metrics(), "GET /egress/rules": rules,
      "POST /egress/rules": {message: "Opening a pull request on the settings repo."}});
    const {unmount} = open("#/metrics");
    const table = within(await screen.findByRole("table", {name: "Addresses agents asked for"}));
    expect(screen.getByText(/2 not on the list of what a run may reach, 1 on it/)).toBeTruthy();
    expect(table.getByText("nas.example.com:8080").closest("tr")!.textContent).toMatch(/^nas.example.com:8080 private network12 \(2 failed\)–Jan \d$/);
    expect(table.queryByText("pypi.org")).toBeNull();
    await userEvent.click(await button("Show those on the list"));
    expect(table.getByText("pypi.org").closest("tr")!.textContent).toMatch(/^pypi.orgYes540me/);

    await userEvent.click(await button("Add cdn.example.com to config"));
    expect(screen.queryByRole("button", {name: "Add nas.example.com:8080 to config"})).toBeNull();
    const rule = screen.getByLabelText(/^Rule/);
    expect((screen.getByLabelText("For") as HTMLSelectElement).value).toBe("me/app");
    await userEvent.clear(rule);
    await userEvent.type(rule, ".example.com");
    await userEvent.selectOptions(screen.getByLabelText("For"), "All repos");
    const now = new Date().toISOString();
    server.routes["GET /egress/rules"] = {...rules, requests: [
      {repo: "", rule: ".example.com", status: "done", message: "PR opened. Merge it on GitHub.", url: "https://github.com/me/queue/pull/3", created_at: now}]};
    await userEvent.click(await button("Open pull request"));
    expect(server.asked.find((a) => a.method === "POST")?.body).toEqual({repo: "", rule: ".example.com"});
    expect((await screen.findByText("Pull request")).getAttribute("href")).toBe("https://github.com/me/queue/pull/3");
    expect(screen.queryByLabelText(/^Rule/)).toBeNull();
    unmount();
    server.routes["GET /metrics"] = metrics({addresses: null}); // the runner is still an older version
    open("#/metrics");
    expect(await screen.findByText("Problem points")).toBeTruthy();
    expect(screen.queryByText("Addresses agents asked for")).toBeNull();
  });

  test("metrics without the weekly limit, and before the first run", async () => {
    const [week] = metrics().weeks;
    const server = serve({"GET /status": status(), "GET /metrics": metrics({weeks: [{...week!, used: null, points: []}], before: null})});
    const {unmount} = open("#/metrics");
    expect(await screen.findByText(/hasn't reported the weekly limit/)).toBeTruthy();
    expect(screen.getByRole("img", {name: "Estimated cost per week"})).toBeTruthy();
    unmount();
    server.routes["GET /metrics"] = metrics({since: null});
    open("#/metrics");
    expect(await screen.findByText(/Nothing is recorded yet/)).toBeTruthy();
  });

  test("metrics before the PRs are read, and with none", async () => {
    const server = serve({"GET /status": status(), "GET /metrics": metrics({prs: null, proposals: null, run_times: []})});
    const {unmount} = open("#/metrics");
    expect(await screen.findAllByText(/Not read yet/)).toHaveLength(2);
    expect(screen.queryByText("Time per run")).toBeNull();
    unmount();
    const none = {waiting: 0, dropped: 0, no_pr: 0, open: 0, closed: 0, merged: 0, needs_user: 0, to_run: null, to_pr: null, to_merge: null};
    server.routes["GET /metrics"] = metrics({prs: {sources: [], to_merge: null}, proposals: none});
    open("#/metrics");
    expect(await screen.findByText("None were opened in this period.")).toBeTruthy();
    expect(screen.getByText("Nothing was proposed in this period.")).toBeTruthy();
  });

  test("signing out deletes unsent texts", async () => {
    serve({"GET /status": status(), "GET /tokens": {tokens: [], scopes: {}}});
    setDraft("comment:5", "secret plan");
    open("#/settings");
    await userEvent.click(await button("Sign out"));
    expect(await screen.findByLabelText("Password")).toBeTruthy();
    expect([getToken(), getDraft("comment:5")]).toEqual(["", null]);
  });

  test("nothing is asked while the page is hidden", async () => {
    vi.useFakeTimers({shouldAdvanceTime: true});
    try {
      const {asked} = serve({"GET /status": status()});
      open("#/");
      await screen.findByRole("heading", {name: "Idle"});
      vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
      act(() => void document.dispatchEvent(new Event("visibilitychange")));
      const before = asked.length;
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect(asked.length).toBe(before);
    } finally {
      vi.useRealTimers();
    }
  });
});
