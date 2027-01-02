// One PR. A button only asks: the runner checks the PR on GitHub again, then does it. Diffs are read on GitHub.
import {type ReactNode, useEffect, useState} from "react";
import {useQueryClient} from "@tanstack/react-query";
import {type Schemas, request} from "../api/client";
import {usePr} from "../api/queries";
import {Count, Effort, Note, Pending, Risk, Tone, nothing} from "../components/bits";
import {CommentForm} from "../components/CommentForm";
import {RunItem} from "../components/items";
import {Markdown} from "../components/Markdown";
import {SafeLink} from "../components/SafeLink";
import {useSend, useTitle, useVisible} from "../lib/hooks";
import {GROUPS, busyText, capital, plain} from "../lib/labels";
import {clock} from "../lib/time";

type Pr = Schemas["PrDetail"];
const NAMES = {merge: "Merge", hold: "Hold", unhold: "Take off hold"} as const;
type Action = keyof typeof NAMES;

const Place = ({path, line}: {path: string; line?: number | null}) => <code>{line ? `${path}:${line}` : path}</code>;

/** Tell the server that the user has opened the PR at this commit. */
function useSeen(owner: string, repo: string, n: number, p: Pr | undefined) {
  const client = useQueryClient();
  const visible = useVisible();
  const sha = p?.head ?? "";
  const due = visible && p !== undefined && p.seen !== "seen";
  useEffect(() => {
    if (!due) return;
    request("post", "/prs/{owner}/{repo}/{n}/actions", {params: {owner, repo, n}, body: {action: "seen", sha}})
      .then(() => Promise.all([["status"], ["prs"], ["pr", owner, repo, n]].map((queryKey) => client.invalidateQueries({queryKey}))),
        () => undefined); // it stays marked, and the next visit tries again
  }, [client, owner, repo, n, due, sha]);
}

