import {type FormEvent, useRef, useState} from "react";
import {type Schemas, request} from "../api/client";
import {useTokens} from "../api/queries";
import {Field, Note, Pending, nothing} from "../components/bits";
import {useSend, useTitle} from "../lib/hooks";
import {signOut} from "../lib/session";
import {clock} from "../lib/time";
import {McpServers} from "./McpServers";

type Scope = Schemas["Scope"];

export function Settings() {
  useTitle("Settings · claude-queue");
  return (
    <div className="stack">
      <h1>Settings</h1>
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
