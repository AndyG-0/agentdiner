import {type ReactNode} from "react";
import {Link} from "react-router";
import {type Schemas, request} from "../api/client";
import {useStatus} from "../api/queries";
import {Activity} from "../components/Activity";
import {Count, Effort, List, Note, Tone} from "../components/bits";
import {PrItem, QueueItem, RunItem, TaskItem} from "../components/items";
import {SafeLink} from "../components/SafeLink";
import {Burn, Usage, burnEnds} from "../components/Usage";
import {useSend, useTitle} from "../lib/hooks";
import {capital, cliState, describe, madeWith, runnerButtons, runnerName, runnerState, usageLimits} from "../lib/labels";
import {clock} from "../lib/time";

const Part = ({title, count = 0, half, children}: {title: string; count?: number; half?: boolean; children: ReactNode}) =>
  <section className={half ? "card half" : "card"}><h2>{title} <Count n={count} /></h2>{children}</section>;

export function Home() {
  const {data: s} = useStatus();
  const working = s?.mode === "working";
  useTitle(s && (working ? `● ${describe(s)[0]}` : `${describe(s)[0]} · agentdiner`));
  if (!s) return null;

  const local = s.store === "local";
  const live = [{name: "", task: s.task}, ...s.runners.filter((r) => r.name !== "local")];
  const prs = (group: Schemas["PrGroup"]) =>
    (s.prs ?? []).filter((p) => p.group === group).map((p) => <PrItem key={p.key} pr={p} local={local} />);
  const waiting = s.tasks ? s.tasks.needs.map((t) => <TaskItem key={t.number} task={t} />)
    : (s.blocked ?? []).map((b) => (
      <li key={b.number}>
        <div><SafeLink url={b.url}>#{b.number} {b.title}</SafeLink></div>
        <div className="meta"><Effort effort={b.effort} />{b.repo && <span>{b.repo}</span>}<span>blocked issue</span></div>
      </li>
    ));
  // A machine that is only off needs nobody. What to do about the rest is in Settings.
  const broken = s.runners.filter((r) => r.problems.some((p) => p.id !== "offline")).map((r) => (
    <li key={`runner ${r.name}`}>
      <div><Link to="/settings">{r.name === "local" ? "This server" : `Runner ${r.name}`} needs you</Link></div>
      <div className="meta"><span>{r.problems[0]?.text}</span></div>
    </li>
  ));
  const needs = [...broken, ...waiting, ...prs("need")];
  const unread = s.tasks?.unread ?? [], queue = s.queue ?? [], ready = prs("ready"), testing = prs("testing");
  // One that is off too: you may be using that plan elsewhere.
  const plans = s.clis.filter((c) => usageLimits(c.limits).length > 0 || (c.refresh !== "none" && c.state !== "off"));
  return (
    <>
      <RunnerState status={s} />
      <div className="grid">
        {unread.length > 0 && <Part title="New" count={unread.length}>
          <List items={unread.map((t) => <TaskItem key={t.number} task={t} />)} />
        </Part>}
        {needs.length > 0 && <Part title="Needs you" count={needs.length}><List items={needs} limit={Infinity} /></Part>}
        <Part title="Ready for review" count={ready.length}>
          <List items={ready} limit={Infinity} empty="No PRs waiting for you." />
        </Part>
        {live.map(({name, task}) => task && <Part key={name} title={name ? `Live activity on ${name}` : "Live activity"}>
          <div className="meta"><Effort effort={task.effort} /><SafeLink url={task.url}>{task.label}</SafeLink>
            {madeWith(task, s.clis) && <span>{madeWith(task, s.clis)}</span>}</div>
          <Activity key={task.log} log={task.log} live />
        </Part>)}
        {s.runners.length > 1 && <Part title="Runners"><List items={s.runners.map((r) => {
          const [text, tone] = runnerState(r);
          return (
            <li key={r.name}>
              <div>{runnerName(r.name)}</div>
              <div className="meta"><Tone tone={tone}>{text}</Tone>{r.task && <SafeLink url={r.task.url}>{r.task.label}</SafeLink>}</div>
            </li>
          );
        })} /></Part>}
        <Part title="Next" count={queue.length} half>
          <List items={queue.map((q) => <QueueItem key={q.number} task={q} closed={Boolean(s.window.closed) && s.burn?.phase !== "active"} />)}
            empty={local ? "Nothing is queued." : "No ready issues."} />
        </Part>
        <Part title="Recent activity" half>
          <List items={s.recent.map((r) => <RunItem key={r.log} run={r} />)} empty="No finished tasks recorded yet." />
        </Part>
        {testing.length > 0 && <Part title="Still testing" count={testing.length}><List items={testing} limit={Infinity} /></Part>}
        {plans.length > 0 && <Part title="Usage">
          {plans.map((c) => <Usage key={c.name} cli={c} named />)}
          <p><Link to="/metrics">Metrics</Link></p>
        </Part>}
        <Version version={s.version} />
      </div>
    </>
  );
}

