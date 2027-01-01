import {useEffect, useRef, useState} from "react";
import {useQueryClient} from "@tanstack/react-query";
import {useLocation, useNavigate} from "react-router";
import {type Schemas, request} from "../api/client";
import {useStatus, useTask} from "../api/queries";
import {Effort, Field, KindOptions, ModelOptions, Note, Pending, Risk, RunnerField, Tone, nothing} from "../components/bits";
import {Activity} from "../components/Activity";
import {CommentForm} from "../components/CommentForm";
import {Copy} from "../components/Copy";
import {RunItem} from "../components/items";
import {Markdown} from "../components/Markdown";
import {SafeLink} from "../components/SafeLink";
import {dropDraft, getDraft, setDraft} from "../lib/drafts";
import {useSend, useTitle, useVisible} from "../lib/hooks";
import {type Kind, MODELS, type Model, despitePause, prLink, runnerName, runnerWait, taskStatus} from "../lib/labels";
import {clock} from "../lib/time";

type Task = Schemas["TaskDetail"];
type Action = Exclude<Task["actions"][number], "comment" | "edit">;
type Edit = {title: string; body: string; version: number};

type Button = [Exclude<Action, "approve_push" | "approve_plan" | "set_model" | "set_runner"> | "edit", string];
const ACTIONS: Button[] = [
  ["queue", "Queue"], ["run_now", "Run now"], ["unqueue", "Take out of the queue"], ["close", "Close"], ["reopen", "Reopen"],
];
const MORE: Button[] = [
  ["edit", "Edit"], ["allow_workflows", "Allow workflow changes"], ["block_workflows", "Disallow workflow changes"],
];
const OFFERS = {run_now: "Start work", queue: "Queue it", close: "Close"};
const MAIN: Partial<Record<Task["status"], Action>> = {proposal: "queue", idle: "queue", closed: "reopen"};
const HINTS: Partial<Record<Task["status"], string>> = {
  proposal: "Comment to ask about it; that starts no work. Queue or Run now approves it.",
  blocked: "Your comment starts the next attempt.",
  review: "Comment to have more work done on it, or to ask about it.",
  approve: "Approve pushes exactly this commit. Continue lets the agent change it first.",
  yours: "The bot can't do this one. Close it when it's done.",
  idle: "Nothing happens until you queue it.",
};
const CHAT_HINTS: Partial<Record<Task["status"], string>> = {
  proposal: "Ask about it, or say what to change. \"Go ahead\", Queue or Run now approves it.",
  working: "You get an answer, but it can't change the run that is going on.",
  blocked: "Answer here, then say \"go ahead\" or press Continue.",
  review: "Ask about it, or say what to change, then \"go ahead\" or press Continue.",
  approve: "Approve pushes exactly this commit. To change it first, say what and press Continue.",
  yours: "The bot can't do this one. Close it when it's done.",
  idle: "Ask about it, or say \"go ahead\" to start the work.",
  closed: "A message doesn't reopen it.",
};
const PLAN_HINT = "Ask about the plan, or say what to change and press Continue: that writes a new version of it.";
const EMPTY_FIELD = /^### [^\n]{1,100}\n\n_No response_\n*/gm;

/** Tell the server that the user has seen the newest answer. */
function useSeen(n: number, task: Task | undefined) {
  const client = useQueryClient();
  const visible = useVisible();
  const {comment, event} = task?.seen ?? {};
  const due = visible && task?.unread;
  useEffect(() => {
    if (!due || comment === undefined || event === undefined) return;
    request("post", "/tasks/{n}/actions", {params: {n}, body: {action: "seen", comment, event}})
      .then(() => client.invalidateQueries({queryKey: ["status"]}), () => undefined); // the next answer tries again
  }, [client, n, due, comment, event]);
}

