// Tasks, PRs and runs as list items.
import {useState} from "react";
import type {Schemas} from "../api/client";
import {useStatus} from "../api/queries";
import {busyText, madeWith, outcome, plain, prPage, shownRunner, taskStatus} from "../lib/labels";
import {clock, span} from "../lib/time";
import {Activity} from "./Activity";
import {Effort, Risk, Tone} from "./bits";
import {SafeLink} from "./SafeLink";

export function TaskItem({task: t, current}: {task: Schemas["Task"]; current?: boolean}) {
  const [text, tone] = taskStatus(t);
  return (
    <li className={[t.unread && "unread", current && "current"].filter(Boolean).join(" ") || undefined}>
      <div>{t.unread && <span className="new" role="img" aria-label="New answer" />}
        <SafeLink url={t.url}>#{t.number} {t.title}</SafeLink></div>
      <div className="meta">
        <Effort effort={t.effort} /><Tone tone={tone}>{text}</Tone>{t.repo && <span>{t.repo}</span>}<Risk risk={t.risk} />
        <span>{clock(t.updated)}</span>
      </div>
    </li>
  );
}

type Queued = NonNullable<Schemas["Status"]["queue"]>[number];
export function QueueItem({task: q, closed}: {task: Queued; closed: boolean}) {
  const waits = q.held || (closed && !q.run_now ? "waits for the burn window" : "");
  return (
    <li>
      <div><SafeLink url={q.url}>#{q.number} {q.title}</SafeLink></div>
      <div className="meta">
        <Effort effort={q.effort} />{q.repo && <span>{q.repo}</span>}{q.run_now && <Tone tone="good">run-now</Tone>}{waits && <span>{waits}</span>}
      </div>
    </li>
  );
}

export function PrItem({pr: p, local}: {pr: Schemas["StatusPr"] | Schemas["Pr"]; local: boolean}) {
  return (
    <li>
      <div>{p.seen !== "seen" && <span className="new" role="img" aria-label={p.seen === "new" ? "Not opened yet" : "New commits"} />}
        <SafeLink url={local ? prPage(p.key) : p.url}>{p.title || p.key}</SafeLink></div>
      <div className="meta">
        {p.seen === "updated" && <span className="tag">Updated</span>}
        <Effort effort={p.effort} /><span>{p.key}</span><Risk risk={p.risk} />{p.draft && <span>draft</span>}
        {p.group === "need" && p.summary && <span>{plain(p.summary)}</span>}
        {"busy" in p && p.busy && <Tone tone="warn">{busyText(p.busy)}</Tone>}
        {"hold" in p && p.hold && <Tone tone="warn">on hold</Tone>}
        {p.merge_at && <span>merges itself {p.merge_at}</span>}
        {"preview" in p && p.preview && <SafeLink url={p.preview}>Open preview</SafeLink>}
      </div>
    </li>
  );
}

/** A finished run. Its activity log opens in place. */
export function RunItem({run: r, effort}: {run: Schemas["TaskRun"] | Schemas["FinishedRun"]; effort?: Schemas["Effort"]}) {
  const {data: s} = useStatus(), made = madeWith(r, s?.clis), runner = shownRunner(r.runner, s?.runners);
  const [open, setOpen] = useState(false);
  const bad = r.needs_you || r.outcome === "runner-error";
  return (
    <li>
      <div><SafeLink url={r.link || ("url" in r ? r.url : "")}>{r.label}</SafeLink></div>
      <div className="meta">
        {"effort" in r && <Effort effort={r.effort} />}<span>{clock(r.at)}</span>{r.minutes !== null && <span>{span(r.minutes)}</span>}
        {made && <span>{made}</span>}{runner && <span>{runner}</span>}
        <Tone tone={bad ? "bad" : r.outcome === "usage_limit" ? "warn" : ""}>{outcome(r.outcome, effort ?? ("effort" in r ? r.effort ?? "" : ""))}</Tone>
        {r.has_log && r.log && <button type="button" className="link" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide activity" : "Activity"}
        </button>}
      </div>
      {open && r.log && <Activity log={r.log} live={false} />}
    </li>
  );
}
