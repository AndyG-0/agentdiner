import {useState} from "react";
import {request} from "../api/client";
import {useTasks} from "../api/queries";
import {Effort, Note, Pending, Risk, Tone, nothing} from "../components/bits";
import {SafeLink} from "../components/SafeLink";
import {useSend, useTitle} from "../lib/hooks";
import {clock} from "../lib/time";

export function Proposals() {
  const query = useTasks("open");
  const [picked, setPicked] = useState<ReadonlySet<number>>(new Set());
  const {busy, said, send} = useSend();
  useTitle("Proposals · claude-queue");

  const rows = (query.data?.tasks ?? []).filter((t) => t.status === "proposal");
  const chosen = rows.map((r) => r.number).filter((n) => picked.has(n)); // the others are gone meanwhile
  const pick = (numbers: number[], on: boolean) => {
    const next = new Set(chosen);
    for (const n of numbers) if (on) next.add(n); else next.delete(n);
    setPicked(next);
  };
  async function triage(action: "queue" | "close") {
    if (await send(() => request("post", "/tasks/triage", {body: {action, numbers: chosen}}))) setPicked(new Set());
  }

  return (
    <div className="stack">
      <h1>Proposals</h1>
      {nothing(query) ? <Pending query={query} /> : !rows.length && <p className="quiet">No proposals are waiting for you.</p>}
      {[...new Set(rows.map((r) => r.repo))].sort().map((repo) => {
        const own = rows.filter((r) => r.repo === repo), numbers = own.map((r) => r.number);
        return (
          <section key={repo} className="card">
            <label className="pick">
              <input type="checkbox" checked={numbers.every((n) => picked.has(n))}
                onChange={(e) => pick(numbers, e.target.checked)} />
              <h2>{repo || "No repo"}</h2>
            </label>
            <ul className="list">
              {own.map((t) => (
                <li key={t.number} className="pick">
                  <label className="target">
                    <input type="checkbox" aria-label={`Select ${t.title}`} checked={picked.has(t.number)}
                      onChange={(e) => pick([t.number], e.target.checked)} />
                  </label>
                  <div>
                    <div><SafeLink url={t.url}>#{t.number} {t.title}</SafeLink></div>
                    <div className="meta">
                      <Effort effort={t.effort} /><Risk risk={t.risk} /><span>proposed {clock(t.created)}</span>
                      {t.unread && <Tone tone="good">new answer</Tone>}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
      <Note said={said} />
      {rows.length > 0 && <div className="bar sticky">
        <button type="button" className="primary" disabled={busy || !chosen.length} onClick={() => void triage("queue")}>Queue</button>
        <button type="button" disabled={busy || !chosen.length} onClick={() => void triage("close")}>Close</button>
        <span className="quiet">{chosen.length ? `${chosen.length} selected` : "Select the ones to queue or close."}</span>
      </div>}
    </div>
  );
}
