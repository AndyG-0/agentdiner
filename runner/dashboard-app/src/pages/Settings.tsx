import {type FormEvent, useRef, useState} from "react";
import {type Schemas, request} from "../api/client";
import {useStatus, useTokens} from "../api/queries";
import {Field, Limits, Note, Pending, Tone, nothing} from "../components/bits";
import {useSend, useTitle} from "../lib/hooks";
import {cliState, runnerName, runnerState} from "../lib/labels";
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

/** The agent CLIs. What they are set to is in config.toml; here you can only hold one back. */
function Clis() {
  const query = useStatus();
  const {busy, said, send} = useSend();
  const act = (name: string, action: "pause" | "resume" | "clear-cooldown") =>
    void send(() => request("post", "/clis/{name}/{action}", {params: {name, action}}));
  return (
    <section className="card">
      <h2>Agent CLIs</h2>
      <p className="quiet">
        In the order they get tasks. Change the order, logins and models in <code>config.toml</code>, and per repo
        in <code>repos.toml</code>.
      </p>
      {nothing(query) ? <Pending query={query} /> : <ul className="list">
        {query.data?.clis.map((c) => {
          const [text, tone] = cliState(c);
          return (
            <li key={c.name} aria-label={c.label}>
              <div>{c.label} {!c.tested && <span className="tag">Experimental</span>}</div>
              <div className="meta">
                <Tone tone={tone}>{text}</Tone>{c.model && <span>{c.model}</span>}{c.version && <span>version {c.version}</span>}
                <span>{c.auth === "api_key" ? "API key" : "subscription"}</span>
                {c.cap !== null && <span>${(c.spent ?? 0).toFixed(2)} of ${c.cap.toFixed(2)} spent today</span>}
              </div>
              {c.state !== "off" && <>
                <Limits limits={c.limits} />
                <div className="bar">
                  {c.state === "paused" ? <button type="button" disabled={busy} onClick={() => act(c.name, "resume")}>Resume {c.label}</button>
                    : <button type="button" disabled={busy} onClick={() => act(c.name, "pause")}>Pause {c.label}</button>}
                  {c.state === "cooldown" && <button type="button" disabled={busy}
                    onClick={() => act(c.name, "clear-cooldown")}>Clear cooldown</button>}
                </div>
              </>}
            </li>
          );
        })}
      </ul>}
      <Note said={said} />
    </section>
  );
}

/** This server and the machines that joined it. Nothing while there is only the server. */
function Runners() {
  const {data: status} = useStatus();
  const {busy, said, send} = useSend();
  const act = (name: string, action: "pause" | "resume") =>
    void send(() => request("post", "/runners/{name}/{action}", {params: {name, action}}));
  if (!status || status.runners.length < 2) return null;
  return (
    <section className="card">
      <h2>Runners</h2>
      <p className="quiet">
        If several are free, the first in this list gets the task. Change the order, and what each may use, under
        {" "}<code>[runners]</code> in <code>config.toml</code>.
      </p>
      <ul className="list">
        {status.runners.map((r) => {
          const [text, tone] = runnerState(r), name = runnerName(r.name);
          return (
            <li key={r.name} aria-label={name}>
              <div>{name}</div>
              <div className="meta"><Tone tone={tone}>{text}</Tone></div>
              <div className="bar">
                {r.state === "paused" ? <button type="button" disabled={busy} onClick={() => act(r.name, "resume")}>Resume {name}</button>
                  : <button type="button" disabled={busy} onClick={() => act(r.name, "pause")}>Pause {name}</button>}
              </div>
            </li>
          );
        })}
      </ul>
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
      {made && <NewToken {...made} onDone={() => setMade(null)} />}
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

function NewToken({name, token, onDone}: {name: string; token: string; onDone: () => void}) {
  const input = useRef<HTMLInputElement>(null);
  const [copied, setCopied] = useState(false);
  function copy() {
    input.current?.select();
    setCopied(document.execCommand("copy")); // navigator.clipboard doesn't exist on an HTTP page
  }
  return (
    <div className="card held">
      <h3>The token for {name}</h3>
      <p>Copy it now: it isn't shown again.</p>
      <input ref={input} className="token" readOnly value={token} aria-label="Token" onFocus={(e) => e.target.select()} />
      <div className="bar">
        <button type="button" className="primary" onClick={copy}>Copy</button>
        <button type="button" onClick={onDone}>Done</button>
        <span className="quiet" role="status">{copied && "Copied."}</span>
      </div>
    </div>
  );
}