function RunnerState({status: s}: {status: Schemas["Status"]}) {
  const {busy, said, send} = useSend();
  const [headline, detail] = describe(s);
  return (
    <section className="state">
      <h1><span className={`dot ${s.mode}`} /><span><SafeLink url={s.task?.url}>{headline}</SafeLink></span></h1>
      <p className="detail">{s.crashed && "The last run stopped unexpectedly. "}{detail}</p>
      <div className="bar">
        {runnerButtons(s).map(({action, text, primary}) => (
          <button key={action} type="button" className={primary ? "primary" : undefined} disabled={busy}
            onClick={() => void send(() => request("post", "/runner/{action}", {params: {action}}))}>{text}</button>
        ))}
      </div>
      <Note said={said} />
      <Clis status={s} />
    </section>
  );
}

/** Each CLI's own pause and burn. Settings has the rest. */
function Clis({status: s}: {status: Schemas["Status"]}) {
  const {busy, said, send} = useSend();
  return (
    <>
      <ul className="list clis" aria-label="Agent CLIs">{s.clis.map((c) => {
        const waits = s.stopped && ["ready", "window"].includes(c.state);
        const [text, tone] = c.burn ? [burnEnds(c.burn), "good" as const] : waits ? ["Waits until you resume", "" as const] : cliState(c);
        const act = (action: "pause" | "resume" | "burn" | "stop-burn") =>
          void send(() => request("post", "/clis/{name}/{action}", {params: {name: c.name, action}}));
        const hold = c.state === "paused" ? "resume" : "pause", word = capital(hold);
        return (
          <li key={c.name} aria-label={c.label}>
            <div>{c.label}<div className="meta"><Tone tone={tone}>{text}</Tone></div></div>
            <div className="bar">
              {c.state === "off" ? <Link to="/settings">Turn on in Settings</Link>
                : <button type="button" disabled={busy} aria-label={`${word} ${c.label}`} onClick={() => act(hold)}>{word}</button>}
              <Burn cli={c} busy={busy} act={act} />
            </div>
          </li>
        );
      })}</ul>
      <Note said={said} />
    </>
  );
}

const Sha = ({sha}: {sha: string}) => <code>{(sha || "unknown").slice(0, 7)}</code>;
const Version = ({version: v}: {version: Schemas["Status"]["version"]}) => (
  <Part title="Version">
    <p><Sha sha={v.sha} /> {v.subject}</p>
    <p className="quiet">
      Channel {v.channel || "main"}.{v.last_pull && ` Last checked for updates ${clock(v.last_pull)}.`}{" "}
      <SafeLink url={v.source}>Source code</SafeLink>{" · "}
      <SafeLink url="https://andyg-0.github.io/agentdiner/">Documentation</SafeLink>
    </p>
    {v.waiting && <p>Newer version waiting: <Sha sha={v.waiting.sha} /> {v.waiting.subject}. The next run uses it.</p>}
  </Part>
);
