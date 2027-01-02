import {type FormEvent, type ReactNode, useRef, useState} from "react";
import {type Schemas, request} from "../api/client";
import {useStatus, useTokens} from "../api/queries";
import {Field, Note, Pending, Tone, nothing} from "../components/bits";
import {Fix} from "../components/Fix";
import {SafeLink} from "../components/SafeLink";
import {Burn, Usage} from "../components/Usage";
import {useSend, useTitle} from "../lib/hooks";
import {cliState, runnerName, runnerState, testState} from "../lib/labels";
import {signOut} from "../lib/session";
import {clock} from "../lib/time";
import {McpServers} from "./McpServers";

type Scope = Schemas["Scope"];

export function Settings() {
  useTitle("Settings · agentdiner");
  return (
    <div className="stack">
      <h1>Settings</h1>
      <Clis />
      <Runners />
      <McpServers />
      <Tokens />
      <section className="card">
        <h2>This device</h2>
        <p className="quiet">Signing out also deletes the texts you haven't sent.</p>
        <div className="bar"><button type="button" onClick={signOut}>Sign out</button></div>
      </section>
    </div>
  );
}

/** The agent CLIs. What they are set to is in config.toml; here you turn them on and off, or hold one back. */
function Clis() {
  const query = useStatus();
  const {busy, said, send} = useSend();
  const act = (name: string, action: "pause" | "resume" | "clear-cooldown" | "test" | "turn-on" | "turn-off" | "use-config" | "burn" | "stop-burn") =>
    void send(() => request("post", "/clis/{name}/{action}", {params: {name, action}}));
  /** A runner that is offline can keep its test waiting for hours. That doesn't hold up a new one for the others. */
  const testing = (c: Schemas["Cli"]) => c.tests.some((t) => t.state === "waiting"
    && query.data?.runners.find((r) => r.name === t.runner)?.state !== "offline");
  return (
    <section className="card">
      <h2>Agent CLIs</h2>
      <p className="quiet">
        In the order they get tasks. Turning one on or off counts for all runners. Change the order, logins and models in <code>config.toml</code>, and per repo
        in <code>repos.toml</code>. A test has each runner answer one short prompt, also with a CLI that is off. It uses a
        little of your plan.
      </p>
      {nothing(query) ? <Pending query={query} /> : <ul className="list">
        {query.data?.clis.map((c) => {
          const [text, tone] = cliState(c);
          return (
            <li key={c.name} aria-label={c.label}>
              <div>{c.label} {!c.tested && <span className="tag">Experimental</span>}</div>
              <div className="meta">
                <Tone tone={tone}>{text}</Tone>{c.model && <span>{c.model}</span>}{c.version && <span>version {c.version}</span>}
                <span>{{api_key: "API key", subscription: "subscription", none: "your own model server"}[c.auth]}</span>
                {c.cap !== null && <span>${(c.spent ?? 0).toFixed(2)} of ${c.cap.toFixed(2)} spent today</span>}
              </div>
              {c.work && <p className="quiet">Only for: {c.work.join(", ")}. Or what your settings or a label give it by name.</p>}
              {c.note && <p className="quiet">{c.note}</p>}
              <Usage cli={c} />
              <div className="bar">
                {c.state !== "off" && <>
                  {c.state === "paused" ? <button type="button" disabled={busy} onClick={() => act(c.name, "resume")}>Resume {c.label}</button>
                    : <button type="button" disabled={busy} onClick={() => act(c.name, "pause")}>Pause {c.label}</button>}
                  {c.state === "cooldown" && <button type="button" disabled={busy}
                    onClick={() => act(c.name, "clear-cooldown")}>Clear cooldown</button>}
                  <Burn cli={c} busy={busy} act={(action) => act(c.name, action)} />
                </>}
                <button type="button" disabled={busy} onClick={() => act(c.name, c.state === "off" ? "turn-on" : "turn-off")}>
                  Turn {c.label} {c.state === "off" ? "on" : "off"}
                </button>
                {c.switched && <button type="button" disabled={busy} aria-label={`Use config.toml for ${c.label}`}
                  onClick={() => act(c.name, "use-config")}>Use config.toml</button>}
              </div>
              <Tests cli={c} />
              <div className="bar">
                <button type="button" disabled={busy || testing(c)} onClick={() => act(c.name, "test")}>
                  Test {c.label} on {c.tests.length > 1 ? "all runners" : "this server"}
                </button>
              </div>
            </li>
          );
        })}
      </ul>}
      <Note said={said} />
    </section>
  );
}