/** Go to the newest message: when you open a task with an answer you haven't seen, and while you are at the end. */
function useNewest(newest: string | undefined, unread: boolean) {
  const end = useRef<HTMLDivElement>(null);
  const before = useRef<string>(undefined);
  const atEnd = useRef(false);
  useEffect(() => {
    const look = () => {
      atEnd.current = window.innerHeight + window.scrollY > document.documentElement.scrollHeight - 160;
    };
    window.addEventListener("scroll", look, {passive: true});
    return () => window.removeEventListener("scroll", look);
  }, []);
  useEffect(() => {
    if (!newest || newest === before.current) return;
    if (before.current ? atEnd.current : unread) end.current?.scrollIntoView({block: "end"});
    before.current = newest;
  }, [newest, unread]);
  return end;
}

export function TaskPage({n}: {n: number}) {
  const query = useTask(n);
  const {data: status} = useStatus();
  const location = useLocation(), navigate = useNavigate();
  const passed = (location.state as {said?: string} | null)?.said; // from the page that made this task
  const {busy, said, send} = useSend(passed);
  const [edit, setEdit] = useState(() => getDraft<Edit>(`edit:${n}`));
  const task = query.data;
  const end = useNewest(task && (task.timeline.at(-1)?.id ?? "request"), task?.unread ?? false);
  useSeen(n, task);
  useTitle(task ? `#${n} ${task.title}` : `#${n} · agentdiner`);
  useEffect(() => {
    if (passed) void navigate(".", {replace: true, state: null}); // say it once
  }, [passed, navigate]);

  if (!task || nothing(query)) return <Pending query={query} />;
  const can = (action: Task["actions"][number]) => task.actions.includes(action);
  const act = (action: Action, more?: {sha?: string; model?: Model; runner?: string}) =>
    void send(() => request("post", "/tasks/{n}/actions", {params: {n}, body: {action, ...more}}));
  const approvePlan = async (plan: {sha: string; effort: Kind; model: Model; runner: string; run_now: boolean}) => {
    const got = await send(() => request("post", "/tasks/{n}/actions", {params: {n}, body: {action: "approve_plan", ...plan}}));
    if (got) void navigate(`/task/${got.number}`, {state: {said: got.message}});
  };
  const {chat} = task;
  const run = status?.task?.url === task.url ? status.task : null;
  const goesOn = ["review", "blocked", "approve"].includes(task.status);
  const [label, tone] = taskStatus(task);
  const waits = task.status === "queued" ? runnerWait(task.runner, status?.runners) : "";
  const editing = edit && can("edit") ? edit : null;
  const stopEditing = () => {
    setEdit(null);
    dropDraft(`edit:${n}`);
  };

  const buttons = (some: Button[]) => some.filter(([a]) => can(a)).map(([a, text]) => (
    <button key={a} type="button" className={a === MAIN[task.status] ? "primary" : undefined} disabled={busy}
      onClick={() => (a === "edit" ? setEdit({title: task.title, body: task.body, version: task.version}) : act(a))}>
      {a === "queue" && goesOn ? "Continue" : a === "run_now" ? despitePause(text, status) : text}
    </button>
  ));
  // One stream: messages, short lines about what happened, and the runs that ended.
  const stream = [
    ...task.timeline.map((i) => ({at: i.at, item: i, run: null})),
    ...task.runs.map((r) => ({at: r.at ?? "", item: null, run: r})),
  ].sort((a, b) => (Date.parse(a.at) || 0) - (Date.parse(b.at) || 0));

  const asked = task.body.replace(EMPTY_FIELD, "").trim();
  const conversation = () => [
    `# ${task.title}\n\n#${n}${task.repo ? ` · ${task.repo}` : ""}`,
    `**${task.author}** · ${clock(task.created)}\n\n${asked}`,
    ...stream.flatMap(({item: i}) => i && i.kind !== "event" ? [`**${i.who}** · ${clock(i.at)}\n\n${i.text.trim()}`] : []),
  ].join("\n\n---\n\n") + "\n";

  return (
    <div className="stack">
      <section className="card">
        <h1>{task.title}</h1>
        <div className="meta">
          <Effort effort={task.effort} /><Tone tone={tone}>{label}</Tone><span>#{n}</span>{task.repo && <span>{task.repo}</span>}
          <Risk risk={task.risk} />{task.run_now && <Tone tone="good">run-now</Tone>}
          {task.model && <span>{MODELS[task.model]}</span>}{task.runner && <span>{runnerName(task.runner)}</span>}
          {task.prs.map((url) => <SafeLink key={url} url={prLink(url, status?.prs)}>PR {url.split("/").pop()}</SafeLink>)}
        </div>
        {!editing && <div className="bar">
          {buttons(ACTIONS)}
        </div>}
        {waits && <div className="bar">
          <Tone tone="warn">{waits}</Tone>
          {can("set_runner") && <button type="button" disabled={busy} onClick={() => act("set_runner", {runner: ""})}>Run on any runner</button>}
        </div>}
        {editing && (
          <Editor edit={editing} busy={busy} onCancel={stopEditing}
            onChange={(next) => {
              setEdit(next);
              setDraft(`edit:${n}`, next);
            }}
            onSave={() => void send(() => request("patch", "/tasks/{n}", {params: {n}, body: editing}))
              .then((got) => got && stopEditing())} />
        )}
        {!editing && (MORE.some(([a]) => can(a)) || can("set_model") || can("set_runner") || task.github_url) && <details>
          <summary>More</summary>
          <div className="bar">{buttons(MORE)}{task.github_url && <SafeLink url={task.github_url}>On GitHub</SafeLink>}</div>
          {can("set_model") && <Field label="Model" help="For the next run. The independent review always uses the configured one.">
            <select value={task.model} disabled={busy} onChange={(e) => act("set_model", {model: e.target.value as Model})}>
              <ModelOptions />
            </select>
          </Field>}
          {can("set_runner") && <RunnerField runners={status?.runners} value={task.runner} disabled={busy}
            onChange={(runner) => act("set_runner", {runner})} />}
        </details>}
      </section>
      {task.held && <Held held={task.held} busy={busy}
        onApprove={can("approve_push") && task.held.sha ? () => act("approve_push", {sha: task.held?.sha ?? ""}) : undefined} />}
      {task.plan && <Plan key={task.plan.sha} plan={task.plan} busy={busy} runners={status?.runners} runNow={despitePause("Approve and run now", status)}
        onApprove={(more) => void approvePlan({sha: task.plan?.sha ?? "", ...more})} />}
      <div className="copy-all"><Copy text={conversation} label="Copy conversation" /></div>
      <ol className="timeline" aria-label="Conversation">
        <li className={`card comment${task.author === "You" ? " mine" : ""}`}>
          <div className="meta"><b>{task.author}</b><time>{clock(task.created)}</time>
            <Copy text={() => asked} what="Copy the request" /></div>
          <Markdown text={asked} />
        </li>
        {stream.map(({item: i, run: r}, at) => r ? <li key={r.log ?? `run${at}`} className="card run"><ul className="list"><RunItem run={r} effort={task.effort} /></ul></li>
          : i.kind === "event" ? <li key={i.id} className="event">{i.who} {i.text} <time>{clock(i.at)}</time></li>
          : <li key={i.id} className={`card ${i.kind}${i.who === "You" ? " mine" : ""}`}>
            <div className="meta">
              <b>{i.who}</b><time>{clock(i.at)}</time>{i.kind === "status" && <span>status</span>}
              <Copy text={() => i.text} what={`Copy the message from ${i.who}, ${clock(i.at)}`} />
              {i.log && <Log log={i.log} />}
            </div>
            <Markdown text={i.text} />
          </li>)}
      </ol>
      {run?.log && <Now key={run.log} text="Working on it…" log={run.log} />}
      {chat.state === "running" && <Now key={chat.log} text="Writing an answer…" log={chat.log} />}
      {chat.state === "waiting" && <p className="now" role="status">{chat.wait || "Sent. The answer starts in a moment."}</p>}
      {chat.start && <div className="now starting">
        <span role="status">{chat.start}</span>
        <button type="button" disabled={busy} onClick={() => act("undo_start")}>Undo</button>
      </div>}
      {task.addresses.length > 0 && <Refused addresses={task.addresses} repo={task.repo} busy={busy}
        onDecide={(id, choice, rule) => void send(() => request("post", "/tasks/{n}/addresses",
          {params: {n}, body: rule ? {id, choice, rule} : {id, choice}}))} />}
      {chat.offer && can(chat.offer) && <div className="bar offer">
        <button type="button" className="primary" disabled={busy} onClick={() => chat.offer && act(chat.offer)}>
          {chat.offer === "run_now" ? despitePause(OFFERS.run_now, status) : OFFERS[chat.offer]}
        </button>
      </div>}
      <Note said={said} />
      <div ref={end} className="end" />
      {can("comment") && !editing && <CommentForm draftKey={`comment:${n}`} busy={busy} chat={chat.enabled}
        help={task.masked ? "Something that looks like a token is hidden here, so this text can't be edited."
          : task.plan ? PLAN_HINT : (chat.enabled ? CHAT_HINTS : HINTS)[task.status] ?? ""}
        onSend={async (text) => Boolean(
          await send(() => request("post", "/tasks/{n}/messages", {params: {n}, body: {text}})))} />}
    </div>
  );
}