export function PrPage({owner, repo, n}: {owner: string; repo: string; n: number}) {
  const query = usePr(owner, repo, n);
  const {busy, said, send} = useSend();
  const [asking, setAsking] = useState<string | null>(null); // the commit that "Merge anyway" is about
  const p = query.data;
  useSeen(owner, repo, n, p);
  useTitle(p ? `${p.title} · ${p.key}` : `${owner}/${repo}#${n} · agentdiner`);
  if (!p || nothing(query)) return <Pending query={query} />;

  const params = {owner, repo, n};
  const sha = p.head ?? "";
  const act = (action: Action, force = false) => {
    setAsking(null);
    void send(() => request("post", "/prs/{owner}/{repo}/{n}/actions", {
      params, body: {action, ...(action === "merge" && {sha}), ...(force && {force})},
    }));
  };
  const last = p.request;
  const unsure = last?.status === "unsure" && last.sha === p.head ? last.message : "";
  const asked = asking !== null && asking === p.head;
  const why = p.actions.includes("merge") ? unsure || (asked ? plain(p.summary) || "Not everything is green." : "") : "";
  const findings = p.review?.findings ?? [], files = p.files ?? [], count = p.changed_files ?? files.length, ownFile = p.own_files?.[0];

  return (
    <div className="stack">
      <section className="card">
        <h1>{p.title}</h1>
        <div className="meta">
          <Effort effort={p.effort} />{p.merged ? <Tone tone="good">Merged</Tone>
            : <Tone tone={({need: "bad", ready: "good", testing: "warn"} as const)[p.group]}>
              {GROUPS.find(([g]) => g === p.group)?.[1]}
            </Tone>}
          <span>{p.key}</span><Risk risk={p.risk} />{p.draft && <span>draft</span>}
          {p.hold && <Tone tone="warn">on hold</Tone>}{p.merge_at && <span>merges itself {p.merge_at}</span>}
          <SafeLink url={p.url}>On GitHub</SafeLink><SafeLink url={`${p.url}/files`}>Diff</SafeLink>
          {p.preview && <SafeLink url={p.preview}>Open preview</SafeLink>}
        </div>
        {p.risk_reasons && p.risk_reasons.length > 0 && <p className="quiet">Risk: {plain(p.risk_reasons.join("; "))}</p>}
        {!p.merged && ownFile && <p className="quiet">
          It changes <Place path={ownFile} />, which decides what the runner does. Only you can merge that, on GitHub.
        </p>}
        {p.conflict && <p className="error">It conflicts with its base branch.</p>}
        <div className="bar">
          {(Object.keys(NAMES) as Action[]).filter((a) => p.actions.includes(a)).map((a) => (
            <button key={a} type="button" className={a === "merge" && p.group === "ready" ? "primary" : undefined} disabled={busy}
              onClick={() => (a === "merge" && p.group !== "ready" ? setAsking(sha) : act(a))}>{NAMES[a]}</button>
          ))}
          {p.busy && <span className="quiet">{capital(busyText(p.busy))}</span>}
        </div>
        <Note said={said} />
        {last?.status === "failed" && <p className="error">{NAMES[last.kind]}: {last.message}</p>}
        {why && <div className="card held">
          <h2>Merge it anyway?</h2>
          <p>{why}</p>
          <div className="bar">
            <button type="button" disabled={busy} onClick={() => act("merge", true)}>Merge anyway</button>
            {asked && <button type="button" onClick={() => setAsking(null)}>Cancel</button>}
          </div>
        </div>}
        <Brief review={p.review} />
      </section>

      <section className="card">
        <h2>Checks</h2>
        {p.waiting && <Markdown text={p.waiting} />}
        <ul className="list">
          {p.rows?.map(([icon, gate, text = ""], i) => (
            <li key={i} className="check"><span aria-hidden="true">{icon}</span><b>{gate}</b><Markdown text={text} /></li>
          ))}
          {!p.rows?.length && <li className="empty">No checks yet.</li>}
        </ul>
      </section>

      {p.runs.length > 0 && <section className="card">
        <h2>Runs <Count n={p.runs.length} /></h2>
        <ul className="list">{p.runs.map((r, i) => <RunItem key={r.log ?? i} run={r} effort={p.effort || undefined} />)}</ul>
      </section>}

      {findings.length > 0 && <section className="card">
        <h2>Review findings <Count n={findings.length} /></h2>
        <ul className="list">
          {findings.map((f, i) => (
            <li key={i}>
              <div className="meta">
                <Tone tone={({critical: "bad", high: "bad", medium: "warn"} as const)[f.severity] ?? ""}>{f.severity}</Tone>
                {f.path && <Place path={f.path} line={f.line} />}
              </div>
              <div>{f.title}</div>
              {f.body && <Markdown text={f.body} />}
            </li>
          ))}
        </ul>
      </section>}

      <section className="card">
        <details><summary>Description</summary><Markdown text={p.body || "No description."} /></details>
        <details>
          <summary>{count} {count === 1 ? "file" : "files"}, +{p.additions ?? 0} −{p.deletions ?? 0}</summary>
          <ul className="files">
            {files.map((f) => <li key={f.path}>
              <Place path={f.path} /> <span className="quiet">+{f.additions ?? 0} −{f.deletions ?? 0}</span>
            </li>)}
          </ul>
        </details>
      </section>

      {p.comments.length > 0 && <ol className="timeline">
        {p.comments.map((c, i) => (
          <li key={i} className="card">
            <div className="meta">
              <b>{c.who}</b><time>{clock(c.at)}</time>
              {c.status === "failed" && <Tone tone="bad">not posted on GitHub: {c.message}</Tone>}
              {(c.status === "pending" || c.status === "running") && <span>being posted</span>}
            </div>
            <Markdown text={c.text} />
          </li>
        ))}
      </ol>}
      {p.actions.includes("comment") && <CommentForm draftKey={`pr:${p.key}`} busy={busy}
        help="The bot works on your comment in a follow-up, and posts it on the PR."
        onSend={async (text) => Boolean(await send(() =>
          request("post", "/prs/{owner}/{repo}/{n}/actions", {params, body: {action: "comment", text}})))} />}
    </div>
  );
}

const Lines = ({title, items}: {title: string; items: ReactNode[] | undefined}) =>
  items?.length ? <><h3>{title}</h3><ul>{items.map((item, i) => <li key={i}>{item}</li>)}</ul></> : null;

function Brief({review}: {review: Pr["review"]}) {
  if (!review) return null;
  const {what, look_at: lookAt, not_checked: notChecked} = review.brief;
  return (
    <div className="md">
      <Lines title="What changed" items={what} />
      <Lines title="Where to look" items={lookAt?.map((l) => <><Place path={l.path} line={l.line} />{l.why && `: ${l.why}`}</>)} />
      <Lines title="Not checked" items={notChecked} />
      {!review.fresh && <p className="quiet">This review is of an older commit.</p>}
    </div>
  );
}