/** What came of a CLI's test, by runner. Nothing before the first one. */
function Tests({cli}: {cli: Schemas["Cli"]}) {
  if (cli.tests.every((t) => t.state === "untested")) return null;
  return (
    <ul className="list tests" aria-label={`Tests of ${cli.label}`}>
      {cli.tests.map((t) => {
        const [text, tone] = testState(t), shown = runnerName(t.runner);
        return (
          <li key={t.runner} aria-label={shown}>
            <div className="meta"><span>{shown}</span><Tone tone={tone}>{text}</Tone></div>
            {t.text && <div>{t.text}</div>}
            <Fix hint={t.hint} command={t.command} what={`${cli.label} on ${shown}`} />
          </li>
        );
      })}
    </ul>
  );
}

/** This server and the machines that joined it. */
function Runners() {
  const {data: status} = useStatus();
  const {busy, said, send} = useSend();
  const [name, setName] = useState("");
  const [made, setMade] = useState<{name: string; code: string} | null>(null);
  const [removing, setRemoving] = useState("");
  if (!status) return null;
  const names = status.runners.map((r) => r.name), several = names.length > 1;
  const listed = several || status.runners.some((r) => r.problems.length > 0);

  const act = (runner: string, action: "pause" | "resume") =>
    void send(() => request("post", "/runners/{name}/{action}", {params: {name: runner, action}}));
  const reorder = (order: string[] | null) => void send(() => request("patch", "/runners", {body: {order}}));
  const up = (at: number) => reorder([...names.slice(0, at - 1), names[at]!, names[at - 1]!, ...names.slice(at + 1)]);
  async function add(event: FormEvent) {
    event.preventDefault();
    const got = await send(() => request("post", "/runners", {body: {name}}));
    if (!got) return;
    setMade({name: got.name, code: got.code});
    setName("");
  }
  async function remove(runner: string) {
    await send(() => request("delete", "/runners/{name}", {params: {name: runner}}));
    setRemoving("");
  }

  return (
    <section className="card">
      <h2>Runners</h2>
      <p className="quiet">
        {several ? <>If several are free, the first in this list gets the task. What each may use is under
          {" "}<code>[runners]</code> in <code>config.toml</code>.</>
          : "Another computer can work on tasks too. It may be off at times."}
      </p>
      {listed && <ul className="list">
        {status.runners.map((r, at) => {
          const [text, tone] = runnerState(r), shown = runnerName(r.name);
          return (
            <li key={r.name} aria-label={shown}>
              <div>{shown}</div>
              <div className="meta"><Tone tone={tone}>{text}</Tone></div>
              {r.problems.map((p) => <div key={`${p.id} ${p.cli} ${p.text}`} className="problem">
                <div>{p.text}</div>
                <Fix hint={p.hint} command={p.command} what={p.text} />
                <div className="quiet"><SafeLink
                  url={`${status.version.source}/blob/main/docs/guides/fix-a-runner.md#${p.id}`}>More about this problem</SafeLink></div>
              </div>)}
              {several && <div className="bar">
                {removing === r.name ? <>
                  <button type="button" className="danger" disabled={busy} onClick={() => void remove(r.name)}>Remove it</button>
                  <button type="button" onClick={() => setRemoving("")}>Keep it</button>
                </> : <>
                  {r.state === "paused" ? <button type="button" disabled={busy} onClick={() => act(r.name, "resume")}>Resume {shown}</button>
                    : <button type="button" disabled={busy} onClick={() => act(r.name, "pause")}>Pause {shown}</button>}
                  {at > 0 && <button type="button" disabled={busy} onClick={() => up(at)}>Move {shown} up</button>}
                  {r.name !== "local" && <button type="button" onClick={() => setRemoving(r.name)}>Remove {shown}</button>}
                </>}
              </div>}
            </li>
          );
        })}
      </ul>}
      {several && status.runner_order_set && <div className="bar">
        <button type="button" disabled={busy} onClick={() => reorder(null)}>Use the default order</button>
      </div>}
      {made && <ShownOnce title={`The join code for ${made.name}`} label="Join code" value={`app/agentdiner worker join ${made.code}`}
        onDone={() => setMade(null)}>
        Run this on {made.name} within 15 minutes, as its own user for this. <SafeLink
          url={`${status.version.source}/blob/main/docs/guides/more-runners.md`}>The guide</SafeLink> says how to set that up first. It works once and isn't shown again. Whoever has it can take part in your tasks.
      </ShownOnce>}
      <form onSubmit={(e) => void add(e)}>
        <h3>Add a runner</h3>
        <Field label="Runner's name" help="Lower-case letters, digits and -. For example big-pc.">
          <input required maxLength={32} autoComplete="off" autoCapitalize="none" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <div className="bar"><button className="primary" disabled={busy}>Get a join code</button></div>
      </form>
      <Note said={said} />
    </section>
  );
}