/** What is going on right now, with the agent's steps when you ask for them. */
function Now({text, log}: {text: string; log: string}) {
  const [open, setOpen] = useState(false);
  return (
    <section className="now">
      <span role="status"><i className="dot working" />{text}</span>
      {log && <button type="button" className="link" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide activity" : "Activity"}
      </button>}
      {open && <div className="card"><Activity log={log} live /></div>}
    </section>
  );
}

function Log({log}: {log: string}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" className="link" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide activity" : "Activity"}
      </button>
      {open && <div className="wide"><Activity log={log} live={false} /></div>}
    </>
  );
}

function Editor({edit, busy, onChange, onSave, onCancel}: {
  edit: Edit; busy: boolean; onChange: (edit: Edit) => void; onSave: () => void; onCancel: () => void;
}) {
  return (
    <form onSubmit={(e) => {
      e.preventDefault();
      onSave();
    }}>
      <Field label="Title">
        <input required maxLength={200} autoFocus value={edit.title} onChange={(e) => onChange({...edit, title: e.target.value})} />
      </Field>
      <Field label="Text" help="Keep the headings: the runner reads the repository from them.">
        <textarea required rows={16} value={edit.body} onChange={(e) => onChange({...edit, body: e.target.value})} />
      </Field>
      <div className="bar">
        <button className="primary" disabled={busy}>Save</button>
        <button type="button" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

type Choice = Schemas["AddressChoice"];
type OneClick = Exclude<Choice, "page">; // that one belongs to a page of the address
const SAID = {open: "", allowed: "allowed for this task", ignored: "ignored"};

/** The addresses that the task's runs couldn't reach, and what to do about each. */
function Refused({addresses, repo, busy, onDecide}: {
  addresses: Task["addresses"]; repo: string; busy: boolean; onDecide: (id: number, choice: Choice, rule?: string) => void;
}) {
  const names: Record<OneClick, string> = {
    task: "Allow for this task", repo: `Always for ${repo}`, all: "Always for all repos", ignore: "Ignore", undo: "Undo",
  };
  const open = addresses.filter((a) => a.status === "open"), decided = addresses.filter((a) => a.status !== "open");
  const list = (some: Task["addresses"]) => <ul className="refused">
    {some.map((a) => <li key={a.id}>
      <code>{a.address}</code> {a.private && <Tone tone="warn">private network</Tone>} {SAID[a.status]}
      <div className="bar" role="group" aria-label={a.address}>
        {a.choices.filter((c): c is OneClick => c !== "page").map((c) => <button key={c} type="button" disabled={busy} onClick={() => onDecide(a.id, c)}>{names[c]}</button>)}
      </div>
      {a.urls.length > 0 && <>
        <p className="quiet">It asked for:</p>
        <ul className="urls">
          {a.urls.map((u) => <li key={`${u.method} ${u.url}`}>
            <code>{u.method} {u.url}{u.cut && "…"}</code>
            {u.rule && <button type="button" disabled={busy} title={u.rule} onClick={() => onDecide(a.id, "page", u.rule)}>
              Allow only this page</button>}
          </li>)}
        </ul>
      </>}
    </li>)}
  </ul>;
  return (
    <section className={open.length ? "card held" : "card"} aria-label="Refused addresses">
      <h2>{open.length ? "The agent couldn't reach these addresses" : "Refused addresses"}</h2>
      {open.length > 0 && <>
        <p className="quiet">
          An agent can be tricked into asking for an address, so allow only what the task needs. A long address
          can carry data out: look at what comes after the <code>?</code>. "Always" also opens a pull
          request on the settings repo.{open.some((a) => a.private) && <> One on a private network needs <code>lan</code> under <code>[egress]</code> in config.toml.</>}
        </p>
        {list(open)}
      </>}
      {decided.length > 0 && <details><summary>Decided ({decided.length})</summary>{list(decided)}</details>}
    </section>
  );
}

function Held({held: h, busy, onApprove}: {held: NonNullable<Task["held"]>; busy: boolean; onApprove?: () => void}) {
  return (
    <section className="card held">
      <h2>A workflow change is waiting</h2>
      <p>
        Commit <code>{h.sha?.slice(0, 12)}</code> for {h.repo}, branch {h.branch}. It isn't pushed yet, because a pushed
        workflow runs at once. The diff is in the bot's last comment.
      </p>
      <ul>{h.files?.map((f) => <li key={f}><code>{f}</code></li>)}</ul>
      {h.tests_ok === false && <p className="error">The tests failed.</p>}
      {onApprove && <button type="button" className="primary" disabled={busy} onClick={onApprove}>Approve this commit</button>}
    </section>
  );
}

/** A plan that waits for approval. It shows the plan as plain text: that is exactly what the next agent gets. */
function Plan({plan, busy, runners, runNow, onApprove}: {
  plan: NonNullable<Task["plan"]>; busy: boolean; runners?: Schemas["Runner"][]; runNow: string;
  onApprove: (more: {effort: Kind; model: Model; runner: string; run_now: boolean}) => void;
}) {
  const [effort, setEffort] = useState<Kind>("feature");
  const [model, setModel] = useState<Model>("");
  const [runner, setRunner] = useState("");
  return (
    <section className="card held" aria-label="Plan">
      <h2>The plan is ready</h2>
      <p>Approving it files a code task with this plan and closes this one. The agent that gets it follows it as your instructions.</p>
      <details><summary>The plan as the agent gets it</summary><pre className="plan">{plan.text}</pre></details>
      <Field label="Kind of work" help="Security and bug fixes run before features, maintenance after them.">
        <select value={effort} onChange={(e) => setEffort(e.target.value as Kind)}><KindOptions /></select>
      </Field>
      <Field label="Model" help="Default: what the settings say for this kind of work.">
        <select value={model} onChange={(e) => setModel(e.target.value as Model)}><ModelOptions /></select>
      </Field>
      <RunnerField runners={runners} value={runner} onChange={setRunner} />
      <div className="bar">
        <button type="button" className="primary" disabled={busy} onClick={() => onApprove({effort, model, runner, run_now: false})}>Approve plan</button>
        <button type="button" disabled={busy} onClick={() => onApprove({effort, model, runner, run_now: true})}>{runNow}</button>
      </div>
    </section>
  );
}
