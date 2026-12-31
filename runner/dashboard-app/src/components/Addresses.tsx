// The card of the Metrics page with the addresses that runs asked for, and "Add to config".
import {type FormEvent, useState} from "react";
import {type Schemas, request} from "../api/client";
import {useEgressRules, useStatus} from "../api/queries";
import {useSend} from "../lib/hooks";
import {type Address, addressName, asToml} from "../lib/egress";
import {nowMs} from "../lib/time";
import {Field, Note, Tone} from "./bits";
import {Table} from "./charts";
import {Copy} from "./Copy";
import {SafeLink} from "./SafeLink";

const FIRST = 15;
const DAYS_SHOWN = 7; // how long a finished request is listed
const TITLE = "Addresses agents asked for";
const date = (at: string) => new Date(at).toLocaleDateString([], {month: "short", day: "numeric"});

export function Addresses({addresses}: {addresses: Schemas["Metrics"]["addresses"]}) {
  const local = useStatus().data?.store === "local"; // the requests are kept with the tasks
  const {data: asked} = useEgressRules(local);
  const [adding, setAdding] = useState<Address | null>(null);
  const [all, setAll] = useState(false);
  const [listed, setListed] = useState(false);
  if (!addresses?.length) return null;
  const odd = addresses.filter((a) => !a.listed), known = addresses.length - odd.length;
  const rows = listed ? addresses : odd, shown = all ? rows : rows.slice(0, FIRST);
  const canAdd = Boolean(asked) && odd.some((a) => a.rule);
  const recent = asked?.requests.filter((r) => nowMs() - Date.parse(r.created_at) < DAYS_SHOWN * 86_400_000) ?? [];
  return (
    <section className="card">
      <h2>{TITLE}</h2>
      <p className="quiet">
        {odd.length ? `${odd.length} not on the list of what a run may reach` : "All of them are on the list of what a run may reach"}
        {known > 0 && odd.length > 0 && `, ${known} on it`}. They are refused only with <code>mode = "block"</code>.
      </p>
      {rows.length > 0 && <Table label={TITLE} head={["Address", ...(canAdd ? ["Settings"] : []), ...(listed ? ["On the list"] : []), "Runs", "Times", "Repos", "Latest"]}
        rows={shown.map((a) => [
          <><code className="address" title={addressName(a)}>{addressName(a)}</code>{a.private && <> <Tone tone="warn">private network</Tone></>}</>,
          ...(canAdd ? [a.rule ? <button type="button" className="link" aria-label={`Add ${addressName(a)} to config`} onClick={() => setAdding(a)}>Add to config</button> : ""] : []),
          ...(listed ? [a.listed ? "Yes" : "No"] : []),
          a.runs, a.failed ? `${a.times} (${a.failed} failed)` : a.times,
          <span className="latest" title={a.repos.join(", ")}>{a.repos.join(", ") || "–"}</span>,
          <span className="latest" title={a.last.label}><SafeLink url={a.last.url}>{a.last.label || date(a.last.at)}</SafeLink></span>,
        ])} />}
      <div className="bar">
        {rows.length > FIRST && <button type="button" className="link" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all (${rows.length})`}</button>}
        {known > 0 && <button type="button" className="link" aria-pressed={listed} onClick={() => setListed(!listed)}>
          {listed ? "Hide those on the list" : "Show those on the list"}</button>}
        {odd.some((a) => a.rule) && <Copy label="Copy as TOML" what="Copy the addresses that aren't on the list as TOML" text={() => asToml(odd)} />}
      </div>
      {adding && asked && <Add key={addressName(adding)} address={adding} repos={asked.repos} onDone={() => setAdding(null)} />}
      {recent.length > 0 && <ul className="asked" aria-label="Asked for">
        {recent.map((r) => <li key={`${r.created_at} ${r.repo} ${r.rule}`}>
          <code>{r.rule}</code> for {r.repo || "all repos"}: {r.status === "pending" || r.status === "running" ? "opening a pull request…"
            : <Tone tone={r.status === "failed" ? "bad" : ""}>{r.message}</Tone>} {r.url && <SafeLink url={r.url}>Pull request</SafeLink>}
        </li>)}
      </ul>}
    </section>
  );
}

function Add({address, repos, onDone}: {address: Address; repos: string[]; onDone: () => void}) {
  const {busy, said, send} = useSend();
  const [rule, setRule] = useState(address.rule);
  const [repo, setRepo] = useState(address.repos.length === 1 && repos.includes(address.repos[0]!) ? address.repos[0]! : "");
  async function add(e: FormEvent) {
    e.preventDefault();
    if (await send(() => request("post", "/egress/rules", {body: {repo, rule}}))) onDone();
  }
  return (
    <form className="card held" onSubmit={(e) => void add(e)} aria-label={`Add ${addressName(address)} to config`}>
      <h3>Add {addressName(address)}</h3>
      <Field label="Rule" help="A host. With a dot in front, also its subdomains: .example.com. With a path: example.com/docs. A repo on GitHub: github:owner/repo. With read: in front, only reading. Or re: and a regular expression.">
        <input required autoFocus maxLength={200} autoCapitalize="none" autoCorrect="off" spellCheck={false} value={rule} onChange={(e) => setRule(e.target.value)} />
      </Field>
      <Field label="For">
        <select value={repo} onChange={(e) => setRepo(e.target.value)}>
          <option value="">All repos</option>
          {repos.map((r) => <option key={r} value={r}>{r}</option>)}
        </select>
      </Field>
      <p className="quiet">This opens a pull request on the settings repo. It counts once you merge it on GitHub.</p>
      <div className="bar">
        <button className="primary" disabled={busy}>Open pull request</button>
        <button type="button" onClick={onDone}>Cancel</button>
      </div>
      <Note said={said} />
    </form>
  );
}