function Tokens() {
  const query = useTokens();
  const {busy, said, setSaid, send} = useSend();
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<Scope[]>([]);
  const [made, setMade] = useState<{name: string; token: string} | null>(null);
  const [revoking, setRevoking] = useState("");

  async function create(event: FormEvent) {
    event.preventDefault();
    if (!scopes.length) return setSaid({bad: true, text: "Choose what the token may read."});
    const got = await send(() => request("post", "/tokens", {body: {name, scopes}}));
    if (!got) return;
    setMade({name: got.name, token: got.token});
    setName("");
    setScopes([]);
  }
  async function revoke(id: string) {
    await send(() => request("delete", "/tokens/{id}", {params: {id}}));
    setRevoking("");
  }

  return (
    <section className="card">
      <h2>API tokens</h2>
      <p className="quiet">For scripts and widgets that read from this server. A token can't change anything.</p>
      {nothing(query) ? <Pending query={query} /> : <ul className="list tokens">
        {query.data?.tokens.map((t) => (
          <li key={t.id}>
            <div>{t.name}</div>
            <div className="meta">
              <span>{t.scopes.join(", ")}</span><span>made {clock(t.created)}</span>
              <span>{t.last_used ? `last used ${t.last_used}` : "never used"}</span>
            </div>
            <div className="bar">
              {revoking === t.id ? <>
                <button type="button" className="danger" disabled={busy} onClick={() => void revoke(t.id)}>Revoke it</button>
                <button type="button" onClick={() => setRevoking("")}>Keep it</button>
              </> : <button type="button" onClick={() => setRevoking(t.id)}>Revoke</button>}
            </div>
          </li>
        ))}
        {!query.data?.tokens.length && <li className="empty">No tokens yet.</li>}
      </ul>}
      {made && <ShownOnce title={`The token for ${made.name}`} label="Token" value={made.token} onDone={() => setMade(null)}>
        Copy it now: it isn't shown again.
      </ShownOnce>}
      <form onSubmit={(e) => void create(e)}>
        <h3>New token</h3>
        <Field label="Name" help="What uses it.">
          <input required maxLength={60} autoComplete="off" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <fieldset className="scopes">
          <legend>It may read</legend>
          {Object.entries(query.data?.scopes ?? {}).map(([id, about]) => {
            const scope = id as Scope;
            return (
              <label key={id}>
                <input type="checkbox" checked={scopes.includes(scope)} onChange={(e) =>
                  setScopes(e.target.checked ? [...scopes, scope] : scopes.filter((s) => s !== scope))} />
                <span>{String(about)} <code>{id}</code></span>
              </label>
            );
          })}
        </fieldset>
        <div className="bar"><button className="primary" disabled={busy}>Create token</button></div>
      </form>
      <Note said={said} />
    </section>
  );
}

/** A secret that the server tells only once. */
function ShownOnce({title, label, value, children, onDone}: {title: string; label: string; value: string; children: ReactNode; onDone: () => void}) {
  const input = useRef<HTMLInputElement>(null);
  const [copied, setCopied] = useState(false);
  function copy() {
    input.current?.select();
    setCopied(document.execCommand("copy")); // navigator.clipboard doesn't exist on an HTTP page
  }
  return (
    <div className="card held">
      <h3>{title}</h3>
      <p>{children}</p>
      <input ref={input} className="token" readOnly value={value} aria-label={label} onFocus={(e) => e.target.select()} />
      <div className="bar">
        <button type="button" className="primary" onClick={copy}>Copy</button>
        <button type="button" onClick={onDone}>Done</button>
        <span className="quiet" role="status">{copied && "Copied."}</span>
      </div>
    </div>
  );
}
